"""Tier 0: free hygiene on the camera frame corpus.

Every frame dropped here is a frame no model is billed for, so this runs before
any spend is committed. Nothing is deleted from disk — frames are excluded from
the run and the reason is recorded, so a dropped frame can be audited rather
than silently vanishing.

Measured on the bundled 964-frame corpus: 16 frames are under 8KB (camera
offline placeholders rather than street scenes), and 5 of those are byte-identical
to each other, so the duplicate group is wholly contained in the undersized set.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

# Below this, a DOT snapshot is an offline placeholder or an error card, not a
# street scene. The corpus separates cleanly here: the largest dead frame is
# 7,506 bytes and the 10th percentile of live frames is 12,135.
MIN_FRAME_BYTES = 8192

DROP_UNDERSIZED = "undersized_frame"
DROP_DUPLICATE = "duplicate_frame"
DROP_NO_CANDIDATE_BUILDING = "no_candidate_building_in_radius"
DROP_UNREADABLE = "unreadable_frame"
DROP_UNDECODABLE = "undecodable_image"
DROP_LOW_LUMINANCE = "low_luminance_frame"

# Mean luminance on a 0-255 scale, measured on a 32x24 downsample. The corpus
# separates cleanly: three frames sit at or below 2.2 (effectively black) and
# the next darkest is 42.5, so the threshold has a wide margin on both sides.
#
# On this corpus the rule drops nothing new — all three black frames are
# already below the 8KB size rule. It is kept because a night capture would
# have a real population here, and because a rule that fires zero times today
# is cheaper to add now than to retrofit after a manifest is frozen.
MIN_MEAN_LUMINANCE = 20.0

# Above this long edge, a frame is downscaled rather than dropped. Only 24 of
# 964 frames exceed it, but the single 3840x2160 frame alone costs 4,784 image
# tokens — 41x a corpus-mode frame — for one camera's view. The detection task
# is "is a large static structure present", which that resolution does not
# help with, and downscaling also removes the model-tier distinction entirely
# for the whole corpus.
MAX_LONG_EDGE_PX = 1568


@dataclass
class FrameTriage:
    """What survived Tier 0, and why the rest did not."""

    kept: list[Path] = field(default_factory=list)
    dropped: dict[str, list[str]] = field(default_factory=dict)
    # Kept, but must be downscaled before submission.
    oversized: list[str] = field(default_factory=list)

    def drop(self, path: Path, reason: str) -> None:
        self.dropped.setdefault(reason, []).append(path.name)

    @property
    def dropped_count(self) -> int:
        return sum(len(names) for names in self.dropped.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            "frames_kept": len(self.kept),
            "frames_dropped": self.dropped_count,
            "dropped_by_reason": {
                reason: len(names) for reason, names in sorted(self.dropped.items())
            },
            "dropped_frames": {
                reason: sorted(names) for reason, names in sorted(self.dropped.items())
            },
            # INTENT: frames that qualify for downscaling. The OUTCOME —
            # frames actually rewritten — is frames_downscaled_for_submission,
            # recorded by the pipeline that does the rewriting.
            "frames_oversized_qualifying": len(self.oversized),
            "oversized_frames": sorted(self.oversized),
            "max_long_edge_px": MAX_LONG_EDGE_PX,
            "min_mean_luminance": MIN_MEAN_LUMINANCE,
        }


def frame_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def frame_stats(path: Path) -> tuple[tuple[int, int], float] | None:
    """``((width, height), mean_luminance)``, or ``None`` if it will not decode.

    A frame that cannot be decoded must be dropped rather than submitted: the
    API would reject it, and the failure would arrive as a batch error rather
    than as a fact about the corpus.
    """
    try:
        from PIL import Image
    except ImportError:  # Pillow absent: skip the checks that need pixels.
        return None
    try:
        with Image.open(path) as image:
            size = image.size
            grey = image.convert("L").resize((32, 24))
            pixels = list(grey.convert("L").tobytes())
    except Exception:
        return None
    return size, sum(pixels) / len(pixels)


def downscale_frame(path: Path, destination: Path, max_long_edge: int = MAX_LONG_EDGE_PX) -> Path:
    """Write a copy no larger than ``max_long_edge`` on its long side."""
    from PIL import Image

    destination.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(path) as image:
        width, height = image.size
        longest = max(width, height)
        if longest <= max_long_edge:
            destination.write_bytes(path.read_bytes())
            return destination
        scale = max_long_edge / longest
        resized = image.convert("RGB").resize(
            (max(1, round(width * scale)), max(1, round(height * scale))),
            Image.LANCZOS,
        )
        resized.save(destination, format="JPEG", quality=88)
    return destination


def triage_frames(
    paths: Iterable[Path],
    min_bytes: int = MIN_FRAME_BYTES,
    cameras_with_candidates: set[str] | None = None,
    min_luminance: float = MIN_MEAN_LUMINANCE,
    check_pixels: bool = True,
) -> FrameTriage:
    """Drop dead frames, duplicate frames, and frames no permit could explain.

    ``cameras_with_candidates`` is the set of frame stems that have at least one
    candidate building within the match radius. When supplied, frames outside it
    are dropped: a shed we cannot tie to any building record is not a case we can
    put in front of a reviewer, so paying a model to look at it buys nothing.
    Pass ``None`` to skip that check (Phase 1 and 2 have no geospatial index).
    """
    triage = FrameTriage()
    seen: dict[str, str] = {}

    for path in sorted(paths):
        try:
            size = path.stat().st_size
        except OSError:
            triage.drop(path, DROP_UNREADABLE)
            continue

        if size < min_bytes:
            triage.drop(path, DROP_UNDERSIZED)
            continue

        if cameras_with_candidates is not None and path.stem not in cameras_with_candidates:
            triage.drop(path, DROP_NO_CANDIDATE_BUILDING)
            continue

        try:
            digest = frame_digest(path)
        except OSError:
            triage.drop(path, DROP_UNREADABLE)
            continue

        if digest in seen:
            triage.drop(path, DROP_DUPLICATE)
            continue

        if check_pixels:
            stats = frame_stats(path)
            if stats is None:
                triage.drop(path, DROP_UNDECODABLE)
                continue
            size, luminance = stats
            if luminance < min_luminance:
                triage.drop(path, DROP_LOW_LUMINANCE)
                continue
            if max(size) > MAX_LONG_EDGE_PX:
                triage.oversized.append(path.name)

        seen[digest] = path.name
        triage.kept.append(path)

    return triage


def collect_frames(frame_dir: Path, suffixes: tuple[str, ...] = (".jpg", ".jpeg", ".png")) -> list[Path]:
    if not frame_dir.exists():
        return []
    return sorted(
        path
        for path in frame_dir.iterdir()
        if path.is_file() and path.suffix.lower() in suffixes
    )


# --- frozen eval universe ---------------------------------------------------

MANIFEST_NAME = "frame_manifest.json"


def write_manifest(triage: FrameTriage, path: Path, run_id: str) -> dict[str, Any]:
    """Freeze the tier-0 kept set as (filename, sha256) pairs.

    The eval sample is drawn from ONE named run's kept set. Re-running tier 0
    under a changed rule — a new luminance threshold, a different size floor —
    produces a different universe and invalidates any sample already in flight,
    so this is written only once the rules are final and is compared, not
    recomputed, thereafter.
    """
    payload = {
        "run_id": run_id,
        "frame_count": len(triage.kept),
        "tier0": triage.to_dict(),
        "frames": [
            {"filename": p.name, "sha256": frame_digest(p)} for p in triage.kept
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


class ManifestMismatch(RuntimeError):
    """The frames on disk are not the frames the manifest froze."""


def verify_manifest(path: Path, frame_dir: Path) -> dict[str, Any]:
    """Check every frozen frame is present and unchanged.

    Raises rather than warning: a sample drawn against a different universe is
    not a smaller sample, it is a different experiment.
    """
    payload = json.loads(path.read_text(encoding="utf-8"))
    missing: list[str] = []
    changed: list[str] = []
    for entry in payload["frames"]:
        candidate = frame_dir / entry["filename"]
        if not candidate.is_file():
            missing.append(entry["filename"])
        elif frame_digest(candidate) != entry["sha256"]:
            changed.append(entry["filename"])
    if missing or changed:
        raise ManifestMismatch(
            f"manifest {path} does not match {frame_dir}: "
            f"{len(missing)} missing, {len(changed)} changed. "
            f"The frozen eval universe has moved; do not draw a sample against it."
        )
    return {"verified": len(payload["frames"]), "run_id": payload.get("run_id")}
