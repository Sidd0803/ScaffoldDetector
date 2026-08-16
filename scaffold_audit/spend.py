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

# Bumped whenever the on-disk shape changes. A reader refuses anything higher
# than it understands; see _read_lifetime.
LIFETIME_FORMAT_VERSION = 2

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
class Commitment:
    """Money the provider may charge us, from submit until every result settles.

    The Batches API commits money at ``batches.create`` and settles it up to 24
    hours later, possibly never. Modelling spend as settled-on-response produced
    two failures the cap could not survive:

    * one settled response retired the whole tier's estimate, so response 1 of
      948 released the other 947 and a following tier was admitted against
      budget that was already spent;
    * a submitted batch that never settled left no trace at all, so a crash
      between submit and results — the ordinary failure mode for an async job —
      made the next run believe nothing had been spent.

    A commitment carries its own outstanding value and retires it in proportion
    to results settled, so committed spend never drops below what has actually
    been promised.
    """

    commitment_id: str
    tier: str
    model: str
    requests_total: int
    estimate_per_request_usd: float
    batch: bool
    created_at: str
    provider_ref: str = ""
    requests_settled: int = 0
    settled_usd: float = 0.0
    closed_at: str | None = None
    requests_unsettled_at_close: int = 0

    @property
    def outstanding_requests(self) -> int:
        if self.closed_at is not None:
            return 0
        return max(0, self.requests_total - self.requests_settled)

    @property
    def outstanding_usd(self) -> float:
        """Estimated cost of results not yet in. Zero once closed."""
        return self.outstanding_requests * self.estimate_per_request_usd

    @property
    def committed_usd(self) -> float:
        """Settled spend plus what is still outstanding on this commitment."""
        return self.settled_usd + self.outstanding_usd

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["outstanding_requests"] = self.outstanding_requests
        payload["outstanding_usd"] = round(self.outstanding_usd, 6)
        payload["committed_usd"] = round(self.committed_usd, 6)
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Commitment":
        fields = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in payload.items() if k in fields})


@dataclass
class SpendLedger:
    run_id: str
    run_ledger_path: Path
    lifetime_ledger_path: Path
    max_run_usd: float = DEFAULT_MAX_SPEND_PER_RUN_USD
    max_lifetime_usd: float = DEFAULT_MAX_SPEND_LIFETIME_USD
    entries: list[Entry] = field(default_factory=list)
    commitments: list[Commitment] = field(default_factory=list)
    lifetime_before_run_usd: float = 0.0
    # Unique per ledger instance, not per run_id: re-running the same --run-id
    # previously overwrote the earlier run's lifetime entry, so two $1.00 runs
    # left $1.00 on disk. In-run enforcement was safe because it over-counted,
    # but the persisted total is what the NEXT run reads, so it compounded.
    ledger_instance_id: str = ""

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
        ledger.ledger_instance_id = f"{run_id}::{_now()}"
        ledger.lifetime_before_run_usd = _read_lifetime_total(lifetime_path)
        ledger.flush()
        return ledger

    # --- totals ---

    @property
    def run_actual_usd(self) -> float:
        """Settled spend only — what results have actually reported."""
        return sum(c.settled_usd for c in self.commitments)

    @property
    def run_estimated_usd(self) -> float:
        """Outstanding estimate across all open commitments.

        Retires in proportion to results settled. Previously a tier's whole
        estimate was dropped as soon as any one of its results landed, which let
        one settled response of 948 release the other 947.
        """
        return sum(c.outstanding_usd for c in self.commitments)

    @property
    def run_committed_usd(self) -> float:
        """What this run has spent or promised to spend."""
        return sum(c.committed_usd for c in self.commitments)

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
    ) -> "Commitment":
        """Check a tier against both caps and **reserve** the budget for it.

        ``input_tokens`` is the per-request count from ``count_tokens``;
        ``max_output_tokens`` is the ceiling we will pass as ``max_tokens``, so
        the estimate is an upper bound rather than a guess.

        Checking without reserving would let two tiers each pass against the
        same unspent budget, so an accepted preflight returns an open
        :class:`Commitment`. If the work is then never submitted, the caller
        must :meth:`cancel_commitment` — otherwise the reservation counts
        against the lifetime cap forever.

        Raises :class:`SpendLimitExceeded` if it does not fit; the caller is
        expected not to catch it.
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

        self.entries.append(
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
        return self.open_commitment(
            tier, model, input_tokens, max_output_tokens, requests, batch=batch
        )

    def cancel_commitment(self, commitment: Commitment) -> None:
        """Release a reservation whose work was never submitted.

        Distinct from :meth:`close_commitment`, which retires a commitment that
        *did* run. Cancelling something already settled would erase real spend,
        so that is refused.
        """
        # Guard on the request COUNT as well as the dollar amount: a result
        # reporting zero usage settles a request while leaving settled_usd at
        # 0.0, which is falsy, so a dollars-only check accepted the
        # cancellation and removed the whole commitment.
        if commitment.requests_settled or commitment.settled_usd:
            raise ValueError(
                f"commitment {commitment.commitment_id} has settled "
                f"{commitment.requests_settled} request(s); close it instead of cancelling."
            )
        if commitment in self.commitments:
            self.commitments.remove(commitment)
        self.flush()

    def open_commitment(
        self,
        tier: str,
        model: str,
        input_tokens: int,
        max_output_tokens: int,
        requests: int,
        batch: bool = True,
        commitment_id: str | None = None,
    ) -> Commitment:
        """Record money as committed. Call **before** submitting the work.

        Persisted immediately, because the window between this call and the
        provider accepting the request is exactly where an unrecorded charge
        would otherwise be created. Attach the provider's id afterwards with
        :meth:`attach_provider_ref`.
        """
        per_request = cost_usd(model, input_tokens, max_output_tokens, batch=batch)
        commitment = Commitment(
            commitment_id=commitment_id or f"{tier}-{len(self.commitments) + 1}-{_now()}",
            tier=tier,
            model=model,
            requests_total=requests,
            estimate_per_request_usd=per_request,
            batch=batch,
            created_at=_now(),
        )
        self.commitments.append(commitment)
        self.flush()
        return commitment

    def attach_provider_ref(self, commitment: Commitment, provider_ref: str) -> None:
        commitment.provider_ref = provider_ref
        self.flush()

    def settle(
        self,
        commitment: Commitment,
        input_tokens: int,
        output_tokens: int,
        requests: int = 1,
    ) -> float:
        """Record one settled result. Never raises on overrun.

        The money is already spent by the time a response exists; refusing to
        record it would only make the ledger wrong. Retires exactly ``requests``
        worth of the commitment's outstanding estimate, no more.
        """
        actual = cost_usd(
            commitment.model, input_tokens, output_tokens, batch=commitment.batch
        )
        commitment.requests_settled = min(
            commitment.requests_total, commitment.requests_settled + requests
        )
        commitment.settled_usd += actual
        self.entries.append(
            Entry(
                kind="actual",
                tier=commitment.tier,
                model=commitment.model,
                requests=requests,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                usd=actual,
                batch=commitment.batch,
                at=_now(),
            )
        )
        self.flush()
        return actual

    def close_commitment(self, commitment: Commitment) -> None:
        """Mark a commitment finished: every result has been read.

        Any requests still unsettled at this point produced no usage — they
        errored — so their outstanding estimate is released. The count is kept
        so a batch that silently lost results is visible rather than just
        cheaper than expected.
        """
        commitment.requests_unsettled_at_close = commitment.outstanding_requests
        commitment.closed_at = _now()
        self.flush()

    def record_actual(
        self,
        tier: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        requests: int = 1,
        batch: bool = True,
    ) -> float:
        """Settle against an ad-hoc commitment, for non-batch single calls."""
        commitment = self.open_commitment(
            tier, model, input_tokens, output_tokens, requests, batch=batch
        )
        actual = self.settle(commitment, input_tokens, output_tokens, requests=requests)
        self.close_commitment(commitment)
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "ledger_instance_id": self.ledger_instance_id,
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
            "unsettled_commitments": [
                c.to_dict() for c in self.commitments if c.closed_at is None
            ],
            "commitments": [c.to_dict() for c in self.commitments],
            "entries": [entry.to_dict() for entry in self.entries],
        }

    def flush(self) -> None:
        self.run_ledger_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(self.run_ledger_path, json.dumps(self.to_dict(), indent=2))
        # Committed, not settled: an unsettled batch must survive a crash, or
        # the next run reads a lifetime total that omits real charges.
        _write_lifetime(
            self.lifetime_ledger_path,
            self.ledger_instance_id or self.run_id,
            self.run_id,
            self.run_committed_usd,
            self.run_actual_usd,
            [c.to_dict() for c in self.commitments if c.closed_at is None],
        )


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
    """Read the lifetime ledger, refusing anything this reader cannot vouch for.

    Three cases, deliberately distinguished — duck-typing conflated them, and an
    unrecognised shape arrived as a bare stack trace:

    * **older, readable** — no ``format_version`` or version 1. Entries are bare
      floats; taken through the legacy path.
    * **current** — version 2.
    * **newer** — version above 2. **Refused.** This is the worst failure this
      file has: a newer writer may store committed spend under a key this
      reader does not know, which would read as $0.00 and let a run spend
      against a budget already gone. Nothing detects that — it is not a corrupt
      file, it is a confidently misread one — so an older binary must refuse a
      newer file rather than guess at it.
    """
    if not path.exists():
        return {"format_version": LIFETIME_FORMAT_VERSION, "runs": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        # Fail closed: an unreadable lifetime ledger means we cannot prove we
        # are under the cap, so we refuse rather than assume zero spent.
        raise SpendLimitExceeded(
            f"lifetime ledger at {path} is unreadable ({exc}); refusing to spend. "
            f"Inspect or delete it deliberately."
        ) from exc

    if not isinstance(data, dict):
        raise SpendLimitExceeded(
            f"lifetime ledger at {path} is a {type(data).__name__}, not an object; "
            f"refusing to spend."
        )

    version = data.get("format_version", 1)
    if not isinstance(version, int) or version > LIFETIME_FORMAT_VERSION:
        raise SpendLimitExceeded(
            f"lifetime ledger at {path} declares format_version {version!r}, newer "
            f"than this build understands (version {LIFETIME_FORMAT_VERSION}). "
            f"Refusing to spend: a newer file read with older assumptions is not a "
            f"corrupt file, it is a confidently misread one. Upgrade, or move the "
            f"file aside deliberately."
        )

    runs = data.setdefault("runs", {})
    if not isinstance(runs, dict):
        raise SpendLimitExceeded(
            f"lifetime ledger at {path} has a {type(runs).__name__} where 'runs' "
            f"should be an object; refusing to spend."
        )
    return data


def _read_lifetime_total(path: Path) -> float:
    """Lifetime spend counting COMMITTED, not merely settled.

    A batch submitted by a process that then died is a real charge with no
    result yet. Counting only settled spend let it vanish, so the next run
    believed the budget was untouched.
    """
    runs = _read_lifetime(path)["runs"]
    return sum(_entry_usd(e, "committed_usd", path, k) for k, e in runs.items())


def _entry_usd(entry: Any, key: str, path: Path | None = None, run_key: str = "") -> float:
    """Read one lifetime entry, tolerating the pre-commitment format only.

    Entries written before commitments existed are a bare settled float (or
    int). They are read as committed: under-counting would hand a later run
    budget that was already spent, and the lifetime file exists precisely to
    survive a format change rather than reset to zero on one.

    Anything else RAISES. A string entry silently coercing to a number, or a
    null becoming a TypeError, are the same class of bug as everything else
    found on this file: a plausible figure, or a bare stack trace, where there
    should have been a refusal naming the problem.
    """
    if isinstance(entry, dict):
        value = entry.get(key, entry.get("actual_usd", 0.0))
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise SpendLimitExceeded(
                f"lifetime ledger at {path}: run {run_key!r} has a "
                f"{type(value).__name__} for {key!r}; refusing to spend."
            )
        return float(value)
    if isinstance(entry, bool) or not isinstance(entry, (int, float)):
        raise SpendLimitExceeded(
            f"lifetime ledger at {path}: run {run_key!r} is a "
            f"{type(entry).__name__}, not a spend record or a legacy number; "
            f"refusing to spend rather than guessing at its value."
        )
    return float(entry)


def _atomic_write(path: Path, text: str) -> None:
    """Write via temp file and rename.

    A crash partway through a direct write leaves invalid JSON, and the ledger
    fails closed on unreadable input — so a torn write would brick every future
    run until someone hand-deleted the file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
    temp.write_text(text, encoding="utf-8")
    temp.replace(path)


def _write_lifetime(
    path: Path,
    ledger_instance_id: str,
    run_id: str,
    committed_usd: float,
    actual_usd: float,
    unsettled: list[dict[str, Any]],
) -> None:
    data = _read_lifetime(path)
    # Keyed by ledger instance, not run_id: re-running the same --run-id used to
    # overwrite the earlier entry, so two $1.00 runs left $1.00 on disk.
    data["runs"][ledger_instance_id] = {
        "run_id": run_id,
        "committed_usd": round(committed_usd, 6),
        "actual_usd": round(actual_usd, 6),
        "unsettled_commitments": unsettled,
        "updated_at": _now(),
    }
    data["format_version"] = LIFETIME_FORMAT_VERSION
    data["total_committed_usd"] = round(
        sum(_entry_usd(e, "committed_usd", path, k) for k, e in data["runs"].items()), 6
    )
    data["total_settled_usd"] = round(
        sum(_entry_usd(e, "actual_usd", path, k) for k, e in data["runs"].items()), 6
    )
    # The legacy key is dropped rather than carried stale. Leaving it in place
    # left two totals in the file where one was a lie, and a human or a tool
    # reading it would reasonably trust the wrong one.
    data.pop("total_usd", None)
    data["updated_at"] = _now()
    _atomic_write(path, json.dumps(data, indent=2))


def summarise_entries(entries: Iterable[Entry]) -> dict[str, dict[str, float]]:
    """Per-tier totals, for the run summary and the review UI."""
    totals: dict[str, dict[str, float]] = {}
    for entry in entries:
        bucket = totals.setdefault(entry.tier, {"estimated_usd": 0.0, "actual_usd": 0.0})
        key = "actual_usd" if entry.kind == "actual" else "estimated_usd"
        bucket[key] += entry.usd
    return {tier: {k: round(v, 6) for k, v in vals.items()} for tier, vals in totals.items()}
