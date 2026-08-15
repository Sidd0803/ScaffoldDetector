from __future__ import annotations

import csv
from datetime import date, datetime
from pathlib import Path

from .models import Permit


def _parse_float(value: str | None) -> float | None:
    try:
        if value is None or value.strip() == "":
            return None
        return float(value)
    except ValueError:
        return None


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    text = value.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def _first(row: dict[str, str], *names: str) -> str:
    for name in names:
        value = row.get(name)
        if value:
            return value.strip()
    return ""


def load_permits(path: Path, as_of: date, dedupe: bool = True) -> list[Permit]:
    permits: list[tuple[Permit, date | None, date | None]] = []
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            expiration = _first(row, "expiration_date", "expired_date")
            expiration_dt = _parse_date(expiration)
            issued_dt = _parse_date(_first(row, "issuance_date", "issued_date", "approved_date"))
            lat = _parse_float(_first(row, "gis_latitude", "latitude"))
            lon = _parse_float(_first(row, "gis_longitude", "longitude"))
            work_type = _first(row, "permit_subtype", "work_type")
            permit_id = _first(row, "permit_si_no", "work_permit", "job__", "job_filing_number")
            house = _first(row, "house__", "house_no")
            street = _first(row, "street_name")
            borough = _first(row, "borough")
            permit_status = _first(row, "permit_status", "filing_status", "filing_reason")
            status_bucket = "unknown"
            if expiration_dt:
                status_bucket = "active" if expiration_dt >= as_of else "lapsed"
            permit = Permit(
                    permit_id=permit_id,
                    source=path.name,
                    borough=borough,
                    house_number=house,
                    street_name=street,
                    work_type=work_type,
                    permit_status=permit_status,
                    expiration_date=expiration_dt.isoformat() if expiration_dt else "",
                    latitude=lat,
                    longitude=lon,
                    address=" ".join(part for part in [house, street, borough] if part),
                    raw={**row, "_status_bucket": status_bucket},
                )
            permits.append((permit, expiration_dt, issued_dt))
    if not dedupe:
        return [permit for permit, _, _ in permits]
    return _dedupe_latest_permits(permits)


def _dedupe_latest_permits(
    permits: list[tuple[Permit, date | None, date | None]]
) -> list[Permit]:
    latest: dict[tuple[str, str, str, str], tuple[Permit, date | None, date | None]] = {}
    for permit, expiration_dt, issued_dt in permits:
        key = _permit_location_key(permit)
        existing = latest.get(key)
        if not existing:
            latest[key] = (permit, expiration_dt, issued_dt)
            continue
        _, existing_expiration, existing_issued = existing
        current_rank = (expiration_dt or date.min, issued_dt or date.min, permit.permit_id)
        existing_rank = (
            existing_expiration or date.min,
            existing_issued or date.min,
            existing[0].permit_id,
        )
        if current_rank > existing_rank:
            latest[key] = (permit, expiration_dt, issued_dt)
    return [permit for permit, _, _ in latest.values()]


def _permit_location_key(permit: Permit) -> tuple[str, str, str, str]:
    raw = permit.raw
    building_key = (
        str(raw.get("bin__") or raw.get("bin") or "").strip()
        or str(raw.get("bbl") or "").strip()
        or f"{permit.house_number}|{permit.street_name}|{permit.borough}".upper()
    )
    latlon_key = ""
    if permit.latitude is not None and permit.longitude is not None:
        latlon_key = f"{permit.latitude:.5f},{permit.longitude:.5f}"
    return (
        building_key,
        permit.work_type.upper(),
        permit.street_name.upper(),
        latlon_key,
    )
