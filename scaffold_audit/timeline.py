"""Permit coverage timelines, keyed on BIN (BBL fallback) per work type.

The unit of truth is a *coverage span*: a contiguous stretch of days on which at
least one issued permit was in force. Spans are built from every permit row -
Initial and Renewal alike - because the renewal chain is precisely what
establishes continuous coverage. The prototype's dedupe-to-latest path destroyed
that chain and has been removed rather than patched.

``Timeline.covered_on(observation_date)`` is the only field any legality-adjacent
logic may consult (SPEC.md section 3).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Iterable, Sequence

from .socrata import NON_COVERAGE_STATUSES, PermitRecord

ONE_DAY = timedelta(days=1)

# One constant, so a threshold and its rendering can never disagree about how
# long a year is.
DAYS_PER_YEAR = 365

LONG_STANDING_DAYS = 5 * DAYS_PER_YEAR
EXTENDED_DURATION_DAYS = 1 * DAYS_PER_YEAR
HIGH_RENEWAL_COUNT = 4


@dataclass(frozen=True)
class Span:
    """An inclusive [start, end] stretch of days."""

    start: date
    end: date

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise ValueError(f"span end {self.end} precedes start {self.start}")

    @property
    def days(self) -> int:
        """Inclusive length. A single-day span is 1 day, not 0."""
        return (self.end - self.start).days + 1

    def contains(self, day: date) -> bool:
        return self.start <= day <= self.end

    def to_dict(self) -> dict[str, Any]:
        return {"start": self.start.isoformat(), "end": self.end.isoformat(), "days": self.days}


def merge_spans(spans: Iterable[Span]) -> list[Span]:
    """Merge overlapping and *adjacent* spans.

    Adjacent means the next span starts the day after the current one ends: a
    permit expiring 2020-01-31 followed by one issued 2020-02-01 is continuous
    coverage, not two spans with a zero-day gap between them.
    """
    ordered = sorted(spans, key=lambda span: (span.start, span.end))
    merged: list[Span] = []
    for span in ordered:
        if merged and span.start <= merged[-1].end + ONE_DAY:
            previous = merged[-1]
            if span.end > previous.end:
                merged[-1] = Span(previous.start, span.end)
            continue
        merged.append(span)
    return merged


def gaps_between(spans: Sequence[Span]) -> list[Span]:
    """The holes between merged spans. Assumes ``spans`` is already merged."""
    return [
        Span(spans[index].end + ONE_DAY, spans[index + 1].start - ONE_DAY)
        for index in range(len(spans) - 1)
    ]


@dataclass
class Timeline:
    """Coverage history for one (building, work type) pair."""

    building_key: str
    work_type: str
    records: list[PermitRecord] = field(default_factory=list)
    spans: list[Span] = field(default_factory=list)
    gaps: list[Span] = field(default_factory=list)

    # Records that could not contribute a span, counted rather than dropped.
    records_missing_start: int = 0
    records_missing_end: int = 0
    # An expiry earlier than its issuance. Kept apart from missing_end because
    # it is a different data-quality problem: a null is an absent value, an
    # inverted window is a present but contradictory one.
    records_inverted_window: int = 0
    records_excluded_by_status: int = 0
    records_contributing_spans: int = 0

    @property
    def has_unbounded_records(self) -> bool:
        """True when some row could not be turned into a span.

        A gap computed from an incomplete corpus may be an artefact of the
        missing row rather than a real lapse in coverage, so this flag suppresses
        the gap category downstream (SPEC.md section 5: never over-claim).
        """
        return bool(
            self.records_missing_start
            or self.records_missing_end
            or self.records_inverted_window
        )

    # --- identity ---

    @property
    def bin(self) -> str:
        return self.records[0].bin if self.records else ""

    @property
    def bbl(self) -> str:
        return self.records[0].bbl if self.records else ""

    @property
    def address(self) -> str:
        return self.records[0].address if self.records else ""

    @property
    def borough(self) -> str:
        return self.records[0].borough if self.records else ""

    @property
    def latitude(self) -> float | None:
        return next((r.latitude for r in self.records if r.latitude is not None), None)

    @property
    def longitude(self) -> float | None:
        return next((r.longitude for r in self.records if r.longitude is not None), None)

    # --- derived coverage fields ---

    @property
    def first_permit_date(self) -> date | None:
        return self.spans[0].start if self.spans else None

    @property
    def last_expiry_date(self) -> date | None:
        return self.spans[-1].end if self.spans else None

    @property
    def total_covered_days(self) -> int:
        return sum(span.days for span in self.spans)

    @property
    def longest_span_days(self) -> int:
        """How long the structure has stood in one continuous stretch.

        This, not the sum, is the duration headline: a building permitted in
        2011 and again in 2024 has not had a shed up for thirteen years.
        """
        return max((span.days for span in self.spans), default=0)

    def elapsed_coverage_days(self, as_of: date) -> int:
        """Longest continuous coverage **that has actually happened** by ``as_of``.

        This is the duration headline. ``longest_span_days`` measures the permit
        *window*, which routinely runs into the future — 73% of currently
        covered timelines have a window extending past today, by a median of 76
        days — so reporting it as "how long the shed has stood" credits the site
        with time that has not yet elapsed. The worst case in the corpus reads
        3,467 days against 3,196 actually elapsed, because its permit runs to
        2027-05-14.

        A span starting after ``as_of`` contributes nothing.
        """
        best = 0
        for span in self.spans:
            if span.start > as_of:
                continue
            best = max(best, (min(span.end, as_of) - span.start).days + 1)
        return best

    def permitted_coverage_days(self) -> int:
        """The longest permit window, including any part still to run.

        Kept and reported separately: it answers "how long is this authorised
        for", which is a real question, but it is not "how long has it stood".
        """
        return self.longest_span_days

    def future_dated_coverage_days(self, as_of: date) -> int:
        """Days of the longest window that have not yet elapsed."""
        return max(0, self.longest_span_days - self.elapsed_coverage_days(as_of))

    def age_since_first_permit_days(self, as_of: date) -> int:
        """Days from the first permit to ``as_of``, **ignoring gaps**.

        This is a different question from :attr:`longest_span_days`, not a
        different estimate of the same one:

        * *age since first permit* — "how long has this site been shedded?"
          It is what DOB's public shed map reports.
        * *continuous coverage* — "how long has this shed been continuously
          permitted?" It breaks at any gap.

        A site with 8 years since its first permit but 3 years of continuous
        coverage is more interesting than either figure alone, so both ship and
        the definition travels next to each number. Continuous coverage
        mechanically yields fewer long-standing sites, which is the direction
        the definitional difference predicts.
        """
        first = self.first_permit_date
        if first is None or as_of < first:
            return 0
        return (as_of - first).days + 1

    def coverage_shortfall_days(self, as_of: date) -> int:
        """How much of the site's history is *not* covered by a single span."""
        return max(0, self.age_since_first_permit_days(as_of) - self.elapsed_coverage_days(as_of))

    @property
    def n_permits(self) -> int:
        return len(self.records)

    @property
    def n_renewals(self) -> int:
        return sum(1 for record in self.records if record.is_renewal)

    @property
    def n_job_filings(self) -> int:
        """Distinct DOB job filings covering this building and work type."""
        return len({r.job_filing_number for r in self.records if r.job_filing_number})

    @property
    def total_sequence_depth(self) -> int:
        """Summed permit-chain depth across every job filing at this building.

        ``sequence_number`` is scoped to a *job filing*, not to a building, so
        the old ``max()`` over the whole group measured the deepest single job
        and ignored the rest. On real data that both under- and over-reported:
        a building with 22 permits across many short jobs scored 3, while
        buildings rendered "7 permit sequences ... including 11 renewals" — a
        self-contradictory sentence, because the renewal count spanned jobs and
        the sequence count did not.
        """
        deepest: dict[str, int] = {}
        loose = 0
        for record in self.records:
            if record.sequence_number is None:
                loose += 1
                continue
            job = record.job_filing_number or f"__unkeyed__{id(record)}"
            deepest[job] = max(deepest.get(job, 0), record.sequence_number)
        return sum(deepest.values()) + loose

    @property
    def n_gaps(self) -> int:
        return len(self.gaps)

    @property
    def longest_gap_days(self) -> int:
        return max((gap.days for gap in self.gaps), default=0)

    def covered_on(self, day: date) -> bool:
        """Was an issued permit in force on ``day``?

        The only coverage question any legality-adjacent logic may ask.
        """
        return any(span.contains(day) for span in self.spans)

    def days_since_last_expiry(self, as_of: date) -> int | None:
        """Days elapsed since coverage last ended. ``None`` while still covered."""
        if not self.spans or self.covered_on(as_of):
            return None
        last_end = self.last_expiry_date
        assert last_end is not None
        return max(0, (as_of - last_end).days)

    def latest_record(self) -> PermitRecord | None:
        """Most recently issued row, used for the signed-off signal."""
        dated = [record for record in self.records if record.issued_date]
        if not dated:
            return self.records[0] if self.records else None
        return max(dated, key=lambda record: record.issued_date or date.min)

    def signed_off_but_unexpired(self, as_of: date) -> bool:
        """Latest permit reported complete, yet its window has not closed.

        Sign-off and expiry are independent in this dataset and no sign-off date
        column exists, so this is surfaced as a question for a reviewer rather
        than treated as a lapse (SPEC.md section 3.1).
        """
        latest = self.latest_record()
        if latest is None or not latest.is_signed_off:
            return False
        return bool(latest.expired_date and latest.expired_date > as_of)

    def to_dict(self, as_of: date) -> dict[str, Any]:
        return {
            "building_key": self.building_key,
            "bin": self.bin,
            "bbl": self.bbl,
            "address": self.address,
            "borough": self.borough,
            "work_type": self.work_type,
            "first_permit_date": self.first_permit_date.isoformat()
            if self.first_permit_date
            else None,
            "last_expiry_date": self.last_expiry_date.isoformat()
            if self.last_expiry_date
            else None,
            "total_covered_days": self.total_covered_days,
            # Three duration metrics, deliberately all present and explicitly
            # named. They answer different questions and are not interchangeable.
            # elapsed_coverage_days is the headline: what has actually happened.
            "elapsed_coverage_days": self.elapsed_coverage_days(as_of),
            "permitted_coverage_days": self.permitted_coverage_days(),
            "future_dated_coverage_days": self.future_dated_coverage_days(as_of),
            "age_since_first_permit_days": self.age_since_first_permit_days(as_of),
            "coverage_shortfall_days": self.coverage_shortfall_days(as_of),
            "covered_on_as_of": self.covered_on(as_of),
            "days_since_last_expiry": self.days_since_last_expiry(as_of),
            "n_permits": self.n_permits,
            "n_renewals": self.n_renewals,
            "n_job_filings": self.n_job_filings,
            "total_sequence_depth": self.total_sequence_depth,
            "n_gaps": self.n_gaps,
            "longest_gap_days": self.longest_gap_days,
            "has_unbounded_records": self.has_unbounded_records,
            "records_missing_start": self.records_missing_start,
            "records_missing_end": self.records_missing_end,
            "records_inverted_window": self.records_inverted_window,
            "records_excluded_by_status": self.records_excluded_by_status,
            "records_contributing_spans": self.records_contributing_spans,
            "spans": [span.to_dict() for span in self.spans],
            "gaps": [gap.to_dict() for gap in self.gaps],
        }


def build_timeline(
    building_key: str,
    work_type: str,
    records: Sequence[PermitRecord],
    non_coverage_statuses: frozenset[str] = NON_COVERAGE_STATUSES,
) -> Timeline:
    timeline = Timeline(building_key=building_key, work_type=work_type, records=list(records))
    excluded = {status.strip().lower() for status in non_coverage_statuses}
    raw_spans: list[Span] = []
    for record in records:
        if record.permit_status.strip().lower() in excluded:
            timeline.records_excluded_by_status += 1
            continue
        if record.issued_date is None:
            timeline.records_missing_start += 1
            continue
        if record.expired_date is None:
            timeline.records_missing_end += 1
            continue
        if record.expired_date < record.issued_date:
            # Inverted window; cannot be interpreted, so counted not guessed.
            timeline.records_inverted_window += 1
            continue
        raw_spans.append(Span(record.issued_date, record.expired_date))
        timeline.records_contributing_spans += 1

    timeline.spans = merge_spans(raw_spans)
    timeline.gaps = gaps_between(timeline.spans)
    return timeline


def build_timelines(
    records: Iterable[PermitRecord],
    non_coverage_statuses: frozenset[str] = NON_COVERAGE_STATUSES,
) -> tuple[list[Timeline], int]:
    """Group records into ``(building, work_type)`` timelines.

    Returns the timelines and the count of records dropped for having neither a
    BIN nor a BBL, so corpus loss is reported rather than silent.
    """
    grouped: dict[tuple[str, str], list[PermitRecord]] = {}
    unkeyed = 0
    for record in records:
        key = record.building_key
        if not key:
            unkeyed += 1
            continue
        grouped.setdefault((key, record.work_type), []).append(record)

    timelines = [
        build_timeline(building_key, work_type, group, non_coverage_statuses)
        for (building_key, work_type), group in grouped.items()
    ]
    return timelines, unkeyed
