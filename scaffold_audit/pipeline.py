from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

from .cameras import attach_local_snapshots, fetch_dot_cameras, materialize_snapshot
from .classifier import classify_case
from .cloud_storage import download_to_path, is_gs_uri, local_to_gs_uri, upload_directory
from .config import load_settings
from .detector import build_detector
from .matcher import PermitMatcher
from .models import Case
from .permits import load_permits


@dataclass
class CameraAuditResult:
    index: int
    cases: list[Case]
    camera_row: dict | None


def run_audit(args: argparse.Namespace) -> Path:
    settings = load_settings()
    run_id = args.run_id or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = settings.output_dir / run_id
    snapshot_dir = run_dir / "snapshots"
    run_dir.mkdir(parents=True, exist_ok=True)

    as_of = date.fromisoformat(args.as_of) if args.as_of else date.today()
    permit_csv: Path | str = settings.permit_csv
    if is_gs_uri(permit_csv):
        permit_csv = download_to_path(str(permit_csv), run_dir / "input" / "permits.csv")
    permits = load_permits(Path(permit_csv), as_of=as_of, dedupe=settings.dedupe_permits)
    cameras = fetch_dot_cameras(settings.dot_camera_api_url)
    cameras = attach_local_snapshots(cameras, settings.local_frame_dir)
    if settings.max_cameras:
        cameras = cameras[: settings.max_cameras]
    if args.limit:
        cameras = cameras[: args.limit]

    matcher = PermitMatcher(permits, settings.match_radius_m)
    detector = build_detector(settings)
    cases: list[Case] = []
    camera_rows: list[dict] = []

    def audit_camera(index: int, camera) -> CameraAuditResult:
        snapshot = materialize_snapshot(camera, snapshot_dir, use_live=args.live)
        if not snapshot:
            return CameraAuditResult(index=index, cases=[], camera_row=None)
        snapshot_ref = local_to_gs_uri(Path(snapshot), run_dir, settings.gcs_output_uri) or snapshot
        nearby = matcher.near_camera(camera)
        try:
            detections = detector.detect(snapshot, camera.name)
        except Exception as exc:
            print(f"detector_error camera={camera.name!r} error={exc}", flush=True)
            detections = []
        camera_cases: list[Case] = []
        if not detections:
            category, legal_status, priority, rationale = classify_case(None, nearby)
            if category != "no_case":
                camera_cases.append(
                    Case(
                        case_id=str(uuid4()),
                        run_id=run_id,
                        category=category,
                        legal_status=legal_status,
                        priority=priority,
                        review_status="needs_review",
                        camera=camera,
                        snapshot_path=snapshot_ref,
                        detection=None,
                        nearest_permit=nearby.nearest_lapsed or nearby.nearest,
                        nearby_permit_count=len(nearby.all_matches),
                        rationale=rationale,
                    )
                )
        for detection in detections:
            category, legal_status, priority, rationale = classify_case(detection, nearby)
            if category == "no_case":
                continue
            camera_cases.append(
                Case(
                    case_id=str(uuid4()),
                    run_id=run_id,
                    category=category,
                    legal_status=legal_status,
                    priority=priority,
                    review_status="needs_review",
                    camera=camera,
                    snapshot_path=snapshot_ref,
                    detection=detection,
                    nearest_permit=nearby.nearest_lapsed or nearby.nearest_active or nearby.nearest,
                    nearby_permit_count=len(nearby.all_matches),
                    rationale=rationale,
                )
            )
        return CameraAuditResult(
            index=index,
            cases=camera_cases,
            camera_row={
                "camera_id": camera.camera_id,
                "camera_name": camera.name,
                "area": camera.area,
                "latitude": camera.latitude,
                "longitude": camera.longitude,
                "snapshot_path": snapshot_ref,
                "nearby_permit_count": len(nearby.all_matches),
                "detections": len(detections),
                "emitted_cases": len(camera_cases),
            },
        )

    with ThreadPoolExecutor(max_workers=settings.detector_workers) as executor:
        futures = {
            executor.submit(audit_camera, index, camera): index
            for index, camera in enumerate(cameras, start=1)
        }
        completed = 0
        results: list[CameraAuditResult] = []
        for future in as_completed(futures):
            result = future.result()
            results.append(result)
            completed += 1
            if completed % 25 == 0 or completed == len(cameras):
                print(f"processed {completed}/{len(cameras)} cameras", flush=True)

    for result in sorted(results, key=lambda item: item.index):
        cases.extend(result.cases)
        if result.camera_row:
            camera_rows.append(result.camera_row)

    write_outputs(run_dir, cases, camera_rows, run_id, as_of)
    if settings.gcs_output_uri:
        uploaded = upload_directory(run_dir, settings.gcs_output_uri)
        print(f"uploaded {len(uploaded)} files to {settings.gcs_output_uri}")
    print(f"wrote {len(cases)} cases to {run_dir}")
    return run_dir


def write_outputs(
    run_dir: Path, cases: list[Case], camera_rows: list[dict], run_id: str, as_of: date
) -> None:
    cases_payload = [case.to_dict() for case in cases]
    (run_dir / "cases.json").write_text(json.dumps(cases_payload, indent=2), encoding="utf-8")
    (run_dir / "run_meta.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "as_of": as_of.isoformat(),
                "case_count": len(cases),
                "camera_count": len(camera_rows),
                "category_counts": dict(Counter(case.category for case in cases)),
                "legal_status_counts": dict(Counter(case.legal_status for case in cases)),
                "generated_at": datetime.now(UTC).isoformat(),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    with (run_dir / "cases.csv").open("w", newline="", encoding="utf-8") as f:
        fields = [
            "case_id",
            "category",
            "legal_status",
            "priority",
            "review_status",
            "camera_name",
            "camera_area",
            "camera_latitude",
            "camera_longitude",
            "snapshot_path",
            "detection_label",
            "detection_confidence",
            "detection_box_2d",
            "nearest_permit_id",
            "nearest_permit_status_bucket",
            "nearest_permit_expiration_date",
            "nearest_permit_distance_m",
            "nearest_permit_address",
            "rationale",
        ]
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for case in cases:
            writer.writerow(flatten_case(case))
    with (run_dir / "cameras.csv").open("w", newline="", encoding="utf-8") as f:
        if camera_rows:
            writer = csv.DictWriter(f, fieldnames=list(camera_rows[0]))
            writer.writeheader()
            writer.writerows(camera_rows)


def flatten_case(case: Case) -> dict:
    detection = case.detection
    permit = case.nearest_permit
    return {
        "case_id": case.case_id,
        "category": case.category,
        "legal_status": case.legal_status,
        "priority": case.priority,
        "review_status": case.review_status,
        "camera_name": case.camera.name,
        "camera_area": case.camera.area,
        "camera_latitude": case.camera.latitude,
        "camera_longitude": case.camera.longitude,
        "snapshot_path": case.snapshot_path,
        "detection_label": detection.label if detection else "",
        "detection_confidence": detection.confidence if detection else "",
        "detection_box_2d": json.dumps(detection.box_2d) if detection else "",
        "nearest_permit_id": permit.permit_id if permit else "",
        "nearest_permit_status_bucket": permit.status_bucket if permit else "",
        "nearest_permit_expiration_date": permit.expiration_date if permit else "",
        "nearest_permit_distance_m": permit.distance_m if permit else "",
        "nearest_permit_address": permit.address if permit else "",
        "rationale": case.rationale,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run one-shot NYC scaffold audit.")
    parser.add_argument("--run-id", default="")
    parser.add_argument("--as-of", default="")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--live", action="store_true", help="Download fresh DOT images.")
    run_audit(parser.parse_args())


if __name__ == "__main__":
    main()
