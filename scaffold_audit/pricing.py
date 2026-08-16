"""Model rates, in USD per million tokens.

Rates are published by Anthropic and change. They are pinned here with an
explicit as-of date rather than fetched at runtime, so a run's cost estimate is
reproducible and a rate change is a visible diff rather than a silent shift.

If a rate here is stale the ledger under-counts, so ``RATES_AS_OF`` is written
into every ledger and surfaced in the review UI: an operator can see how old the
pricing assumption behind a spend figure is.

There is deliberately **no date-conditional pricing branch**. Sonnet 5's
$2/$10 was announced as introductory through 2026-08-31 and has since been made
permanent — the scheduled increase will not occur. A branch written against that
date would have started over-estimating Sonnet by 50% on 1 September and
aborting jobs early against the cap, with nothing to signal why.

**Every entry carries its source and fetch date.** Two separate reviews
re-litigated the Sonnet rate from a cached snapshot that predated the
announcement; the provenance stamp is what stops a third. A live source beats a
cached one.

**Standing rule: when a rate is uncertain, pin the HIGHER value.**
Over-estimating aborts a job early and says so; under-estimating overshoots the
cap silently. Prefer the failure that announces itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

RATES_SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing"
_RATES_AS_OF_PLACEHOLDER = "2026-08-16"  # replaced below, once RATES exists

# The Message Batches API is billed at half the standard rate.
BATCH_DISCOUNT = 0.5


@dataclass(frozen=True)
class ModelRate:
    """A rate and the evidence for it.

    Provenance is a field rather than a comment so a future reader can check
    each entry independently. A single file-level date proved only that the
    rates matched one snapshot — and when that snapshot went stale on Sonnet,
    the two entries the cap actually enforces against (Haiku 4.5 and Opus 5)
    had never been questioned at all.
    """

    model_id: str
    input_per_mtok: float
    output_per_mtok: float
    verified_on: str
    source: str


RATES: dict[str, ModelRate] = {
    # TIER_1_MODEL. No drift from the previous snapshot.
    "claude-haiku-4-5": ModelRate(
        "claude-haiku-4-5", 1.00, 5.00, verified_on="2026-08-16", source=RATES_SOURCE
    ),
    # $2/$10 is the standard price. Announced as introductory through
    # 2026-08-31, but RATES_SOURCE (fetched 2026-08-16) states verbatim that the
    # increase to $3/$15 "will not occur". Do not reintroduce an expiry here,
    # and do not "correct" this back to $3/$15 from a cached reference — that
    # has now been attempted twice from snapshots predating the announcement.
    "claude-sonnet-5": ModelRate(
        "claude-sonnet-5", 2.00, 10.00, verified_on="2026-08-16", source=RATES_SOURCE
    ),
    # TIER_2_MODEL. No drift from the previous snapshot.
    "claude-opus-5": ModelRate(
        "claude-opus-5", 5.00, 25.00, verified_on="2026-08-16", source=RATES_SOURCE
    ),
}

# No rate here is time-boxed. Kept as an explicit empty mapping so a future
# promotional rate has an obvious home and is not smuggled into RATES.
PROMOTIONAL_RATES: dict[str, dict[str, Any]] = {}

# Derived, not asserted: the oldest per-entry verification date. Computing it
# removes the drift possibility rather than catching it in a test after the fact.
RATES_AS_OF = min(rate.verified_on for rate in RATES.values())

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


# Images are tokenised in 28x28 patches: ceil(w/28) * ceil(h/28), capped by the
# model's resolution tier. An earlier (w*h)/750 approximation was written from
# memory and is wrong.
#
# This is the OFFLINE estimator, used for planning figures only. The ledger's
# preflight calls count_tokens, which is authoritative and accounts for the
# tier without reimplementing this arithmetic — so if a measurement against
# real frames disagrees with these constants, it is this estimator that moves,
# not the guardrail.
#
# The per-tier token CAP matters as much as the resize: a 1920x1080 frame
# resized to a 1568px long edge yields 1,792 patches, which the standard tier
# then caps at 1,568. Omitting the cap overstates standard-tier cost.
IMAGE_PATCH_PX = 28


@dataclass(frozen=True)
class ImageTier:
    name: str
    max_edge_px: int
    max_tokens: int


# Resolution tier is a MODEL property, not a global one. High-res arrived with
# Claude 4.7, so Opus 5 and Sonnet 5 qualify and Haiku 4.5 does not.
STANDARD_TIER = ImageTier("standard", max_edge_px=1568, max_tokens=1568)
HIGH_RES_TIER = ImageTier("high_res", max_edge_px=2576, max_tokens=4784)

MODEL_IMAGE_TIER: dict[str, ImageTier] = {
    "claude-haiku-4-5": STANDARD_TIER,
    "claude-sonnet-5": HIGH_RES_TIER,
    "claude-opus-5": HIGH_RES_TIER,
}


def image_tier_for(model_id: str) -> ImageTier:
    rate_for(model_id)  # unpriced models fail here rather than silently tiering
    try:
        return MODEL_IMAGE_TIER[model_id]
    except KeyError as exc:
        raise UnknownModelError(f"no image tier recorded for {model_id!r}") from exc


def image_tokens(width: int, height: int, model_id: str) -> int:
    """Estimated image tokens for one image **on one model**.

    Token count is not a property of the image alone. The same frame costs
    different token counts on different models because they downscale to
    different maximum edges, so a single count fanned out across models is
    wrong — and it is wrong in the ledger's preflight, not just in a report.
    Compute per model; use ``count_tokens`` for the authoritative figure.
    """
    tier = image_tier_for(model_id)
    longest = max(width, height)
    if longest > tier.max_edge_px:
        scale = tier.max_edge_px / longest
        width = max(1, int(width * scale))
        height = max(1, int(height * scale))
    patches = -(-width // IMAGE_PATCH_PX) * -(-height // IMAGE_PATCH_PX)
    return min(patches, tier.max_tokens)


def estimate_frame_cost(
    model_id: str,
    width: int,
    height: int,
    prompt_tokens: int,
    output_tokens: int,
    requests: int = 1,
    batch: bool = True,
) -> dict[str, Any]:
    """Offline estimate for one model, tokens computed at that model's tier.

    One code path, taking the model as input — not one token count fanned out.
    """
    tokens = image_tokens(width, height, model_id) + prompt_tokens
    return {
        "model": model_id,
        "image_tier": image_tier_for(model_id).name,
        "input_tokens_per_request": tokens,
        "output_tokens_per_request": output_tokens,
        "requests": requests,
        "batch": batch,
        "usd": requests * cost_usd(model_id, tokens, output_tokens, batch=batch),
    }


def compare_models(
    width: int,
    height: int,
    prompt_tokens: int,
    output_tokens: int,
    requests: int = 1,
    batch: bool = True,
    model_ids: Iterable[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Per-model estimates from one shared code path.

    Figures across models do **not** sit at the rate-card ratio, because the
    token counts differ by resolution tier as well. Anything asserting a fixed
    Haiku:Opus ratio is enforcing a bug.
    """
    models = list(model_ids) if model_ids is not None else sorted(RATES)
    return {
        model: estimate_frame_cost(
            model, width, height, prompt_tokens, output_tokens, requests, batch
        )
        for model in models
    }
