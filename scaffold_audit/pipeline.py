"""Phase 2: the vision screening pass.

Order is deliberate and enforced by the code, not by convention:

1. Tier 0 hygiene drops dead and duplicate frames. Free, so it runs first and
   shrinks everything downstream.
2. The spend ledger is created and the tier is preflighted. A run that cannot
   afford the work aborts here, before any request is sent.
3. The detector screens the surviving frames through the Message Batches API.

The permit join, multi-frame confirmation, and geocode-rate floor belong to
Phase 3; this pass emits observations, not cases. Nothing here decides
legality — an observation is a frame with a structure in it and nothing more.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from .config import load_settings
from .detector import Detector, build_detector, frames_to_requests
from .frames import MANIFEST_NAME, collect_frames, downscale_frame, triage_frames, write_manifest
from .models import Detection
from .pricing import RATES_AS_OF
from .spend import SpendLedger, SpendLimitExceeded, summarise_entries


def observation_row(frame_id: str, camera_name: str, detection: Detection | None) -> dict[str, Any]:
    return {
        "frame_id": frame_id,
        "camera_name": camera_name,
        "label": detection.label if detection else "",
        "box_2d": json.dumps(detection.box_2d) if detection else "",
        "evidence": detection.evidence if detection else "",
        "camera_bearing": "unknown",
    }


def run_screening(args: argparse.Namespace) -> Path:
    settings = load_settings()
    run_id = args.run_id or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = settings.output_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    as_of = date.fromisoformat(args.as_of) if args.as_of else date.today()

    # 1. Tier 0: free, so it runs before anything can be billed.
    frame_dir = Path(args.frame_dir) if args.frame_dir else settings.local_frame_dir
    frames = collect_frames(frame_dir)
    triage = triage_frames(frames)
    kept = triage.kept[: args.limit] if args.limit else triage.kept
    print(
        f"tier0: {len(frames)} frames -> {len(triage.kept)} kept, "
        f"{triage.dropped_count} dropped ({triage.to_dict()['dropped_by_reason']})",
        flush=True,
    )

    # Freeze the kept set. The eval sample is drawn from one named run's
    # universe, so it has to be recorded before anything downstream can move.
    write_manifest(triage, run_dir / MANIFEST_NAME, run_id)

    # Downscale the oversized frames rather than submitting them. Only 24 of
    # 964 exceed the cap, but one 4K frame alone costs 41x a corpus-mode frame
    # for no gain on a "is a large structure present" task — and once they are
    # downscaled, every frame in the corpus tokenises identically on both model
    # resolution tiers, so the tier distinction stops applying here at all.
    submit_paths = kept
    downscaled_count = 0
    if triage.oversized:
        oversized = set(triage.oversized)
        prepared_dir = run_dir / "prepared_frames"
        submit_paths = []
        for path in kept:
            if path.name in oversized:
                submit_paths.append(downscale_frame(path, prepared_dir / path.name))
                downscaled_count += 1
            else:
                submit_paths.append(path)
        # downscaled_count is the OUTCOME (frames actually rewritten), not
        # triage.oversized, which is the intent (frames that qualify).
        print(
            f"tier0: {len(triage.oversized)} frame(s) qualify for downscaling, "
            f"{downscaled_count} rewritten",
            flush=True,
        )

    # 2. The guardrail, before any request.
    ledger = SpendLedger.create(
        run_id=run_id,
        run_dir=run_dir,
        cache_dir=settings.data_cache_dir,
        max_run_usd=settings.max_spend_usd,
        max_lifetime_usd=settings.max_lifetime_spend_usd,
    )
    detector: Detector = build_detector(settings, ledger=ledger, tier="tier1")

    # 3. Screen.
    requests = frames_to_requests(submit_paths)
    results = detector.detect_batch(requests)

    rows: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    for request in requests:
        result = results.get(request.frame_id)
        if result is None or not result.ok:
            errors[request.frame_id] = result.error if result else "no_result_returned"
            continue
        for detection in result.detections:
            rows.append(observation_row(request.frame_id, request.camera_name, detection))

    write_outputs(
        run_dir, rows, triage, ledger, errors, run_id, as_of, detector,
        downscaled_count, len(requests)
    )
    # Submitted vs returned, kept apart: "screened N" read as N successfully
    # screened, when N was only what went out.
    returned = len(requests) - len(errors)
    print(
        f"submitted {len(requests)} frames, {returned} returned a result, "
        f"{len(errors)} errored; {len(rows)} observations, "
        f"${ledger.run_actual_usd:.4f} spent",
        flush=True,
    )
    return run_dir


def write_outputs(
    run_dir: Path,
    rows: list[dict[str, Any]],
    triage: Any,
    ledger: SpendLedger,
    errors: dict[str, str],
    run_id: str,
    as_of: date,
    detector: Detector,
    downscaled_count: int = 0,
    submitted: int = 0,
) -> None:
    (run_dir / "observations.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    fields = ["frame_id", "camera_name", "label", "box_2d", "evidence", "camera_bearing"]
    with (run_dir / "observations.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    (run_dir / "run_meta.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "phase": "2-vision-screening",
                "as_of": as_of.isoformat(),
                "generated_at": datetime.now(UTC).isoformat(),
                "detector": {"name": detector.name, "model": detector.model_id},
                "tier0": {**triage.to_dict(), "frames_downscaled_for_submission": downscaled_count},
                "frame_manifest": MANIFEST_NAME,
                "frames_submitted": submitted,
                "frames_returning_a_result": submitted - len(errors),
                "observations": len(rows),
                "label_counts": dict(Counter(row["label"] for row in rows)),
                "frames_with_errors": len(errors),
                "errors_by_reason": dict(Counter(errors.values())),
                "spend": {
                    "rates_as_of": RATES_AS_OF,
                    "actual_usd": round(ledger.run_actual_usd, 6),
                    "committed_usd": round(ledger.run_committed_usd, 6),
                    "remaining_usd": round(ledger.run_remaining_usd, 6),
                    "caps_usd": {
                        "per_run": ledger.max_run_usd,
                        "lifetime": ledger.max_lifetime_usd,
                    },
                    "by_tier": summarise_entries(ledger.entries),
                },
                "limitations": [
                    "Observations, not cases. No permit record has been consulted.",
                    "No accuracy, precision or confidence figures are reported; no labelled "
                    "evaluation set exists for this tool.",
                    "Camera bearing is unknown, so a structure in frame cannot be attributed "
                    "to a specific building.",
                    "Single-frame screening. Multi-frame confirmation arrives in Phase 3.",
                    "Oversized frames are downscaled to a 1568px long edge before "
                    "submission, after which every frame in this corpus tokenises "
                    "identically on both model resolution tiers.",
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", default="")
    parser.add_argument("--as-of", default="")
    parser.add_argument("--limit", type=int, default=0, help="Screen only the first N frames.")
    parser.add_argument("--frame-dir", default="", help="Override the local frame directory.")
    try:
        run_screening(parser.parse_args())
    except SpendLimitExceeded as exc:
        # The guardrail fired. Exit non-zero so a wrapper script stops too.
        raise SystemExit(f"spend cap reached, no work was billed: {exc}") from exc


if __name__ == "__main__":
    main()
