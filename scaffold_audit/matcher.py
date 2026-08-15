from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from .geo import haversine_m
from .models import Camera, Permit, PermitMatch


@dataclass
class NearbyPermits:
    all_matches: list[PermitMatch]
    nearest: PermitMatch | None
    nearest_lapsed: PermitMatch | None
    nearest_active: PermitMatch | None


def _bucket_key(lat: float, lon: float, precision: int = 2) -> tuple[int, int]:
    return (round(lat * 10**precision), round(lon * 10**precision))


class PermitMatcher:
    def __init__(self, permits: list[Permit], radius_m: float) -> None:
        self.radius_m = radius_m
        self.index: dict[tuple[int, int], list[Permit]] = defaultdict(list)
        for permit in permits:
            if permit.latitude is None or permit.longitude is None:
                continue
            self.index[_bucket_key(permit.latitude, permit.longitude)].append(permit)

    def near_camera(self, camera: Camera) -> NearbyPermits:
        key = _bucket_key(camera.latitude, camera.longitude)
        candidates: list[Permit] = []
        for dlat in (-1, 0, 1):
            for dlon in (-1, 0, 1):
                candidates.extend(self.index.get((key[0] + dlat, key[1] + dlon), []))

        matches: list[PermitMatch] = []
        for permit in candidates:
            if permit.latitude is None or permit.longitude is None:
                continue
            distance = haversine_m(
                camera.latitude, camera.longitude, permit.latitude, permit.longitude
            )
            if distance <= self.radius_m:
                matches.append(
                    PermitMatch(
                        permit_id=permit.permit_id,
                        distance_m=round(distance, 1),
                        status_bucket=str(permit.raw.get("_status_bucket", "unknown")),
                        permit_status=permit.permit_status,
                        expiration_date=permit.expiration_date,
                        address=permit.address,
                        work_type=permit.work_type,
                    )
                )

        matches.sort(key=lambda item: item.distance_m)
        nearest_lapsed = next((m for m in matches if m.status_bucket == "lapsed"), None)
        nearest_active = next((m for m in matches if m.status_bucket == "active"), None)
        return NearbyPermits(
            all_matches=matches,
            nearest=matches[0] if matches else None,
            nearest_lapsed=nearest_lapsed,
            nearest_active=nearest_active,
        )

