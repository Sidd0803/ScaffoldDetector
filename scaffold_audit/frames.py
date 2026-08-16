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


@dataclass
class FrameTriage:
    """What survived Tier 0, and why the rest did not."""

    kept: list[Path] = field(default_factory=list)
    dropped: dict[str, list[str]] = field(default_factory=dict)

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
        }


def frame_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def triage_frames(
    paths: Iterable[Path],
    min_bytes: int = MIN_FRAME_BYTES,
    cameras_with_candidates: set[str] | None = None,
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
