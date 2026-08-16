"""The ten case categories (SPEC.md section 4).

Every finding carries an evidence class - ``records``, ``pixels`` or ``both`` -
so the review UI can show what a case actually rests on.

Language rules are binding here (SPEC.md section 5): findings say *observed*,
*on file* and *no matching record found*. They never say illegal, violation or  spec-rule-text
unpermitted (spec-rule-text). A case is a question for a reviewer, not a determination.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Iterable, Mapping

from .socrata import FispRecord
from .timeline import (
    DAYS_PER_YEAR,
    EXTENDED_DURATION_DAYS,
    HIGH_RENEWAL_COUNT,
    LONG_STANDING_DAYS,
    Timeline,
)

EVIDENCE_RECORDS = "records"
EVIDENCE_PIXELS = "pixels"
EVIDENCE_BOTH = "both"

# FISP statuses. UNSAFE and SWARMP both describe a facade needing work, but they
# are not the same severity: SWARMP is "Safe With A Repair And Maintenance
# Programme", the routine and modal outcome, while UNSAFE is the exceptional one.
FISP_UNSAFE_STATUS = "UNSAFE"
FISP_SWARMP_STATUS = "SWARMP"
FISP_SAFE_STATUS = "SAFE"
FISP_CONDITION_STATUSES = frozenset({FISP_UNSAFE_STATUS, FISP_SWARMP_STATUS})

# Why a building has no facade filing. FISP applies to buildings of six storeys
# and above, so absence is usually scope, never a clean bill of health.
FISP_NO_MATCH_REASON = "building_not_in_fisp_scope_or_no_filing"

# Reasons a camera observation could not be tied to a permit record. An absent
# match is a data gap, never an illegality signal (SPEC.md section 4). spec-rule-text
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
    """Render a span in years using the same year length as the thresholds.

    Sharing ``DAYS_PER_YEAR`` matters: with 365.25 here and 365 in the
    thresholds, a span sitting exactly on the five-year threshold printed
    "5.0 years" while the threshold itself meant something slightly different.
    """
    return f"{days / DAYS_PER_YEAR:.1f} years"


def rank_within_priority(timeline: Timeline, as_of: date) -> tuple[int, int, int]:
    """Ordering key applied *within* a priority band.

    Priority is a coarse band; without this a 3,467-day shed and a 366-day shed
    read identically. Duration leads, because duration is the product.
    """
    return (
        -timeline.elapsed_coverage_days(as_of),
        -timeline.n_renewals,
        -timeline.longest_gap_days,
    )


# --- site priority -----------------------------------------------------------
#
# Priority is derived from the SITE, not taken as min() over per-category
# constants. Under the old scheme a category's priority was a hardcoded
# constant and the site took the minimum, so any "low" category that could only
# fire alongside a "high" one was unreachable by construction — first churn,
# then facade_status_not_on_file, both with the identical defect. Moving which
# category is low never fixed it, because the mechanism was the problem: a
# three-valued field with one unreachable value is a two-valued field with a
# misleading name.
#
# Weights are integers so a site's band is explainable: the drivers are
# reported alongside the score, and a reviewer can see what put a case where.

WEIGHT_LONG_STANDING = 6  # >= 5y, enough on its own to reach high
WEIGHT_MULTI_YEAR = 4  # >= 3y
WEIGHT_EXTENDED = 2  # >= 1y
WEIGHT_FISP_UNSAFE = 4
WEIGHT_FISP_SWARMP = 2
WEIGHT_LONG_GAP = 2  # a gap of half a year or more
WEIGHT_GAP = 1
WEIGHT_MANY_RENEWALS = 2  # >= 8
WEIGHT_RENEWALS = 1  # >= HIGH_RENEWAL_COUNT
WEIGHT_SIGNED_OFF_UNEXPIRED = 1

HIGH_SCORE = 6
MEDIUM_SCORE = 3

MULTI_YEAR_DAYS = 3 * DAYS_PER_YEAR
LONG_GAP_DAYS = DAYS_PER_YEAR // 2
MANY_RENEWALS = 8


@dataclass(frozen=True)
class PriorityAssessment:
    priority: str
    score: int
    drivers: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {"priority": self.priority, "score": self.score, "drivers": self.drivers}


def assess_priority(
    timeline: Timeline, as_of: date, fisp: FispRecord | None = None
) -> PriorityAssessment:
    """Derive a site's priority band from the site's own facts."""
    score = 0
    drivers: list[str] = []
    duration = timeline.elapsed_coverage_days(as_of)

    if duration >= LONG_STANDING_DAYS:
        score += WEIGHT_LONG_STANDING
        drivers.append(f"coverage {duration}d (>= 5 years)")
    elif duration >= MULTI_YEAR_DAYS:
        score += WEIGHT_MULTI_YEAR
        drivers.append(f"coverage {duration}d (>= 3 years)")
    elif duration >= EXTENDED_DURATION_DAYS:
        score += WEIGHT_EXTENDED
        drivers.append(f"coverage {duration}d (>= 1 year)")

    if fisp is not None and fisp.current_status == FISP_UNSAFE_STATUS:
        score += WEIGHT_FISP_UNSAFE
        drivers.append("facade filing on file reports UNSAFE")
    elif fisp is not None and fisp.current_status == FISP_SWARMP_STATUS:
        score += WEIGHT_FISP_SWARMP
        drivers.append("facade filing on file reports SWARMP")

    if timeline.n_gaps and not timeline.has_unbounded_records:
        if timeline.longest_gap_days >= LONG_GAP_DAYS:
            score += WEIGHT_LONG_GAP
            drivers.append(f"longest coverage gap {timeline.longest_gap_days}d")
        else:
            score += WEIGHT_GAP
            drivers.append(f"{timeline.n_gaps} coverage gap(s) observed")

    if timeline.n_renewals >= MANY_RENEWALS:
        score += WEIGHT_MANY_RENEWALS
        drivers.append(f"{timeline.n_renewals} renewals on file")
    elif timeline.n_renewals >= HIGH_RENEWAL_COUNT:
        score += WEIGHT_RENEWALS
        drivers.append(f"{timeline.n_renewals} renewals on file")

    if timeline.signed_off_but_unexpired(as_of):
        score += WEIGHT_SIGNED_OFF_UNEXPIRED
        drivers.append("latest permit signed off, window still open")

    # An unmatched facade filing contributes nothing in either direction. It is
    # a gap in our records, and a gap is not evidence (SPEC.md section 4).

    if score >= HIGH_SCORE:
        priority = "high"
    elif score >= MEDIUM_SCORE:
        priority = "medium"
    else:
        priority = "low"
    return PriorityAssessment(priority=priority, score=score, drivers=drivers)


def classify_timeline(
    timeline: Timeline,
    as_of: date,
    fisp: FispRecord | None = None,
) -> list[Finding]:
    """Records-only categories. The two pixel-bearing categories are emitted by
    the Phase 3 camera pass, not here.

    Operator churn is deliberately not a finding — see ``ALL_CATEGORIES``.
    """
    findings: list[Finding] = []
    # Elapsed, not the permit window: a window running into the future must
    # not credit a site with time that has not happened.
    duration = timeline.elapsed_coverage_days(as_of)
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
                    "elapsed_coverage_days": duration,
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
                details={"elapsed_coverage_days": duration},
            )
        )

    # Triggered on the renewal row count, which is scoped to the building. The
    # old sequence-number trigger was scoped to a job filing and both missed
    # buildings with many short jobs and produced sentences where the renewal
    # count exceeded the sequence count.
    if timeline.n_renewals >= HIGH_RENEWAL_COUNT:
        findings.append(
            Finding(
                category="high_renewal_count",
                evidence_class=EVIDENCE_RECORDS,
                priority="medium",
                explanation=(
                    f"{timeline.n_renewals} renewal permits are on file for this building "
                    f"and work type, across {timeline.n_permits} permits in "
                    f"{timeline.n_job_filings} job filing(s)."
                ),
                details={
                    "n_renewals": timeline.n_renewals,
                    "n_permits": timeline.n_permits,
                    "n_job_filings": timeline.n_job_filings,
                    "total_sequence_depth": timeline.total_sequence_depth,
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

    # UNSAFE and SWARMP are not the same signal and must not share a priority.
    # SWARMP - "Safe With A Repair And Maintenance Program" - is the routine,
    # modal FISP outcome, and treating it as high made 97.5% of the high queue a
    # facade filing status in a product whose headline is duration.
    if fisp is not None and fisp.current_status == FISP_UNSAFE_STATUS:
        findings.append(
            Finding(
                category="unsafe_condition_on_file",
                evidence_class=EVIDENCE_RECORDS,
                priority="high",
                explanation=(
                    f"The most recent facade compliance filing on file reports status "
                    f"UNSAFE for cycle {fisp.cycle or 'unknown'}."
                ),
                details={
                    "current_status": fisp.current_status,
                    "cycle": fisp.cycle,
                    "filing_date": fisp.filing_date.isoformat() if fisp.filing_date else None,
                },
            )
        )
    elif fisp is not None and fisp.current_status == FISP_SWARMP_STATUS:
        findings.append(
            Finding(
                category="facade_condition_on_file",
                evidence_class=EVIDENCE_RECORDS,
                priority="medium",
                explanation=(
                    f"The most recent facade compliance filing on file reports status "
                    f"SWARMP - safe with a repair and maintenance programme - for cycle "
                    f"{fisp.cycle or 'unknown'}. This is a routine filing outcome on its own."
                ),
                details={
                    "current_status": fisp.current_status,
                    "cycle": fisp.cycle,
                    "filing_date": fisp.filing_date.isoformat() if fisp.filing_date else None,
                },
            )
        )

    # The intersection is the interesting thing, and it was previously buried
    # among thousands of peers at identical priority: a shed that has stood for
    # years AND a facade condition on file is a different question from either
    # fact alone. 154 sites on the 2026-08-16 snapshot.
    if is_long_standing and fisp is not None and fisp.current_status in FISP_CONDITION_STATUSES:
        findings.append(
            Finding(
                category="long_standing_with_facade_condition",
                evidence_class=EVIDENCE_RECORDS,
                priority="high",
                explanation=(
                    f"Coverage has been continuous for {_years(duration)} and the most "
                    f"recent facade filing on file reports {fisp.current_status}. The "
                    f"duration and the facade condition are both on file for this building."
                ),
                details={
                    "elapsed_coverage_days": duration,
                    "current_status": fisp.current_status,
                    "cycle": fisp.cycle,
                },
            )
        )

    # An unmatched FISP record is a data gap, not a SAFE reading. FISP covers
    # buildings of 6+ storeys, so absence usually means the building is out of
    # scope for the programme. Treating absence as evidence is the reasoning
    # error SPEC.md section 4 forbids for the camera categories; it is forbidden
    # here for the same reason.
    if is_long_standing and fisp is not None and fisp.current_status == FISP_SAFE_STATUS:
        findings.append(
            Finding(
                category="no_active_facade_work",
                evidence_class=EVIDENCE_RECORDS,
                priority="medium",
                explanation=(
                    f"Coverage has been continuous for {_years(duration)} and the most "
                    f"recent facade filing on file reports SAFE. No open facade remediation "
                    f"is on file to account for the duration."
                ),
                details={
                    "elapsed_coverage_days": duration,
                    "fisp_status": fisp.current_status,
                    "fisp_matched": True,
                },
            )
        )
    elif is_long_standing and fisp is None:
        findings.append(
            Finding(
                category="facade_status_not_on_file",
                evidence_class=EVIDENCE_RECORDS,
                priority="low",
                explanation=(
                    f"Coverage has been continuous for {_years(duration)}, and no facade "
                    f"compliance filing was matched for this building. This is a gap in the "
                    f"available records - FISP covers buildings of six storeys and above - "
                    f"and says nothing about the facade's condition."
                ),
                details={
                    "elapsed_coverage_days": duration,
                    "fisp_matched": False,
                    "match_failure_reason": FISP_NO_MATCH_REASON,
                },
            )
        )

    return findings


def dominant_permittee(timeline: Timeline) -> str:
    """The permittee named on the most rows, which survives a mid-chain change
    of contractor better than reading only the latest row.

    Public because the churn signal is a site attribute rather than a finding,
    so the report layer needs it.
    """
    counts: dict[str, int] = {}
    for record in timeline.records:
        name = record.permittee_business_name.strip()
        if name:
            counts[name] = counts.get(name, 0) + 1
    if not counts:
        return ""
    return max(counts.items(), key=lambda item: (item[1], item[0]))[0]


def churn_permittees(
    timelines: Iterable[Timeline],
    as_of: date,
    min_buildings: int = CHURN_MIN_BUILDINGS,
) -> dict[str, int]:
    """Permittees holding long-standing coverage on ``min_buildings`` or more
    distinct buildings. Aggregate signal, computed across the whole snapshot."""
    buildings: dict[str, set[str]] = {}
    for timeline in timelines:
        if timeline.elapsed_coverage_days(as_of) < LONG_STANDING_DAYS:
            continue
        permittee = dominant_permittee(timeline)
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


# permit_churn_by_operator is deliberately absent: it is a SITE ATTRIBUTE, not a
# finding. As a finding it could only fire on long-standing buildings, which
# always co-emit a high-priority finding, so its "low" priority was unreachable
# through the min() that sets site priority — the queue had zero low-priority
# sites by construction rather than because the data said so.
ALL_CATEGORIES: Mapping[str, str] = {
    "long_standing_shed": EVIDENCE_RECORDS,
    "extended_duration_shed": EVIDENCE_RECORDS,
    "high_renewal_count": EVIDENCE_RECORDS,
    "coverage_gap_observed": EVIDENCE_RECORDS,
    "no_active_facade_work": EVIDENCE_RECORDS,
    "facade_status_not_on_file": EVIDENCE_RECORDS,
    "unsafe_condition_on_file": EVIDENCE_RECORDS,
    "facade_condition_on_file": EVIDENCE_RECORDS,
    "long_standing_with_facade_condition": EVIDENCE_RECORDS,
    "signed_off_permit_unexpired": EVIDENCE_RECORDS,
    "structure_visible_after_last_permit_expiry": EVIDENCE_BOTH,
    "structure_observed_coverage_unknown": EVIDENCE_BOTH,
}
