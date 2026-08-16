"""Socrata ingest for the live BIN-keyed DOB NOW datasets.

Primary source is ``rbx6-tga4`` (DOB NOW: Build - Approved Permits). See SPEC.md
section 6 for why the legacy BIS sources are historical only and why the
``2jy7-cddj`` view is unusable.
"""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Iterable

DOMAIN = "https://data.cityofnewyork.us"

# DOB NOW: Build - Approved Permits. Present-tense source of record.
DATASET_PERMITS = "rbx6-tga4"
# DOB NOW: Safety - Facades Compliance Filings (FISP).
DATASET_FISP = "xubg-57si"

# Work types that put a structure over the sidewalk.
SHED_WORK_TYPES = ("Sidewalk Shed", "Supported Scaffold", "Suspended Scaffold")

# permit_status values that do NOT represent issued coverage. Empty for
# rbx6-tga4, whose entire domain is {Permit Issued, Signed-off} - both of which
# count. Kept configurable so a new status value cannot enter the corpus
# silently; the applied count is recorded in run_meta.json.
NON_COVERAGE_STATUSES: frozenset[str] = frozenset()

PAGE_SIZE = 50_000


class SocrataError(RuntimeError):
    pass


@dataclass
class Snapshot:
    """A cached pull, with the provenance the dossier is required to show."""

    dataset_id: str
    snapshot_date: str
    row_count: int
    rows: list[dict[str, Any]] = field(repr=False, default_factory=list)
    from_cache: bool = False

    def provenance(self) -> dict[str, Any]:
        return {
            "dataset_id": self.dataset_id,
            "snapshot_date": self.snapshot_date,
            "row_count": self.row_count,
            "from_cache": self.from_cache,
            "url": f"{DOMAIN}/d/{self.dataset_id}",
        }


def _get(dataset_id: str, params: dict[str, str], timeout: int = 120) -> list[dict[str, Any]]:
    url = f"{DOMAIN}/resource/{dataset_id}.json?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise SocrataError(f"{dataset_id} returned HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise SocrataError(f"{dataset_id} unreachable: {exc.reason}") from exc


def _quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def fetch_all(
    dataset_id: str,
    where: str | None = None,
    order: str = ":id",
    page_size: int = PAGE_SIZE,
    progress: bool = True,
) -> list[dict[str, Any]]:
    """Page through a dataset. ``order`` must be stable or paging will skip rows."""
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        params = {"$limit": str(page_size), "$offset": str(offset), "$order": order}
        if where:
            params["$where"] = where
        page = _get(dataset_id, params)
        rows.extend(page)
        if progress:
            print(f"  {dataset_id}: {len(rows)} rows", flush=True)
        if len(page) < page_size:
            return rows
        offset += page_size


def _cache_paths(
    cache_dir: Path, dataset_id: str, snapshot_date: str, where: str | None = None
) -> tuple[Path, Path]:
    """Cache key includes the filter.

    Keyed on dataset and date alone, adding a work type to ``SHED_WORK_TYPES``
    and re-running the same day silently reused the narrower pull — easy to hit
    while iterating, and invisible when it happens.
    """
    fingerprint = hashlib.sha256((where or "").encode("utf-8")).hexdigest()[:12]
    stem = f"{dataset_id}__{snapshot_date}__{fingerprint}"
    return cache_dir / f"{stem}.json", cache_dir / f"{stem}.meta.json"


def load_snapshot(
    dataset_id: str,
    cache_dir: Path,
    where: str | None = None,
    snapshot_date: str | None = None,
    refresh: bool = False,
) -> Snapshot:
    """Return a cached pull if one exists for ``snapshot_date``, else fetch it."""
    snapshot_date = snapshot_date or datetime.now(UTC).date().isoformat()
    cache_dir.mkdir(parents=True, exist_ok=True)
    data_path, meta_path = _cache_paths(cache_dir, dataset_id, snapshot_date, where)

    if data_path.exists() and not refresh:
        rows = json.loads(data_path.read_text(encoding="utf-8"))
        return Snapshot(dataset_id, snapshot_date, len(rows), rows, from_cache=True)

    print(f"fetching {dataset_id} (snapshot {snapshot_date})", flush=True)
    rows = fetch_all(dataset_id, where=where)
    data_path.write_text(json.dumps(rows), encoding="utf-8")
    meta_path.write_text(
        json.dumps(
            {
                "dataset_id": dataset_id,
                "snapshot_date": snapshot_date,
                "row_count": len(rows),
                "where": where,
                "fetched_at": datetime.now(UTC).isoformat(),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return Snapshot(dataset_id, snapshot_date, len(rows), rows)


def shed_permit_where(work_types: Iterable[str] = SHED_WORK_TYPES) -> str:
    joined = ",".join(_quote(work_type) for work_type in work_types)
    return f"work_type in({joined})"


def fetch_shed_permits(cache_dir: Path, **kwargs: Any) -> Snapshot:
    return load_snapshot(DATASET_PERMITS, cache_dir, where=shed_permit_where(), **kwargs)


def fetch_fisp(cache_dir: Path, **kwargs: Any) -> Snapshot:
    return load_snapshot(DATASET_FISP, cache_dir, **kwargs)


# --- parsing -----------------------------------------------------------------


def parse_date(value: Any) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_int(value: Any) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _text(row: dict[str, Any], key: str) -> str:
    return str(row.get(key) or "").strip()


@dataclass(frozen=True)
class PermitRecord:
    """One approved permit row, normalised. Every row is kept - Initial and
    Renewal alike - because the renewal chain is the coverage record."""

    permit_id: str
    job_filing_number: str
    bin: str
    bbl: str
    work_type: str
    filing_reason: str
    sequence_number: int | None
    permit_status: str
    issued_date: date | None
    approved_date: date | None
    expired_date: date | None
    house_no: str
    street_name: str
    borough: str
    zip_code: str
    latitude: float | None
    longitude: float | None
    permittee_business_name: str
    owner_name: str
    owner_business_name: str
    job_description: str
    source_dataset: str

    @property
    def is_renewal(self) -> bool:
        return self.filing_reason.lower().startswith("renewal")

    @property
    def is_signed_off(self) -> bool:
        return self.permit_status.strip().lower() == "signed-off"

    @property
    def address(self) -> str:
        parts = [self.house_no, self.street_name, self.borough]
        return " ".join(part for part in parts if part)

    @property
    def building_key(self) -> str:
        return self.bin or self.bbl

    def to_dict(self) -> dict[str, Any]:
        return {
            "permit_id": self.permit_id,
            "job_filing_number": self.job_filing_number,
            "bin": self.bin,
            "bbl": self.bbl,
            "work_type": self.work_type,
            "filing_reason": self.filing_reason,
            "sequence_number": self.sequence_number,
            "permit_status": self.permit_status,
            "issued_date": self.issued_date.isoformat() if self.issued_date else None,
            "expired_date": self.expired_date.isoformat() if self.expired_date else None,
            "address": self.address,
            "permittee_business_name": self.permittee_business_name,
            "owner_business_name": self.owner_business_name,
            "source_dataset": self.source_dataset,
        }


def parse_permit_row(row: dict[str, Any], source_dataset: str = DATASET_PERMITS) -> PermitRecord:
    return PermitRecord(
        permit_id=_text(row, "work_permit"),
        job_filing_number=_text(row, "job_filing_number"),
        bin=_text(row, "bin"),
        bbl=_text(row, "bbl"),
        work_type=_text(row, "work_type"),
        filing_reason=_text(row, "filing_reason"),
        sequence_number=parse_int(row.get("sequence_number")),
        permit_status=_text(row, "permit_status"),
        issued_date=parse_date(row.get("issued_date")),
        approved_date=parse_date(row.get("approved_date")),
        expired_date=parse_date(row.get("expired_date")),
        house_no=_text(row, "house_no"),
        street_name=_text(row, "street_name"),
        borough=_text(row, "borough"),
        zip_code=_text(row, "zip_code"),
        latitude=parse_float(row.get("latitude")),
        longitude=parse_float(row.get("longitude")),
        permittee_business_name=_text(row, "applicant_business_name"),
        owner_name=_text(row, "owner_name"),
        owner_business_name=_text(row, "owner_business_name"),
        job_description=_text(row, "job_description"),
        source_dataset=source_dataset,
    )


@dataclass(frozen=True)
class FispRecord:
    """One FISP (facade) compliance filing. Cycle cadence, not real time."""

    bin: str
    control_no: str
    cycle: str
    current_status: str
    filing_status: str
    filing_date: date | None
    submitted_on: date | None
    owner_business_name: str
    source_dataset: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "bin": self.bin,
            "control_no": self.control_no,
            "cycle": self.cycle,
            "current_status": self.current_status,
            "filing_date": self.filing_date.isoformat() if self.filing_date else None,
            "owner_business_name": self.owner_business_name,
            "source_dataset": self.source_dataset,
        }


def parse_fisp_row(row: dict[str, Any], source_dataset: str = DATASET_FISP) -> FispRecord:
    return FispRecord(
        bin=_text(row, "bin"),
        control_no=_text(row, "control_no"),
        cycle=_text(row, "cycle"),
        current_status=_text(row, "current_status").upper(),
        filing_status=_text(row, "filing_status").upper(),
        filing_date=parse_date(row.get("filing_date")),
        submitted_on=parse_date(row.get("submitted_on")),
        owner_business_name=_text(row, "owner_bus_name"),
        source_dataset=source_dataset,
    )


def latest_fisp_by_bin(records: Iterable[FispRecord]) -> dict[str, FispRecord]:
    """Most recent filing per BIN. Unlike permits, FISP status is a point-in-time
    state rather than an interval, so the latest filing is the current one."""
    latest: dict[str, FispRecord] = {}
    for record in records:
        if not record.bin:
            continue
        existing = latest.get(record.bin)
        if existing is None:
            latest[record.bin] = record
            continue
        current_key = (record.filing_date or date.min, record.submitted_on or date.min)
        existing_key = (existing.filing_date or date.min, existing.submitted_on or date.min)
        if current_key >= existing_key:
            latest[record.bin] = record
    return latest
