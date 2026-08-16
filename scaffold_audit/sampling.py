"""The evaluation sample design: three samples, 55 frames, no reweighting.

Strata are defined by **the model's own output**, so every stratum size is known
exactly — a census of the screen's decisions, not an estimate of them. That is
what makes each naive proportion a valid estimate with no reweighting step. Do
not add one: at n=55 with ambiguous labels it is a footgun, and the design
exists precisely so it is not needed.

| Sample | n | Pool | What it estimates |
|---|---|---|---|
| A | 30 | frames the screen called POSITIVE | precision of the emitted review queue |
| B | 15 | screen-NEGATIVE frames at shed-adjacent cameras | miss rate **in that stratum only** |
| C | 10 | frames where the two models disagree | nothing — diagnostic only |

Sample B is **records-as-sampling-frame, not records-as-ground-truth**. The
human supplies every label; the permit record only decides which frames are
worth looking at. This superficially resembles a circular method — using
records to validate a system built on records — and it is not one, because no
permit ever becomes a label.

Sample C is excluded from every published number. Those frames are selected for
being the hardest, so folding them into A or B would bias both pessimistically.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from random import Random
from typing import Any, Iterable, Sequence

SAMPLE_A = "A_screen_positive"
SAMPLE_B = "B_miss_probe"
SAMPLE_C = "C_disagreement"

TARGET_A = 30
TARGET_B = 15
TARGET_C = 10
TARGET_TOTAL = TARGET_A + TARGET_B + TARGET_C

# At or below this, label the whole positive pool instead of sampling it: a
# census has zero sampling error and costs no more human time than a sample of
# 30 does at these sizes.
CENSUS_THRESHOLD = 60

DEFAULT_SEED = 20260816


@dataclass
class Stratum:
    name: str
    pool_size: int
    drawn: list[str] = field(default_factory=list)
    census: bool = False
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "pool_size": self.pool_size,
            "drawn": len(self.drawn),
            "census": self.census,
            "note": self.note,
            "frame_ids": self.drawn,
        }


def _draw(pool: Sequence[str], n: int, rng: Random) -> list[str]:
    """Simple random sample without replacement from a known-size pool."""
    ordered = sorted(pool)
    if len(ordered) <= n:
        return ordered
    return sorted(rng.sample(ordered, n))


def finite_population_factor(pool_size: int, drawn: int) -> float:
    """sqrt((N-n)/(N-1)), the finite population correction on the interval.

    Roughly 3 points narrower at N=100, n=30. Reported so an analysis can apply
    it; not applied here, because the correction belongs with the interval and
    this module draws frames rather than computing one.
    """
    if pool_size <= 1 or drawn >= pool_size:
        return 0.0
    return ((pool_size - drawn) / (pool_size - 1)) ** 0.5


def build_eval_sample(
    positive_frames: Iterable[str],
    negative_frames_at_shed_cameras: Iterable[str],
    disagreement_frames: Iterable[str],
    uncertain_frames: Iterable[str] = (),
    seed: int = DEFAULT_SEED,
) -> dict[str, Any]:
    """Draw all three samples and return the design plus the interleaved order.

    Every pool is a full census of a model-output category, so pool sizes are
    exact and each naive proportion is valid as-is.
    """
    rng = Random(seed)

    positives = sorted(set(positive_frames))
    negatives = sorted(set(negative_frames_at_shed_cameras))
    disagreements = sorted(set(disagreement_frames))
    uncertain = sorted(set(uncertain_frames))

    # A — precision of the emitted set. Census when the pool is small enough,
    # which removes sampling error rather than reducing it.
    if len(positives) <= CENSUS_THRESHOLD:
        stratum_a = Stratum(
            SAMPLE_A,
            pool_size=len(positives),
            drawn=positives,
            census=True,
            note=(
                f"Positive pool is {len(positives)} (<= {CENSUS_THRESHOLD}), so every "
                f"frame is labelled. Report a count; there is no sampling error."
            ),
        )
    else:
        stratum_a = Stratum(
            SAMPLE_A,
            pool_size=len(positives),
            drawn=_draw(positives, TARGET_A, rng),
            note=(
                "Simple random sample without replacement. The naive proportion is "
                "the estimate of review-queue precision, true by construction. "
                "Optional finite population correction: "
                f"{finite_population_factor(len(positives), TARGET_A):.4f}."
            ),
        )

    # B — miss probe, deliberately conditioned on the hardest negatives.
    stratum_b = Stratum(
        SAMPLE_B,
        pool_size=len(negatives),
        drawn=_draw(negatives, TARGET_B, rng),
        note=(
            "Screen-negative frames at cameras with at least one in-force shed "
            "within 150m. A uniform sample of model-negatives would mostly be "
            "highway frames where a miss is physically impossible; this spends "
            "all 15 where a miss can actually happen. NEVER report as corpus "
            "recall - it is conditioned on the hardest negatives. Records are the "
            "SAMPLING FRAME here, not ground truth: the human supplies every "
            "label and the permit only chooses which frames get looked at."
        ),
    )

    # C — diagnostic. Topped up from model-uncertain when disagreements are few.
    pool_c = disagreements[:]
    topped_up = 0
    if len(pool_c) < TARGET_C:
        extra = [f for f in uncertain if f not in set(pool_c)]
        needed = TARGET_C - len(pool_c)
        pool_c.extend(_draw(extra, needed, rng))
        topped_up = len(pool_c) - len(disagreements)
    stratum_c = Stratum(
        SAMPLE_C,
        pool_size=len(disagreements),
        drawn=_draw(pool_c, TARGET_C, rng),
        note=(
            "Diagnostic only, EXCLUDED FROM EVERY PUBLISHED NUMBER - these frames "
            "are selected for being the hardest, so folding them into A or B would "
            "bias both pessimistically. "
            + (f"Topped up with {topped_up} model-uncertain frame(s). " if topped_up else "")
            + "LIMITATION: the second-model pass runs on POSITIVES ONLY, so this "
            "pool can only contain frames where the stronger model rejects a "
            "weaker-model positive. It cannot contain weaker-model false "
            "negatives, and must not be described as a general disagreement set."
        ),
    )

    strata = [stratum_a, stratum_b, stratum_c]
    order = _interleave(strata, rng)
    return {
        "design": "eval-55-ABC",
        "seed": seed,
        "created_at": datetime.now(UTC).isoformat(),
        "target_total": TARGET_TOTAL,
        "drawn_total": len(order),
        "strata": [s.to_dict() for s in strata],
        "reweighting": (
            "None, by design. Strata are defined by the model's own output, so "
            "pool sizes are exact and each naive proportion is valid as-is."
        ),
        "rejected_strata": {
            "resolution": (
                "85% of frames are 352x240, so a random 30 draws about 26 there - "
                "correct and self-weighting. As a stratum it would force "
                "reweighting for no gain."
            ),
            "daylight": (
                "Handled at tier 0 by dropping low-luminance frames instead, which "
                "is why any claim must say 'on daylight frames'."
            ),
        },
        "frames": [
            {"frame_id": frame_id, "stratum": stratum, "order": index}
            for index, (frame_id, stratum) in enumerate(order)
        ],
    }


def _interleave(strata: Sequence[Stratum], rng: Random) -> list[tuple[str, str]]:
    """One pre-shuffled order mixing all three samples.

    A single randomised order is what makes early stopping safe: any prefix of
    a randomly ordered sample is still a random sample — provided the stopping
    point was not chosen by looking at the answers.
    """
    combined = [(frame_id, s.name) for s in strata for frame_id in s.drawn]
    rng.shuffle(combined)
    return combined


def write_eval_sample(design: dict[str, Any], path: Path, image_dir: Path) -> Path:
    """Write the design in the shape the labeller reads."""
    payload = dict(design)
    payload["frames"] = [
        {
            "frame_id": row["frame_id"],
            "image_path": f"{row['frame_id']}.jpg",
            "camera_id": row["frame_id"],
            "stratum": row["stratum"],
            "order": row["order"],
        }
        for row in design["frames"]
    ]
    payload["image_dir"] = str(image_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path
