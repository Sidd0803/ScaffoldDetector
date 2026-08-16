"""Model rates, in USD per million tokens.

Rates are published by Anthropic and change. They are pinned here with an
explicit as-of date rather than fetched at runtime, so a run's cost estimate is
reproducible and a rate change is a visible diff rather than a silent shift.

If a rate here is stale the ledger under-counts, so ``RATES_AS_OF`` is written
into every ledger and surfaced in the review UI: an operator can see how old the
pricing assumption behind a spend figure is.

**One entry's error runs the other way.** Where a model is under time-boxed
promotional pricing we pin the standard rate, not the promotional one — the
pinned number becomes correct when the promotion lapses, and until then the
ledger *over*-estimates, which aborts early rather than overspending. Every such
entry is flagged inline with the promotional rate and its expiry, so the
under-count warning above can be read as true of every entry that carries no
flag.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

RATES_AS_OF = "2026-06-24"

# The Message Batches API is billed at half the standard rate.
BATCH_DISCOUNT = 0.5


@dataclass(frozen=True)
class ModelRate:
    model_id: str
    input_per_mtok: float
    output_per_mtok: float


RATES: dict[str, ModelRate] = {
    "claude-haiku-4-5": ModelRate("claude-haiku-4-5", 1.00, 5.00),
    # PROMOTIONAL: introductory pricing of $2.00 / $10.00 is in force through
    # 2026-08-31. The standard rate is pinned instead, so this entry currently
    # OVER-estimates by 50% and becomes exact on 2026-09-01. Over-estimating
    # aborts a run early rather than overspending, so this is the safe
    # direction; it is flagged because it is the one entry where the module
    # docstring's under-count warning does not apply.
    "claude-sonnet-5": ModelRate("claude-sonnet-5", 3.00, 15.00),
    "claude-opus-5": ModelRate("claude-opus-5", 5.00, 25.00),
}

# Entries pinned to a standard rate while a promotion is running, with the date
# the pinned figure becomes exact. Surfaced in the ledger so a spend report can
# say which way its own error points.
PROMOTIONAL_RATES: dict[str, dict[str, Any]] = {
    "claude-sonnet-5": {
        "promotional_input_per_mtok": 2.00,
        "promotional_output_per_mtok": 10.00,
        "promotion_ends": "2026-08-31",
        "pinned_estimate_direction": "over",
    },
}

# Tier 1 screens every candidate frame cheaply; tier 2 re-reads only the frames
# tier 1 called positive. Both run through the Batches API.
TIER_1_MODEL = "claude-haiku-4-5"
TIER_2_MODEL = "claude-opus-5"


class UnknownModelError(KeyError):
    """Raised rather than guessing a rate for an unpriced model.

    Guessing would let a run bill against a rate we invented, which is the one
    failure mode the spend cap exists to prevent.
    """


def rate_for(model_id: str) -> ModelRate:
    try:
        return RATES[model_id]
    except KeyError as exc:
        known = ", ".join(sorted(RATES))
        raise UnknownModelError(
            f"no pinned rate for {model_id!r}; known models: {known}. "
            f"Add it to pricing.RATES with a verified rate before running."
        ) from exc


def cost_usd(
    model_id: str, input_tokens: int, output_tokens: int, batch: bool = False
) -> float:
    """Cost of one request. ``batch=True`` applies the Batches API discount."""
    rate = rate_for(model_id)
    dollars = (
        input_tokens * rate.input_per_mtok + output_tokens * rate.output_per_mtok
    ) / 1_000_000
    return dollars * (BATCH_DISCOUNT if batch else 1.0)


# Anthropic bills an image at roughly (width x height) / 750 tokens. A 352x240
# DOT frame is 84,480 / 750 = 113 tokens.
IMAGE_TOKEN_DIVISOR = 750


def image_tokens(width: int, height: int) -> int:
    return round((width * height) / IMAGE_TOKEN_DIVISOR)


def compare_models(
    input_tokens: int,
    output_tokens: int,
    requests: int = 1,
    batch: bool = True,
    model_ids: Iterable[str] | None = None,
) -> dict[str, float]:
    """Fan one token count out to every model's dollar figure.

    Costing each model from its own separately-derived token estimate lets the
    figures drift out of the ratio the rate card fixes — Haiku 4.5 and Opus 5 are
    exactly 5x on both input and output, so any correct pair must sit at 5:1.
    A mismatch means the two came from different token assumptions, and since
    this is the same arithmetic the ledger's preflight uses, that inconsistency
    would propagate into the spend guardrail. One count in, every model out.
    """
    models = list(model_ids) if model_ids is not None else sorted(RATES)
    return {
        model: requests * cost_usd(model, input_tokens, output_tokens, batch=batch)
        for model in models
    }
