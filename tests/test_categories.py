from __future__ import annotations

from datetime import date

import pytest

from scaffold_audit.categories import (
    ALL_CATEGORIES,
    Finding,
    churn_permittees,
    classify_timeline,
    structure_observed_coverage_unknown,
    structure_visible_after_last_permit_expiry,
)
from scaffold_audit.socrata import FispRecord
from scaffold_audit.timeline import build_timeline

from .test_timeline import d, permit

AS_OF = d("2026-08-16")

# SPEC.md section 5. These must not appear in any user-visible string.
BANNED_WORDS = ("illegal", "violation", "unpermitted", "offender")  # spec-rule-text


def fisp(status: str, bin_: str = "1000001") -> FispRecord:
    return FispRecord(
        bin=bin_,
        control_no="C1",
        cycle="9",
        current_status=status,
        filing_status=status,
        filing_date=d("2024-01-01"),
        submitted_on=d("2024-01-01"),
        owner_business_name="OWNER LLC",
        source_dataset="xubg-57si",
    )


def categories_for(records, **kwargs) -> set[str]:
    timeline = build_timeline("1000001", "Sidewalk Shed", records)
    return {finding.category for finding in classify_timeline(timeline, AS_OF, **kwargs)}


def test_long_standing_shed_fires_at_five_years():
    # 1825 days inclusive: 2020-01-01 through 2024-12-29.
    assert "long_standing_shed" in categories_for([permit("2020-01-01", "2024-12-29")])


def test_just_under_five_years_is_extended_not_long_standing():
    found = categories_for([permit("2020-01-01", "2024-12-28")])
    assert "extended_duration_shed" in found
    assert "long_standing_shed" not in found


def test_extended_duration_fires_at_one_year():
    assert "extended_duration_shed" in categories_for([permit("2024-01-01", "2024-12-30")])


def test_short_coverage_emits_no_duration_category():
    found = categories_for([permit("2024-01-01", "2024-03-01")])
    assert "extended_duration_shed" not in found
    assert "long_standing_shed" not in found


def test_duration_categories_are_mutually_exclusive():
    found = categories_for([permit("2010-01-01", "2026-01-01")])
    assert "long_standing_shed" in found
    assert "extended_duration_shed" not in found


RENEWAL = "Renewal Permit Without Changes"


def test_high_renewal_count_fires_at_four_renewals():
    records = [
        permit(f"202{i}-01-01", f"202{i}-06-01", filing_reason=RENEWAL, permit_id=f"P{i}")
        for i in range(4)
    ]
    assert "high_renewal_count" in categories_for(records)


def test_three_renewals_does_not_fire_high_renewal_count():
    records = [
        permit(f"202{i}-01-01", f"202{i}-06-01", filing_reason=RENEWAL, permit_id=f"P{i}")
        for i in range(3)
    ]
    assert "high_renewal_count" not in categories_for(records)


def test_many_permits_across_job_filings_still_fire():
    # Previously invisible: 714 covered sites with 6+ permits never fired,
    # because sequence numbers restart per job filing.
    from dataclasses import replace

    records = [
        replace(
            permit(f"20{10+i}-01-01", f"20{10+i}-06-01", sequence=1, permit_id=f"P{i}"),
            filing_reason=RENEWAL,
            job_filing_number=f"J{i}",
        )
        for i in range(6)
    ]
    assert "high_renewal_count" in categories_for(records)


def test_coverage_gap_observed():
    records = [permit("2024-01-01", "2024-01-31"), permit("2024-03-01", "2024-03-31")]
    assert "coverage_gap_observed" in categories_for(records)


def test_coverage_gap_suppressed_when_records_are_incomplete():
    # An unparseable row could be exactly the one that fills the hole.
    records = [
        permit("2024-01-01", "2024-01-31"),
        permit("2024-03-01", "2024-03-31"),
        permit("2024-02-01", None),
    ]
    assert "coverage_gap_observed" not in categories_for(records)


def test_unsafe_is_high_and_swarmp_is_a_separate_medium_category():
    # SWARMP is the routine, modal FISP outcome. Sharing a priority with UNSAFE
    # made 97.5% of the high queue a facade status field.
    records = [permit("2024-01-01", "2024-06-01")]
    unsafe = classify_timeline(
        build_timeline("1000001", "Sidewalk Shed", records), AS_OF, fisp=fisp("UNSAFE")
    )
    swarmp = classify_timeline(
        build_timeline("1000001", "Sidewalk Shed", records), AS_OF, fisp=fisp("SWARMP")
    )
    unsafe_finding = next(f for f in unsafe if f.category == "unsafe_condition_on_file")
    swarmp_finding = next(f for f in swarmp if f.category == "facade_condition_on_file")
    assert unsafe_finding.priority == "high"
    assert swarmp_finding.priority == "medium"
    assert "unsafe_condition_on_file" not in {f.category for f in swarmp}


def test_long_standing_with_facade_condition_is_its_own_top_category():
    # The intersection was previously buried among thousands of peers.
    for status in ("UNSAFE", "SWARMP"):
        found = classify_timeline(
            build_timeline("1000001", "Sidewalk Shed", [permit("2015-01-01", "2026-01-01")]),
            AS_OF,
            fisp=fisp(status),
        )
        intersection = next(
            f for f in found if f.category == "long_standing_with_facade_condition"
        )
        assert intersection.priority == "high"


def test_short_shed_with_facade_condition_is_not_the_intersection():
    found = categories_for([permit("2026-01-01", "2026-06-01")], fisp=fisp("SWARMP"))
    assert "long_standing_with_facade_condition" not in found


def test_safe_facade_status_does_not_fire_unsafe_category():
    records = [permit("2024-01-01", "2024-06-01")]
    assert "unsafe_condition_on_file" not in categories_for(records, fisp=fisp("SAFE"))


def test_no_active_facade_work_needs_long_standing_coverage():
    short = categories_for([permit("2024-01-01", "2024-06-01")], fisp=fisp("SAFE"))
    assert "no_active_facade_work" not in short
    long = categories_for([permit("2015-01-01", "2026-01-01")], fisp=fisp("SAFE"))
    assert "no_active_facade_work" in long


def test_no_active_facade_work_does_not_fire_when_facade_is_unsafe():
    found = categories_for([permit("2015-01-01", "2026-01-01")], fisp=fisp("UNSAFE"))
    assert "no_active_facade_work" not in found
    assert "unsafe_condition_on_file" in found


def test_unmatched_facade_filing_is_a_data_gap_not_a_safe_reading():
    # FISP covers buildings of 6+ storeys, so absence is scope, not a clean
    # bill of health. Treating it as SAFE is the reasoning error SPEC.md
    # section 4 forbids for the camera categories.
    found = classify_timeline(
        build_timeline("1000001", "Sidewalk Shed", [permit("2015-01-01", "2026-01-01")]),
        AS_OF,
        fisp=None,
    )
    categories = {f.category for f in found}
    assert "no_active_facade_work" not in categories
    gap = next(f for f in found if f.category == "facade_status_not_on_file")
    assert gap.priority == "low"
    assert gap.details["match_failure_reason"]
    assert gap.details["fisp_matched"] is False


def test_signed_off_permit_unexpired():
    records = [permit("2026-01-01", "2027-01-01", status="Signed-off")]
    assert "signed_off_permit_unexpired" in categories_for(records)


def test_churn_is_not_a_finding():
    # As a finding it could only fire on long-standing buildings, which always
    # co-emit a high finding, so its "low" priority was unreachable through the
    # min() that sets site priority. It is a site attribute instead.
    records = [permit("2015-01-01", "2026-01-01", permittee="ACME SCAFFOLD LLC")]
    assert "permit_churn_by_operator" not in categories_for(records)
    assert "permit_churn_by_operator" not in ALL_CATEGORIES


def test_low_priority_is_reachable():
    # Regression guard: the queue previously had zero low-priority sites by
    # construction rather than because the data said so.
    low = [c for c, _ in ALL_CATEGORIES.items()]
    found = classify_timeline(
        build_timeline("1000001", "Sidewalk Shed", [permit("2015-01-01", "2026-01-01")]),
        AS_OF,
        fisp=None,
    )
    assert any(f.priority == "low" for f in found), low


def test_churn_permittees_counts_distinct_long_standing_buildings():
    timelines = [
        build_timeline(
            str(index),
            "Sidewalk Shed",
            [permit("2015-01-01", "2026-01-01", bin_=str(index), permittee="ACME SCAFFOLD LLC")],
        )
        for index in range(6)
    ]
    assert churn_permittees(timelines, AS_OF)["ACME SCAFFOLD LLC"] == 6


def test_churn_ignores_short_duration_buildings():
    timelines = [
        build_timeline(
            str(index),
            "Sidewalk Shed",
            [permit("2024-01-01", "2024-03-01", bin_=str(index), permittee="ACME SCAFFOLD LLC")],
        )
        for index in range(6)
    ]
    assert churn_permittees(timelines, AS_OF) == {}


def test_no_findings_for_an_unremarkable_short_permit():
    assert categories_for([permit("2026-01-01", "2026-03-01", status="Permit Issued")]) == set()


# --- Phase 3 category constructors ---


def test_structure_observed_coverage_unknown_requires_a_known_failure_reason():
    with pytest.raises(ValueError):
        structure_observed_coverage_unknown("cam1", AS_OF, "because", "2/3")


def test_match_failure_is_low_priority():
    finding = structure_observed_coverage_unknown("cam1", AS_OF, "no_geocode", "2/3")
    assert finding.priority == "low"
    assert finding.details["match_failure_reason"] == "no_geocode"


def test_camera_findings_carry_the_bearing_caveat():
    timeline = build_timeline("1000001", "Sidewalk Shed", [permit("2020-01-01", "2020-12-31")])
    after = structure_visible_after_last_permit_expiry(timeline, AS_OF, "cam1", "3/3")
    unknown = structure_observed_coverage_unknown("cam1", AS_OF, "outside_radius", "2/3")
    for finding in (after, unknown):
        assert finding.details["camera_bearing"] == "unknown"
        assert "bearing is unknown" in finding.explanation


# --- language and shape guarantees ---


def _all_findings() -> list[Finding]:
    records = [
        permit("2015-01-01", "2020-01-01", sequence=1, permit_id="a"),
        permit("2020-06-01", "2026-12-01", sequence=5, permit_id="b", status="Signed-off"),
    ]
    timeline = build_timeline("1000001", "Sidewalk Shed", records)
    findings = classify_timeline(timeline, AS_OF, fisp=fisp("UNSAFE"))
    findings.append(structure_visible_after_last_permit_expiry(timeline, AS_OF, "cam1", "3/3"))
    findings.append(structure_observed_coverage_unknown("cam1", AS_OF, "no_geocode", "2/3"))
    return findings


def test_no_banned_language_in_any_explanation():
    for finding in _all_findings():
        lowered = finding.explanation.lower()
        for word in BANNED_WORDS:
            assert word not in lowered, f"{finding.category} says {word!r}"


def test_no_probability_styled_confidence_in_findings():
    for finding in _all_findings():
        assert "confidence" not in finding.explanation.lower()
        assert "confidence" not in finding.details
        assert "precision" not in finding.details
        assert "accuracy" not in finding.details


def test_every_emitted_category_is_declared_with_a_matching_evidence_class():
    for finding in _all_findings():
        assert finding.category in ALL_CATEGORIES
        assert ALL_CATEGORIES[finding.category] == finding.evidence_class


def test_every_finding_has_a_valid_priority():
    for finding in _all_findings():
        assert finding.priority in {"high", "medium", "low"}


def test_every_declared_category_has_a_valid_evidence_class():
    assert set(ALL_CATEGORIES.values()) <= {"records", "pixels", "both"}
    assert len(ALL_CATEGORIES) == 12


# --- F1: priority is derived from the site, not min() over constants ---


def timeline_for(records):
    return build_timeline("1000001", "Sidewalk Shed", records)


def test_all_three_priority_bands_are_reachable():
    """The original defect was structural, not a matter of which category was
    low: site priority was min() over per-category constants, so any low
    category that could only fire alongside a high one was unreachable. Two
    different categories were tried in the low slot and both inherited it."""
    from scaffold_audit.categories import assess_priority

    long_standing = assess_priority(
        timeline_for([permit("2015-01-01", "2026-01-01")]), AS_OF, fisp=fisp("UNSAFE")
    )
    # A three-year shed, or a one-year shed on a building with a facade repair
    # programme on file. Two years with nothing else is the baseline condition
    # for this corpus, not a distinguishing one, so it lands low by design.
    mid = assess_priority(
        timeline_for([permit("2023-01-01", "2026-06-01")]), AS_OF, fisp=None
    )
    weak = assess_priority(
        timeline_for([permit("2026-06-01", "2026-09-01", status="Signed-off")]), AS_OF
    )
    assert long_standing.priority == "high"
    assert mid.priority == "medium"
    assert weak.priority == "low"
    assert {long_standing.priority, mid.priority, weak.priority} == {"high", "medium", "low"}


def test_a_long_standing_shed_reaches_high_on_duration_alone():
    """Duration is the product; it must not need a facade filing to rank."""
    from scaffold_audit.categories import assess_priority

    assessment = assess_priority(
        timeline_for([permit("2015-01-01", "2026-01-01")]), AS_OF, fisp=None
    )
    assert assessment.priority == "high"


def test_a_data_gap_does_not_change_the_band():
    """An unmatched facade filing is absence of evidence, so it must not move
    a site up or down (SPEC.md section 4)."""
    from scaffold_audit.categories import assess_priority

    records = [permit("2024-01-01", "2026-01-01")]
    with_match = assess_priority(timeline_for(records), AS_OF, fisp=fisp("SAFE"))
    without = assess_priority(timeline_for(records), AS_OF, fisp=None)
    assert with_match.score == without.score


def test_unsafe_outranks_swarmp_at_equal_duration():
    from scaffold_audit.categories import assess_priority

    records = [permit("2025-01-01", "2026-06-01")]
    unsafe = assess_priority(timeline_for(records), AS_OF, fisp=fisp("UNSAFE"))
    swarmp = assess_priority(timeline_for(records), AS_OF, fisp=fisp("SWARMP"))
    assert unsafe.score > swarmp.score


def test_the_band_explains_itself():
    """A reviewer must be able to see what put a case where it is."""
    from scaffold_audit.categories import assess_priority

    assessment = assess_priority(
        timeline_for([permit("2015-01-01", "2026-01-01")]), AS_OF, fisp=fisp("UNSAFE")
    )
    assert assessment.drivers
    assert any("coverage" in d for d in assessment.drivers)
    assert any("UNSAFE" in d for d in assessment.drivers)
