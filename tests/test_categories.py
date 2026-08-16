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
BANNED_WORDS = ("illegal", "violation", "unpermitted", "offender")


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


def test_high_renewal_count_fires_at_four_sequences():
    records = [
        permit(f"202{i}-01-01", f"202{i}-06-01", sequence=i + 1, permit_id=f"P{i}")
        for i in range(4)
    ]
    assert "high_renewal_count" in categories_for(records)


def test_three_sequences_does_not_fire_high_renewal_count():
    records = [
        permit(f"202{i}-01-01", f"202{i}-06-01", sequence=i + 1, permit_id=f"P{i}")
        for i in range(3)
    ]
    assert "high_renewal_count" not in categories_for(records)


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


def test_unsafe_condition_on_file_for_unsafe_and_swarmp():
    records = [permit("2024-01-01", "2024-06-01")]
    assert "unsafe_condition_on_file" in categories_for(records, fisp=fisp("UNSAFE"))
    assert "unsafe_condition_on_file" in categories_for(records, fisp=fisp("SWARMP"))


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


def test_no_active_facade_work_fires_when_no_facade_filing_matched():
    found = categories_for([permit("2015-01-01", "2026-01-01")], fisp=None)
    assert "no_active_facade_work" in found


def test_signed_off_permit_unexpired():
    records = [permit("2026-01-01", "2027-01-01", status="Signed-off")]
    assert "signed_off_permit_unexpired" in categories_for(records)


def test_permit_churn_by_operator_requires_the_aggregate():
    records = [permit("2015-01-01", "2026-01-01", permittee="ACME SCAFFOLD LLC")]
    assert "permit_churn_by_operator" not in categories_for(records)
    assert "permit_churn_by_operator" in categories_for(
        records, churn_permittees={"ACME SCAFFOLD LLC"}
    )


def test_churn_permittees_counts_distinct_long_standing_buildings():
    timelines = [
        build_timeline(
            str(index),
            "Sidewalk Shed",
            [permit("2015-01-01", "2026-01-01", bin_=str(index), permittee="ACME SCAFFOLD LLC")],
        )
        for index in range(6)
    ]
    assert churn_permittees(timelines)["ACME SCAFFOLD LLC"] == 6


def test_churn_ignores_short_duration_buildings():
    timelines = [
        build_timeline(
            str(index),
            "Sidewalk Shed",
            [permit("2024-01-01", "2024-03-01", bin_=str(index), permittee="ACME SCAFFOLD LLC")],
        )
        for index in range(6)
    ]
    assert churn_permittees(timelines) == {}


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
    findings = classify_timeline(
        timeline, AS_OF, fisp=fisp("UNSAFE"), churn_permittees={"ACME SCAFFOLD LLC"}
    )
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


def test_spec_declares_exactly_ten_categories():
    assert len(ALL_CATEGORIES) == 10
