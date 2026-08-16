"""The ten case categories (SPEC.md section 4).

Every finding carries an evidence class - ``records``, ``pixels`` or ``both`` -
so the review UI can show what a case actually rests on.

Language rules are binding here (SPEC.md section 5): findings say *observed*,
*on file* and *no matching record found*. They never say illegal, violation or
unpermitted. A case is a question for a reviewer, not a determination.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Iterable, Mapping

from .socrata import FispRecord
from .timeline import (
    EXTENDED_DURATION_DAYS,
    HIGH_RENEWAL_SEQUENCES,
    LONG_STANDING_DAYS,
    Timeline,
)

EVIDENCE_RECORDS = "records"
EVIDENCE_PIXELS = "pixels"
EVIDENCE_BOTH = "both"

# FISP statuses that describe a facade requiring remedial work.
FISP_UNSAFE_STATUSES = frozenset({"UNSAFE", "SWARMP"})
FISP_SAFE_STATUS = "SAFE"

# Reasons a camera observation could not be tied to a permit record. An absent
# match is a data gap, never an illegality signal (SPEC.md section 4).
MATCH_FAILURE_REASONS = ("no_geocode", "outside_radius", "dataset_not_loaded")

# Number of distinct buildings a permittee must hold long-standing coverage on
# before the aggregate churn signal fires.
CHURN_MIN_BUILDINGS = 5


@dataclass(frozen=True)
class Finding:
    category: str
    evidence_class: str
    priority: str
    explanation: str
    details: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "evidence_class": self.evidence_class,
            "priority": self.priority,
            "explanation": self.explanation,
            "details": self.details,
        }


def _years(days: int) -> str:
    return f"{days / 365.25:.1f} years"


def classify_timeline(
    timeline: Timeline,
    as_of: date,
    fisp: FispRecord | None = None,
    churn_permittees: Iterable[str] = (),
) -> list[Finding]:
    """Records-only categories. The two pixel-bearing categories are emitted by
    the Phase 3 camera pass, not here."""
    findings: list[Finding] = []
    duration = timeline.longest_span_days
    is_long_standing = duration >= LONG_STANDING_DAYS

    if is_long_standing:
        findings.append(
            Finding(
                category="long_standing_shed",
                evidence_class=EVIDENCE_RECORDS,
                priority="high",
                explanation=(
                    f"Permit records on file show continuous coverage for "
                    f"{duration} days ({_years(duration)}) at this building."
                ),
                details={
                    "longest_span_days": duration,
                    "first_permit_date": timeline.first_permit_date.isoformat()
                    if timeline.first_permit_date
                    else None,
                },
            )
        )
    elif duration >= EXTENDED_DURATION_DAYS:
        findings.append(
            Finding(
                category="extended_duration_shed",
                evidence_class=EVIDENCE_RECORDS,
                priority="medium",
                explanation=(
                    f"Permit records on file show continuous coverage for "
                    f"{duration} days ({_years(duration)}) at this building."
                ),
                details={"longest_span_days": duration},
            )
        )

    if timeline.n_sequences >= HIGH_RENEWAL_SEQUENCES:
        findings.append(
            Finding(
                category="high_renewal_count",
                evidence_class=EVIDENCE_RECORDS,
                priority="medium",
                explanation=(
                    f"{timeline.n_sequences} permit sequences are on file for this "
                    f"building and work type, including {timeline.n_renewals} renewals."
                ),
                details={
                    "n_sequences": timeline.n_sequences,
                    "n_renewals": timeline.n_renewals,
                    "n_permits": timeline.n_permits,
                },
            )
        )

    # Suppressed when the corpus is incomplete: a gap inferred from records we
    # could not parse may be an artefact rather than a real lapse.
    if timeline.n_gaps and not timeline.has_unbounded_records:
        findings.append(
            Finding(
                category="coverage_gap_observed",
                evidence_class=EVIDENCE_RECORDS,
                priority="medium",
                explanation=(
                    f"{timeline.n_gaps} gap(s) observed between permit coverage spans; "
                    f"the longest is {timeline.longest_gap_days} days. This describes the "
                    f"records on file and does not establish what stood on the sidewalk."
                ),
                details={
                    "n_gaps": timeline.n_gaps,
                    "longest_gap_days": timeline.longest_gap_days,
                    "gaps": [gap.to_dict() for gap in timeline.gaps],
                },
            )
        )

    if timeline.signed_off_but_unexpired(as_of):
        latest = timeline.latest_record()
        findings.append(
            Finding(
                category="signed_off_permit_unexpired",
                evidence_class=EVIDENCE_RECORDS,
                priority="medium",
                explanation=(
                    "The most recent permit on file is signed off - work reported "
                    "complete - while its permit window has not yet expired. No sign-off "
                    "date is published, so coverage is counted through the full window."
                ),
                details={
                    "permit_id": latest.permit_id if latest else None,
                    "expired_date": latest.expired_date.isoformat()
                    if latest and latest.expired_date
                    else None,
                },
            )
        )

    if fisp is not None and fisp.current_status in FISP_UNSAFE_STATUSES:
        findings.append(
            Finding(
                category="unsafe_condition_on_file",
                evidence_class=EVIDENCE_RECORDS,
                priority="high",
                explanation=(
                    f"The most recent facade compliance filing on file reports status "
                    f"{fisp.current_status} for cycle {fisp.cycle or 'unknown'}."
                ),
                details={
                    "current_status": fisp.current_status,
                    "cycle": fisp.cycle,
                    "filing_date": fisp.filing_date.isoformat() if fisp.filing_date else None,
                },
            )
        )

    if is_long_standing and (fisp is None or fisp.current_status == FISP_SAFE_STATUS):
        on_file = (
            f"the most recent facade filing on file reports {FISP_SAFE_STATUS}"
            if fisp is not None
            else "no facade compliance filing was matched for this building"
        )
        findings.append(
            Finding(
                category="no_active_facade_work",
                evidence_class=EVIDENCE_RECORDS,
                priority="medium",
                explanation=(
                    f"Coverage has been continuous for {_years(duration)} and {on_file}. "
                    f"No open facade remediation is on file to account for the duration."
                ),
                details={
                    "longest_span_days": duration,
                    "fisp_status": fisp.current_status if fisp else None,
                    "fisp_matched": fisp is not None,
                },
            )
        )

    # Attached only to buildings that are themselves long-standing. The
    # permittee's citywide portfolio is context for this case, not a case of its
    # own, and tagging every building they touch would drown the queue.
    permittee = _dominant_permittee(timeline)
    if is_long_standing and permittee and permittee in set(churn_permittees):
        findings.append(
            Finding(
                category="permit_churn_by_operator",
                evidence_class=EVIDENCE_RECORDS,
                priority="low",
                explanation=(
                    f"The permittee on file, {permittee}, holds long-standing coverage "
                    f"across multiple buildings in this snapshot."
                ),
                details={"permittee_business_name": permittee},
            )
        )

    return findings


def _dominant_permittee(timeline: Timeline) -> str:
    """The permittee named on the most rows, which survives a mid-chain change
    of contractor better than reading only the latest row."""
    counts: dict[str, int] = {}
    for record in timeline.records:
        name = record.permittee_business_name.strip()
        if name:
            counts[name] = counts.get(name, 0) + 1
    if not counts:
        return ""
    return max(counts.items(), key=lambda item: (item[1], item[0]))[0]


def churn_permittees(
    timelines: Iterable[Timeline], min_buildings: int = CHURN_MIN_BUILDINGS
) -> dict[str, int]:
    """Permittees holding long-standing coverage on ``min_buildings`` or more
    distinct buildings. Aggregate signal, computed across the whole snapshot."""
    buildings: dict[str, set[str]] = {}
    for timeline in timelines:
        if timeline.longest_span_days < LONG_STANDING_DAYS:
            continue
        permittee = _dominant_permittee(timeline)
        if permittee:
            buildings.setdefault(permittee, set()).add(timeline.building_key)
    return {
        name: len(keys) for name, keys in buildings.items() if len(keys) >= min_buildings
    }


# --- Phase 3 camera categories -----------------------------------------------


def structure_visible_after_last_permit_expiry(
    timeline: Timeline, observation_date: date, camera_id: str, agreement: str
) -> Finding:
    """A structure was observed on a date not covered by any permit on file."""
    days = timeline.days_since_last_expiry(observation_date)
    return Finding(
        category="structure_visible_after_last_permit_expiry",
        evidence_class=EVIDENCE_BOTH,
        priority="high",
        explanation=(
            f"A structure was observed from camera {camera_id} on "
            f"{observation_date.isoformat()}, a date not covered by any permit on file "
            f"for this building ({days} days past the last coverage end). Camera bearing "
            f"is unknown, so the structure cannot be attributed to a specific building "
            f"from the image alone."
        ),
        details={
            "camera_id": camera_id,
            "observation_date": observation_date.isoformat(),
            "days_since_last_expiry": days,
            "frame_agreement": agreement,
            "camera_bearing": "unknown",
        },
    )


def structure_observed_coverage_unknown(
    camera_id: str, observation_date: date, failure_reason: str, agreement: str
) -> Finding:
    """A structure was observed but no permit record could be matched to it.

    Low priority by construction: absence of a match is a gap in our data, not
    evidence about the structure.
    """
    if failure_reason not in MATCH_FAILURE_REASONS:
        raise ValueError(
            f"failure_reason must be one of {MATCH_FAILURE_REASONS}, got {failure_reason!r}"
        )
    return Finding(
        category="structure_observed_coverage_unknown",
        evidence_class=EVIDENCE_BOTH,
        priority="low",
        explanation=(
            f"A structure was observed from camera {camera_id} on "
            f"{observation_date.isoformat()}, but no matching permit record was found "
            f"({failure_reason}). This is a gap in the available records rather than a "
            f"statement about the structure. Camera bearing is unknown."
        ),
        details={
            "camera_id": camera_id,
            "observation_date": observation_date.isoformat(),
            "match_failure_reason": failure_reason,
            "frame_agreement": agreement,
            "camera_bearing": "unknown",
        },
    )


ALL_CATEGORIES: Mapping[str, str] = {
    "long_standing_shed": EVIDENCE_RECORDS,
    "extended_duration_shed": EVIDENCE_RECORDS,
    "high_renewal_count": EVIDENCE_RECORDS,
    "coverage_gap_observed": EVIDENCE_RECORDS,
    "no_active_facade_work": EVIDENCE_RECORDS,
    "unsafe_condition_on_file": EVIDENCE_RECORDS,
    "signed_off_permit_unexpired": EVIDENCE_RECORDS,
    "permit_churn_by_operator": EVIDENCE_RECORDS,
    "structure_visible_after_last_permit_expiry": EVIDENCE_BOTH,
    "structure_observed_coverage_unknown": EVIDENCE_BOTH,
}
