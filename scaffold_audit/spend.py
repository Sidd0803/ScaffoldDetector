"""The spend guardrail.

Two ledgers, both enforced in code rather than by discipline (SPEC.md decision 5):

* a per-run ledger at ``<run_dir>/spend_ledger.json``
* a lifetime ledger at ``<data_cache>/spend_ledger_lifetime.json``

Every tier calls :meth:`SpendLedger.preflight` before issuing requests. Preflight
estimates the cost from a real ``count_tokens`` call times the pinned rate, and
**raises** :class:`SpendLimitExceeded` if that estimate would carry either ledger
past its cap. The exception propagates: nothing catches it and continues, because
a guardrail that logs and proceeds is not a guardrail.

Actual usage from every response is then recorded, so the ledger converges on
what was really spent rather than on what was estimated.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable

from .pricing import BATCH_DISCOUNT, RATES_AS_OF, cost_usd, rate_for

DEFAULT_MAX_SPEND_PER_RUN_USD = 2.00
DEFAULT_MAX_SPEND_LIFETIME_USD = 20.00

LIFETIME_LEDGER_NAME = "spend_ledger_lifetime.json"
RUN_LEDGER_NAME = "spend_ledger.json"


class SpendLimitExceeded(RuntimeError):
    """Hard abort. Raised before the first request of a tier that would overrun.

    Deliberately not a subclass of anything the pipeline catches broadly.
    """


@dataclass
class Entry:
    """One recorded event: a preflight estimate or a settled actual."""

    kind: str  # "estimate" | "actual"
    tier: str
    model: str
    requests: int
    input_tokens: int
    output_tokens: int
    usd: float
    batch: bool
    at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SpendLedger:
    run_id: str
    run_ledger_path: Path
    lifetime_ledger_path: Path
    max_run_usd: float = DEFAULT_MAX_SPEND_PER_RUN_USD
    max_lifetime_usd: float = DEFAULT_MAX_SPEND_LIFETIME_USD
    entries: list[Entry] = field(default_factory=list)
    lifetime_before_run_usd: float = 0.0

    # --- construction ---

    @classmethod
    def create(
        cls,
        run_id: str,
        run_dir: Path,
        cache_dir: Path,
        max_run_usd: float | None = None,
        max_lifetime_usd: float | None = None,
    ) -> "SpendLedger":
        run_dir.mkdir(parents=True, exist_ok=True)
        cache_dir.mkdir(parents=True, exist_ok=True)
        lifetime_path = cache_dir / LIFETIME_LEDGER_NAME
        ledger = cls(
            run_id=run_id,
            run_ledger_path=run_dir / RUN_LEDGER_NAME,
            lifetime_ledger_path=lifetime_path,
            max_run_usd=_env_float("MAX_SPEND_USD", max_run_usd, DEFAULT_MAX_SPEND_PER_RUN_USD),
            max_lifetime_usd=_env_float(
                "MAX_LIFETIME_SPEND_USD", max_lifetime_usd, DEFAULT_MAX_SPEND_LIFETIME_USD
            ),
        )
        ledger.lifetime_before_run_usd = _read_lifetime_total(lifetime_path)
        ledger.flush()
        return ledger

    # --- totals ---

    @property
    def run_actual_usd(self) -> float:
        return sum(e.usd for e in self.entries if e.kind == "actual")

    @property
    def run_estimated_usd(self) -> float:
        """Estimates for work not yet settled.

        An estimate is superseded once actuals for that tier land, so the
        committed figure counts each tier's estimate only while it is still
        outstanding. This keeps a tier from being charged twice against the cap.
        """
        settled = {e.tier for e in self.entries if e.kind == "actual"}
        return sum(e.usd for e in self.entries if e.kind == "estimate" and e.tier not in settled)

    @property
    def run_committed_usd(self) -> float:
        """What this run has spent or promised to spend."""
        return self.run_actual_usd + self.run_estimated_usd

    @property
    def lifetime_committed_usd(self) -> float:
        return self.lifetime_before_run_usd + self.run_committed_usd

    @property
    def run_remaining_usd(self) -> float:
        return self.max_run_usd - self.run_committed_usd

    @property
    def lifetime_remaining_usd(self) -> float:
        return self.max_lifetime_usd - self.lifetime_committed_usd

    # --- enforcement ---

    def preflight(
        self,
        tier: str,
        model: str,
        input_tokens: int,
        max_output_tokens: int,
        requests: int,
        batch: bool = True,
    ) -> float:
        """Estimate a tier's cost and abort if it would breach either cap.

        ``input_tokens`` is the per-request count from ``count_tokens``;
        ``max_output_tokens`` is the ceiling we will pass as ``max_tokens``, so
        the estimate is an upper bound rather than a guess.

        Returns the estimate. Raises :class:`SpendLimitExceeded` if it does not
        fit — the caller is expected not to catch it.
        """
        if requests < 0:
            raise ValueError(f"requests must be non-negative, got {requests}")
        rate_for(model)  # fail loudly on an unpriced model before estimating
        estimate = requests * cost_usd(model, input_tokens, max_output_tokens, batch=batch)

        run_after = self.run_committed_usd + estimate
        lifetime_after = self.lifetime_committed_usd + estimate
        if run_after > self.max_run_usd:
            raise SpendLimitExceeded(
                f"tier {tier!r} would take this run to ${run_after:.4f}, over the "
                f"${self.max_run_usd:.2f} per-run cap "
                f"(already committed ${self.run_committed_usd:.4f}). No request was sent."
            )
        if lifetime_after > self.max_lifetime_usd:
            raise SpendLimitExceeded(
                f"tier {tier!r} would take lifetime spend to ${lifetime_after:.4f}, over the "
                f"${self.max_lifetime_usd:.2f} lifetime cap "
                f"(already committed ${self.lifetime_committed_usd:.4f}). No request was sent."
            )

        self._append(
            Entry(
                kind="estimate",
                tier=tier,
                model=model,
                requests=requests,
                input_tokens=input_tokens * requests,
                output_tokens=max_output_tokens * requests,
                usd=estimate,
                batch=batch,
                at=_now(),
            )
        )
        return estimate

    def record_actual(
        self,
        tier: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        requests: int = 1,
        batch: bool = True,
    ) -> float:
        """Record settled usage read off a response. Never raises on overrun.

        The money is already spent by the time a response exists; refusing to
        record it would only make the ledger wrong.
        """
        actual = cost_usd(model, input_tokens, output_tokens, batch=batch)
        self._append(
            Entry(
                kind="actual",
                tier=tier,
                model=model,
                requests=requests,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                usd=actual,
                batch=batch,
                at=_now(),
            )
        )
        return actual

    def check_still_within_caps(self, tier: str) -> None:
        """Abort before a *subsequent* tier if actuals have overrun a cap."""
        if self.run_committed_usd > self.max_run_usd:
            raise SpendLimitExceeded(
                f"actual spend ${self.run_committed_usd:.4f} is over the "
                f"${self.max_run_usd:.2f} per-run cap; refusing to start tier {tier!r}."
            )
        if self.lifetime_committed_usd > self.max_lifetime_usd:
            raise SpendLimitExceeded(
                f"actual lifetime spend ${self.lifetime_committed_usd:.4f} is over the "
                f"${self.max_lifetime_usd:.2f} cap; refusing to start tier {tier!r}."
            )

    def affordable_requests(
        self, model: str, input_tokens: int, max_output_tokens: int, batch: bool = True
    ) -> int:
        """How many requests still fit under the tighter of the two caps.

        Lets a caller trim a batch to fit instead of aborting the whole run.
        """
        per_request = cost_usd(model, input_tokens, max_output_tokens, batch=batch)
        if per_request <= 0:
            return 0
        budget = min(self.run_remaining_usd, self.lifetime_remaining_usd)
        if budget <= 0:
            return 0
        # Floor with a relative tolerance: binary floats make an exact division
        # such as 0.50 / 0.05 land at 9.999... and silently drop a request.
        quotient = budget / per_request
        return max(0, int(quotient + 1e-9))

    # --- persistence ---

    def _append(self, entry: Entry) -> None:
        self.entries.append(entry)
        self.flush()

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "rates_as_of": RATES_AS_OF,
            "batch_discount": BATCH_DISCOUNT,
            "caps_usd": {"per_run": self.max_run_usd, "lifetime": self.max_lifetime_usd},
            "run_actual_usd": round(self.run_actual_usd, 6),
            "run_estimated_outstanding_usd": round(self.run_estimated_usd, 6),
            "run_committed_usd": round(self.run_committed_usd, 6),
            "run_remaining_usd": round(self.run_remaining_usd, 6),
            "lifetime_before_run_usd": round(self.lifetime_before_run_usd, 6),
            "lifetime_committed_usd": round(self.lifetime_committed_usd, 6),
            "lifetime_remaining_usd": round(self.lifetime_remaining_usd, 6),
            "entries": [entry.to_dict() for entry in self.entries],
        }

    def flush(self) -> None:
        self.run_ledger_path.parent.mkdir(parents=True, exist_ok=True)
        self.run_ledger_path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        _write_lifetime(self.lifetime_ledger_path, self.run_id, self.run_actual_usd)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _env_float(name: str, override: float | None, default: float) -> float:
    if override is not None:
        return override
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc


def _read_lifetime(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"runs": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        # Fail closed: an unreadable lifetime ledger means we cannot prove we
        # are under the cap, so we refuse rather than assume zero spent.
        raise SpendLimitExceeded(
            f"lifetime ledger at {path} is unreadable ({exc}); refusing to spend. "
            f"Inspect or delete it deliberately."
        ) from exc
    data.setdefault("runs", {})
    return data


def _read_lifetime_total(path: Path) -> float:
    return sum(float(v) for v in _read_lifetime(path)["runs"].values())


def _write_lifetime(path: Path, run_id: str, run_actual_usd: float) -> None:
    data = _read_lifetime(path)
    data["runs"][run_id] = round(run_actual_usd, 6)
    data["total_usd"] = round(sum(float(v) for v in data["runs"].values()), 6)
    data["updated_at"] = _now()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def summarise_entries(entries: Iterable[Entry]) -> dict[str, dict[str, float]]:
    """Per-tier totals, for the run summary and the review UI."""
    totals: dict[str, dict[str, float]] = {}
    for entry in entries:
        bucket = totals.setdefault(entry.tier, {"estimated_usd": 0.0, "actual_usd": 0.0})
        key = "actual_usd" if entry.kind == "actual" else "estimated_usd"
        bucket[key] += entry.usd
    return {tier: {k: round(v, 6) for k, v in vals.items()} for tier, vals in totals.items()}
