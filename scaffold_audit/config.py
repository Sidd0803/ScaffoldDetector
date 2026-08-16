from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .pricing import TIER_1_MODEL
from .spend import DEFAULT_MAX_SPEND_LIFETIME_USD, DEFAULT_MAX_SPEND_PER_RUN_USD


ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Settings:
    dot_camera_api_url: str
    permit_csv: str
    local_frame_dir: Path
    output_dir: Path
    data_cache_dir: Path
    detector_mode: str
    claude_model: str
    max_spend_usd: float
    max_lifetime_spend_usd: float
    gcp_project: str | None
    gcp_location: str
    match_radius_m: float
    max_cameras: int | None
    gcs_output_uri: str | None
    dedupe_permits: bool
    detector_workers: int


def load_settings() -> Settings:
    max_cameras_raw = os.getenv("MAX_CAMERAS", "").strip()
    return Settings(
        dot_camera_api_url=os.getenv(
            "DOT_CAMERA_API_URL", "https://webcams.nyctmc.org/api/cameras/"
        ),
        permit_csv=(
            os.getenv(
                "PERMIT_CSV",
                str(ROOT / "nyc_scaffold_permit_records_legacy_raw_sh_sf.csv"),
            )
        ),
        local_frame_dir=Path(os.getenv("LOCAL_FRAME_DIR", str(ROOT / "frames-rain"))),
        output_dir=Path(os.getenv("OUTPUT_DIR", str(ROOT / "runs"))),
        data_cache_dir=Path(os.getenv("DATA_CACHE_DIR", str(ROOT / "data_cache"))),
        detector_mode=os.getenv("DETECTOR_MODE", "mock").lower(),
        claude_model=os.getenv("CLAUDE_MODEL", TIER_1_MODEL),
        max_spend_usd=float(os.getenv("MAX_SPEND_USD", str(DEFAULT_MAX_SPEND_PER_RUN_USD))),
        max_lifetime_spend_usd=float(
            os.getenv("MAX_LIFETIME_SPEND_USD", str(DEFAULT_MAX_SPEND_LIFETIME_USD))
        ),
        gcp_project=os.getenv("GOOGLE_CLOUD_PROJECT") or os.getenv("GCP_PROJECT"),
        gcp_location=os.getenv("GCP_LOCATION", "global"),
        match_radius_m=float(os.getenv("MATCH_RADIUS_M", "200")),
        max_cameras=int(max_cameras_raw) if max_cameras_raw else None,
        gcs_output_uri=os.getenv("GCS_OUTPUT_URI"),
        dedupe_permits=os.getenv("DEDUPE_PERMITS", "true").lower() not in {"0", "false", "no"},
        detector_workers=max(1, int(os.getenv("DETECTOR_WORKERS", "8"))),
    )
