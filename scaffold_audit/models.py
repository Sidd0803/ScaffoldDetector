from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class Camera:
    camera_id: str
    name: str
    latitude: float
    longitude: float
    area: str
    is_online: bool
    image_url: str
    local_image_path: str | None = None


@dataclass(frozen=True)
class Permit:
    permit_id: str
    source: str
    borough: str
    house_number: str
    street_name: str
    work_type: str
    permit_status: str
    expiration_date: str
    latitude: float | None
    longitude: float | None
    address: str
    raw: dict[str, Any]


@dataclass(frozen=True)
class Detection:
    """One structure observed in one frame.

    Deliberately carries no confidence or score field. No labelled evaluation set
    exists for this tool, so any such number would be unfounded (SPEC.md decision
    4); ranking uses cross-frame agreement instead.
    """

    label: str
    box_2d: list[int]
    evidence: str


@dataclass(frozen=True)
class PermitMatch:
    permit_id: str
    distance_m: float
    status_bucket: str
    permit_status: str
    expiration_date: str
    address: str
    work_type: str


@dataclass(frozen=True)
class Case:
    case_id: str
    run_id: str
    category: str
    legal_status: str
    priority: str
    review_status: str
    camera: Camera
    snapshot_path: str
    detection: Detection | None
    nearest_permit: PermitMatch | None
    nearby_permit_count: int
    rationale: str

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        return payload
