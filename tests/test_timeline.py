from __future__ import annotations

from datetime import date

import pytest

from scaffold_audit.socrata import PermitRecord
from scaffold_audit.timeline import (
    Span,
    build_timeline,
    build_timelines,
    gaps_between,
    merge_spans,
)


def d(text: str) -> date:
    return date.fromisoformat(text)


def permit(
    issued: str | None,
    expired: str | None,
    *,
    bin_: str = "1000001",
    work_type: str = "Sidewalk Shed",
    filing_reason: str = "Initial Permit",
    sequence: int | None = 1,
    status: str = "Permit Issued",
    permittee: str = "ACME SCAFFOLD LLC",
    permit_id: str = "P1",
) -> PermitRecord:
    return PermitRecord(
        permit_id=permit_id,
        job_filing_number="J1",
        bin=bin_,
        bbl="1000010001",
        work_type=work_type,
        filing_reason=filing_reason,
        sequence_number=sequence,
        permit_status=status,
        issued_date=d(issued) if issued else None,
        approved_date=d(issued) if issued else None,
        expired_date=d(expired) if expired else None,
        house_no="1",
        street_name="BROADWAY",
        borough="Manhattan",
        zip_code="10001",
        latitude=40.7,
        longitude=-74.0,
        permittee_business_name=permittee,
        owner_name="OWNER",
        owner_business_name="OWNER LLC",
        job_description="sidewalk shed",
        source_dataset="rbx6-tga4",
    )


# --- Span ---


def test_single_day_span_counts_as_one_day():
    assert Span(d("2024-01-01"), d("2024-01-01")).days == 1


def test_span_length_is_inclusive():
    assert Span(d("2024-01-01"), d("2024-01-31")).days == 31


def test_span_rejects_inverted_dates():
    with pytest.raises(ValueError):
        Span(d("2024-02-01"), d("2024-01-01"))


def test_span_contains_is_inclusive_at_both_ends():
    span = Span(d("2024-01-01"), d("2024-01-31"))
    assert span.contains(d("2024-01-01"))
    assert span.contains(d("2024-01-31"))
    assert not span.contains(d("2023-12-31"))
    assert not span.contains(d("2024-02-01"))


# --- merging ---


def test_merge_overlapping_spans():
    merged = merge_spans(
        [Span(d("2024-01-01"), d("2024-03-01")), Span(d("2024-02-01"), d("2024-04-01"))]
    )
    assert merged == [Span(d("2024-01-01"), d("2024-04-01"))]


def test_merge_adjacent_spans_leaves_no_gap():
    # Expiring 01-31 and re-issued 02-01 is continuous coverage.
    merged = merge_spans(
        [Span(d("2024-01-01"), d("2024-01-31")), Span(d("2024-02-01"), d("2024-02-29"))]
    )
    assert merged == [Span(d("2024-01-01"), d("2024-02-29"))]
    assert gaps_between(merged) == []


def test_one_day_apart_is_a_gap_not_adjacency():
    merged = merge_spans(
        [Span(d("2024-01-01"), d("2024-01-31")), Span(d("2024-02-02"), d("2024-02-29"))]
    )
    assert len(merged) == 2
    gaps = gaps_between(merged)
    assert gaps == [Span(d("2024-02-01"), d("2024-02-01"))]
    assert gaps[0].days == 1


def test_merge_is_order_independent():
    spans = [Span(d("2024-05-01"), d("2024-06-01")), Span(d("2024-01-01"), d("2024-02-01"))]
    assert merge_spans(spans) == merge_spans(list(reversed(spans)))


def test_fully_contained_span_does_not_shorten_the_merge():
    merged = merge_spans(
        [Span(d("2024-01-01"), d("2024-12-31")), Span(d("2024-06-01"), d("2024-06-30"))]
    )
    assert merged == [Span(d("2024-01-01"), d("2024-12-31"))]


def test_merge_empty_input():
    assert merge_spans([]) == []
    assert gaps_between([]) == []


def test_gap_length_excludes_both_span_endpoints():
    merged = merge_spans(
        [Span(d("2024-01-01"), d("2024-01-31")), Span(d("2024-03-01"), d("2024-03-31"))]
    )
    gap = gaps_between(merged)[0]
    assert gap == Span(d("2024-02-01"), d("2024-02-29"))
    assert gap.days == 29


# --- timeline construction ---


def test_renewal_chain_is_one_continuous_span():
    records = [
        permit("2020-01-01", "2020-12-31", sequence=1),
        permit("2021-01-01", "2021-12-31", filing_reason="Renewal Permit Without Changes", sequence=2),
        permit("2022-01-01", "2022-12-31", filing_reason="Renewal Permit with Changes", sequence=3),
    ]
    timeline = build_timeline("1000001", "Sidewalk Shed", records)
    assert len(timeline.spans) == 1
    assert timeline.n_gaps == 0
    assert timeline.first_permit_date == d("2020-01-01")
    assert timeline.last_expiry_date == d("2022-12-31")
    assert timeline.total_covered_days == 1096  # 2020 is a leap year
    assert timeline.longest_span_days == 1096


def test_renewal_counting():
    records = [
        permit("2020-01-01", "2020-12-31", filing_reason="Initial Permit", sequence=1),
        permit("2021-01-01", "2021-12-31", filing_reason="Renewal Permit Without Changes", sequence=2),
        permit("2022-01-01", "2022-12-31", filing_reason="Renewal Permit with Changes", sequence=3),
    ]
    timeline = build_timeline("1000001", "Sidewalk Shed", records)
    assert timeline.n_permits == 3
    assert timeline.n_renewals == 2
    assert timeline.records_contributing_spans == 3


def test_sequence_depth_sums_across_job_filings():
    # sequence_number is scoped to a job filing; max() over the building took
    # the deepest single job and ignored every other one.
    from dataclasses import replace

    a = replace(permit("2020-01-01", "2020-06-01", sequence=3), job_filing_number="J1")
    b = replace(permit("2021-01-01", "2021-06-01", sequence=2), job_filing_number="J2")
    timeline = build_timeline("1000001", "Sidewalk Shed", [a, b])
    assert timeline.total_sequence_depth == 5
    assert timeline.n_job_filings == 2


def test_sequence_depth_counts_unpopulated_rows_individually():
    records = [permit("2020-01-01", "2020-12-31", sequence=None) for _ in range(3)]
    assert build_timeline("1000001", "Sidewalk Shed", records).total_sequence_depth == 3


def test_non_coverage_status_is_excluded_and_counted():
    records = [
        permit("2020-01-01", "2020-06-30", status="Permit Issued"),
        permit("2020-07-01", "2020-12-31", status="In Process"),
    ]
    timeline = build_timeline(
        "1000001", "Sidewalk Shed", records, non_coverage_statuses=frozenset({"In Process"})
    )
    assert timeline.records_excluded_by_status == 1
    assert timeline.spans == [Span(d("2020-01-01"), d("2020-06-30"))]


def test_status_exclusion_is_case_insensitive():
    records = [permit("2020-01-01", "2020-06-30", status="in process")]
    timeline = build_timeline(
        "1000001", "Sidewalk Shed", records, non_coverage_statuses=frozenset({"IN PROCESS"})
    )
    assert timeline.records_excluded_by_status == 1
    assert timeline.spans == []


def test_default_status_set_excludes_nothing_for_this_dataset():
    # rbx6-tga4's whole domain is {Permit Issued, Signed-off}; both count.
    records = [
        permit("2020-01-01", "2020-06-30", status="Permit Issued"),
        permit("2020-07-01", "2020-12-31", status="Signed-off"),
    ]
    timeline = build_timeline("1000001", "Sidewalk Shed", records)
    assert timeline.records_excluded_by_status == 0
    assert timeline.spans == [Span(d("2020-01-01"), d("2020-12-31"))]


def test_missing_dates_are_counted_not_dropped_silently():
    records = [
        permit("2020-01-01", "2020-12-31"),
        permit(None, "2021-12-31"),
        permit("2022-01-01", None),
    ]
    timeline = build_timeline("1000001", "Sidewalk Shed", records)
    assert timeline.records_missing_start == 1
    assert timeline.records_missing_end == 1
    assert timeline.n_permits == 3
    assert timeline.has_unbounded_records is True


def test_inverted_permit_window_is_counted_separately_from_a_null():
    # A null expiry is an absent value; an inverted window is a present but
    # contradictory one. Merging them hid 57 rows of a different bug class.
    timeline = build_timeline("1000001", "Sidewalk Shed", [permit("2021-01-01", "2020-01-01")])
    assert timeline.records_inverted_window == 1
    assert timeline.records_missing_end == 0
    assert timeline.spans == []
    assert timeline.has_unbounded_records is True


def test_complete_records_are_not_flagged_unbounded():
    timeline = build_timeline("1000001", "Sidewalk Shed", [permit("2020-01-01", "2020-12-31")])
    assert timeline.has_unbounded_records is False


# --- covered_on boundaries ---


def test_covered_on_boundaries():
    timeline = build_timeline("1000001", "Sidewalk Shed", [permit("2024-01-01", "2024-01-31")])
    assert timeline.covered_on(d("2024-01-01")) is True
    assert timeline.covered_on(d("2024-01-31")) is True
    assert timeline.covered_on(d("2023-12-31")) is False
    assert timeline.covered_on(d("2024-02-01")) is False


def test_covered_on_inside_a_gap_is_false():
    records = [permit("2024-01-01", "2024-01-31"), permit("2024-03-01", "2024-03-31")]
    timeline = build_timeline("1000001", "Sidewalk Shed", records)
    assert timeline.covered_on(d("2024-02-15")) is False
    assert timeline.covered_on(d("2024-03-01")) is True


def test_covered_on_with_no_spans_is_false():
    assert build_timeline("1000001", "Sidewalk Shed", []).covered_on(d("2024-01-01")) is False


# --- derived fields ---


def test_days_since_last_expiry_is_none_while_covered():
    timeline = build_timeline("1000001", "Sidewalk Shed", [permit("2024-01-01", "2024-12-31")])
    assert timeline.days_since_last_expiry(d("2024-06-01")) is None


def test_days_since_last_expiry_after_coverage_ends():
    timeline = build_timeline("1000001", "Sidewalk Shed", [permit("2024-01-01", "2024-01-31")])
    assert timeline.days_since_last_expiry(d("2024-02-10")) == 10


def test_longest_span_is_not_the_sum_of_spans():
    # A 2011 shed and a separate 2024 shed is not thirteen years of coverage.
    records = [permit("2011-01-01", "2011-12-31"), permit("2024-01-01", "2024-12-31")]
    timeline = build_timeline("1000001", "Sidewalk Shed", records)
    assert timeline.total_covered_days == 731
    assert timeline.longest_span_days == 366
    assert timeline.n_gaps == 1


def test_longest_gap_days():
    records = [
        permit("2020-01-01", "2020-01-31"),
        permit("2020-03-01", "2020-03-31"),
        permit("2021-01-01", "2021-01-31"),
    ]
    timeline = build_timeline("1000001", "Sidewalk Shed", records)
    assert timeline.n_gaps == 2
    assert timeline.gaps[0].days == 29  # 2020-02-01 .. 2020-02-29
    assert timeline.longest_gap_days == 275  # 2020-04-01 .. 2020-12-31


def test_signed_off_but_unexpired_uses_the_latest_issued_row():
    records = [
        permit("2020-01-01", "2020-12-31", status="Signed-off", permit_id="old"),
        permit("2026-01-01", "2027-01-01", status="Signed-off", permit_id="new"),
    ]
    timeline = build_timeline("1000001", "Sidewalk Shed", records)
    assert timeline.latest_record().permit_id == "new"
    assert timeline.signed_off_but_unexpired(d("2026-08-16")) is True


def test_signed_off_but_expired_does_not_fire():
    records = [permit("2020-01-01", "2020-12-31", status="Signed-off")]
    timeline = build_timeline("1000001", "Sidewalk Shed", records)
    assert timeline.signed_off_but_unexpired(d("2026-08-16")) is False


def test_issued_permit_unexpired_does_not_fire_signed_off_signal():
    records = [permit("2026-01-01", "2027-01-01", status="Permit Issued")]
    timeline = build_timeline("1000001", "Sidewalk Shed", records)
    assert timeline.signed_off_but_unexpired(d("2026-08-16")) is False


# --- grouping ---


def test_timelines_split_by_building_and_work_type():
    records = [
        permit("2020-01-01", "2020-12-31", bin_="1", work_type="Sidewalk Shed"),
        permit("2020-01-01", "2020-12-31", bin_="1", work_type="Supported Scaffold"),
        permit("2020-01-01", "2020-12-31", bin_="2", work_type="Sidewalk Shed"),
    ]
    timelines, unkeyed = build_timelines(records)
    assert len(timelines) == 3
    assert unkeyed == 0


def test_records_without_bin_fall_back_to_bbl():
    record = permit("2020-01-01", "2020-12-31", bin_="")
    timelines, unkeyed = build_timelines([record])
    assert unkeyed == 0
    assert timelines[0].building_key == "1000010001"


def test_records_with_neither_bin_nor_bbl_are_counted():
    from dataclasses import replace

    record = replace(permit("2020-01-01", "2020-12-31", bin_=""), bbl="")
    timelines, unkeyed = build_timelines([record])
    assert timelines == []
    assert unkeyed == 1


# --- elapsed vs permitted coverage ---


def test_elapsed_coverage_truncates_a_future_dated_window():
    """The permit window routinely runs past today — 73% of in-force windows do,
    by a median of 76 days. Reporting the window as "how long it has stood"
    credits the site with time that has not happened."""
    timeline = build_timeline("1", "Sidewalk Shed", [permit("2020-01-01", "2027-05-14")])
    as_of = d("2026-08-16")
    assert timeline.permitted_coverage_days() == 2691
    assert timeline.elapsed_coverage_days(as_of) == 2420
    assert timeline.future_dated_coverage_days(as_of) == 271


def test_a_fully_elapsed_span_reports_the_same_both_ways():
    timeline = build_timeline("1", "Sidewalk Shed", [permit("2020-01-01", "2020-12-31")])
    as_of = d("2026-08-16")
    assert timeline.elapsed_coverage_days(as_of) == timeline.permitted_coverage_days() == 366
    assert timeline.future_dated_coverage_days(as_of) == 0


def test_a_span_starting_in_the_future_contributes_no_elapsed_days():
    timeline = build_timeline("1", "Sidewalk Shed", [permit("2027-01-01", "2027-12-31")])
    assert timeline.elapsed_coverage_days(d("2026-08-16")) == 0


def test_elapsed_coverage_picks_the_longest_elapsed_not_the_longest_window():
    """A short window running far into the future must not outrank a long
    elapsed one."""
    records = [
        permit("2018-01-01", "2023-01-01", permit_id="old"),   # 1827d, all elapsed
        permit("2026-06-01", "2027-12-31", permit_id="new"),   # 578d window, 77d elapsed
    ]
    timeline = build_timeline("1", "Sidewalk Shed", records)
    as_of = d("2026-08-16")
    assert timeline.elapsed_coverage_days(as_of) == 1827
