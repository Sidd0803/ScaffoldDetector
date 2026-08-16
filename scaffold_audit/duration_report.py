"""Phase 1: the citywide sidewalk-shed duration report.

Runs on permit records alone. No camera, no API key, no geocoding, no inference
cost. This is the core of the product; the vision work corroborates it.

    python -m scaffold_audit.duration_report --limit 0
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from .categories import (
    assess_priority,
    churn_permittees,
    classify_timeline,
    dominant_permittee,
    rank_within_priority,
)
from .config import load_settings
from .socrata import (
    DATASET_FISP,
    DATASET_PERMITS,
    NON_COVERAGE_STATUSES,
    SHED_WORK_TYPES,
    SocrataError,
    fetch_fisp,
    fetch_shed_permits,
    latest_fisp_by_bin,
    parse_fisp_row,
    parse_permit_row,
)
from .timeline import EXTENDED_DURATION_DAYS, LONG_STANDING_DAYS, Timeline, build_timelines

PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def build_site_records(
    timelines: list[Timeline],
    as_of: date,
    fisp_by_bin: dict[str, Any],
    churn: dict[str, int],
    include_historical: bool = False,
) -> list[dict[str, Any]]:
    """Turn timelines into reviewable sites.

    By default only buildings whose coverage is in force on ``as_of`` are
    emitted. A shed that stood for two years and came down in 2018 is history,
    not a case, and including it buries the live queue several times over.
    """
    sites: list[dict[str, Any]] = []
    for timeline in timelines:
        if not include_historical and not timeline.covered_on(as_of):
            continue
        fisp = fisp_by_bin.get(timeline.bin)
        findings = classify_timeline(timeline, as_of, fisp=fisp)
        if not findings:
            continue
        # Derived from the site, not min() over per-category constants — under
        # which any low category that co-emits with a high one was unreachable.
        assessment = assess_priority(timeline, as_of, fisp=fisp)
        permittee = dominant_permittee(timeline)
        sites.append(
            {
                "site_id": f"{timeline.building_key}:{timeline.work_type}",
                "priority": assessment.priority,
                "priority_assessment": assessment.to_dict(),
                "categories": [finding.category for finding in findings],
                "findings": [finding.to_dict() for finding in findings],
                "timeline": timeline.to_dict(as_of),
                "fisp": fisp.to_dict() if fisp else None,
                # Site attributes: context that colours a case without being a
                # case of its own. Operator churn lives here rather than in
                # findings so it cannot distort the priority band.
                "attributes": {
                    "permittee_business_name": permittee,
                    "permittee_long_standing_buildings": churn.get(permittee, 0),
                    "permittee_holds_portfolio": permittee in churn,
                },
                "rank_key": list(rank_within_priority(timeline, as_of)),
            }
        )

    # Priority is a coarse band; rank_within_priority orders inside it so a
    # 3,467-day shed outranks a 366-day one rather than tying with it.
    sites.sort(
        key=lambda site: (
            PRIORITY_ORDER.get(site["priority"], 3),
            *site["rank_key"],
            site["site_id"],
        )
    )
    return sites


def write_outputs(
    run_dir: Path,
    sites: list[dict[str, Any]],
    meta: dict[str, Any],
    permits_by_site: dict[str, list[dict[str, Any]]] | None = None,
) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    # Permit rows live in a side file keyed by site_id. Embedded, they made
    # sites.json 56MB — fine as a file, punishing for a browser-based review UI.
    if permits_by_site is not None:
        (run_dir / "permits_by_site.json").write_text(
            json.dumps(permits_by_site), encoding="utf-8"
        )
    (run_dir / "sites.json").write_text(json.dumps(sites, indent=2), encoding="utf-8")
    (run_dir / "run_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    fields = [
        "site_id",
        "priority",
        "categories",
        "bin",
        "bbl",
        "address",
        "borough",
        "work_type",
        "first_permit_date",
        "last_expiry_date",
        "elapsed_coverage_days",
        "permitted_coverage_days",
        "total_covered_days",
        "covered_on_as_of",
        "days_since_last_expiry",
        "n_permits",
        "n_renewals",
        "n_job_filings",
        "total_sequence_depth",
        "n_gaps",
        "longest_gap_days",
        "has_unbounded_records",
        "fisp_status",
        "permittee_business_name",
        "permittee_long_standing_buildings",
    ]
    with (run_dir / "sites.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for site in sites:
            timeline = site["timeline"]
            writer.writerow(
                {
                    "site_id": site["site_id"],
                    "priority": site["priority"],
                    "categories": "|".join(site["categories"]),
                    "bin": timeline["bin"],
                    "bbl": timeline["bbl"],
                    "address": timeline["address"],
                    "borough": timeline["borough"],
                    "work_type": timeline["work_type"],
                    "first_permit_date": timeline["first_permit_date"] or "",
                    "last_expiry_date": timeline["last_expiry_date"] or "",
                    "elapsed_coverage_days": timeline["elapsed_coverage_days"],
                    "permitted_coverage_days": timeline["permitted_coverage_days"],
                    "total_covered_days": timeline["total_covered_days"],
                    "covered_on_as_of": timeline["covered_on_as_of"],
                    "days_since_last_expiry": timeline["days_since_last_expiry"]
                    if timeline["days_since_last_expiry"] is not None
                    else "",
                    "n_permits": timeline["n_permits"],
                    "n_renewals": timeline["n_renewals"],
                    "n_job_filings": timeline["n_job_filings"],
                    "total_sequence_depth": timeline["total_sequence_depth"],
                    "n_gaps": timeline["n_gaps"],
                    "longest_gap_days": timeline["longest_gap_days"],
                    "has_unbounded_records": timeline["has_unbounded_records"],
                    "fisp_status": (site["fisp"] or {}).get("current_status", ""),
                    "permittee_business_name": site["attributes"]["permittee_business_name"],
                    "permittee_long_standing_buildings": site["attributes"][
                        "permittee_long_standing_buildings"
                    ],
                }
            )


def summarise(
    timelines: list[Timeline],
    sites: list[dict[str, Any]],
    as_of: date,
    include_historical: bool = False,
) -> dict[str, Any]:
    currently_covered = [t for t in timelines if t.covered_on(as_of)]
    durations = sorted((t.elapsed_coverage_days(as_of) for t in currently_covered), reverse=True)
    ages = sorted(
        (t.age_since_first_permit_days(as_of) for t in currently_covered), reverse=True
    )
    return {
        "buildings_with_any_shed_history": len({t.building_key for t in timelines}),
        "timelines": len(timelines),
        "currently_covered_timelines": len(currently_covered),
        "currently_covered_buildings": len({t.building_key for t in currently_covered}),
        "duration_metric_definitions": {
            "elapsed_coverage_days": (
                "HEADLINE. Longest unbroken stretch of coverage that has actually "
                "elapsed by as_of. Breaks at any gap, and is truncated at today so "
                "a permit running into the future does not credit time that has not "
                "happened. Answers: how long has this shed actually stood?"
            ),
            "permitted_coverage_days": (
                "The same span including any part still to run. Answers: how long "
                "is this authorised for? 73% of in-force windows extend past today, "
                "by a median of 76 days, so this figure is systematically larger."
            ),
            "age_since_first_permit_days": (
                "Days from the first permit to as_of, ignoring gaps. This is what "
                "DOB's public shed map reports. Answers: how long has this site "
                "been shedded?"
            ),
        },
        "median_elapsed_coverage_days": durations[len(durations) // 2] if durations else 0,
        "mean_elapsed_coverage_days": round(sum(durations) / len(durations)) if durations else 0,
        "median_age_since_first_permit_days": ages[len(ages) // 2] if ages else 0,
        "mean_age_since_first_permit_days": round(sum(ages) / len(ages)) if ages else 0,
        "currently_covered_over_1y_elapsed": sum(
            1 for d in durations if d >= EXTENDED_DURATION_DAYS
        ),
        "currently_covered_over_5y_elapsed": sum(
            1 for d in durations if d >= LONG_STANDING_DAYS
        ),
        "currently_covered_over_5y_since_first_permit": sum(
            1 for a in ages if a >= LONG_STANDING_DAYS
        ),
        "sites_emitted": len(sites),
        "sites_scope": "all coverage history"
        if include_historical
        else "coverage in force on as_of",
        "priority_counts": dict(Counter(site["priority"] for site in sites)),
        "priority_model": (
            "Derived from site facts (coverage duration, facade filing status, "
            "gap length, renewal count, sign-off), not from per-category constants. "
            "Each site records its score and the drivers behind it."
        ),
        "category_counts": dict(
            Counter(category for site in sites for category in site["categories"])
        ),
    }


def run(args: argparse.Namespace) -> Path:
    settings = load_settings()
    as_of = date.fromisoformat(args.as_of) if args.as_of else date.today()
    run_id = args.run_id or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = settings.output_dir / run_id
    cache_dir = Path(args.cache_dir) if args.cache_dir else settings.data_cache_dir

    permits_snapshot = fetch_shed_permits(cache_dir, refresh=args.refresh)
    fisp_snapshot = fetch_fisp(cache_dir, refresh=args.refresh)

    permit_records = [parse_permit_row(row) for row in permits_snapshot.rows]
    fisp_records = [parse_fisp_row(row) for row in fisp_snapshot.rows]
    fisp_by_bin = latest_fisp_by_bin(fisp_records)

    # Built over the whole corpus, always. --limit truncates the emitted sites
    # at write time instead: truncating here made the ingest sums cover N
    # timelines while permit_rows_pulled covered the corpus, silently breaking
    # the reconciliation identity below.
    timelines, unkeyed = build_timelines(permit_records)

    # Churn is measured across current coverage only, so a contractor is not
    # flagged today for a portfolio they wound down years ago.
    churn = churn_permittees([t for t in timelines if t.covered_on(as_of)], as_of)
    sites = build_site_records(
        timelines, as_of, fisp_by_bin, churn, include_historical=args.include_historical
    )
    if args.limit:
        sites = sites[: args.limit]

    permits_by_site = {
        f"{t.building_key}:{t.work_type}": [r.to_dict() for r in t.records]
        for t in timelines
    }
    emitted = {site["site_id"] for site in sites}
    permits_by_site = {k: v for k, v in permits_by_site.items() if k in emitted}

    # Reconciliation identity, asserted rather than left to a human with a
    # calculator: every pulled row is either unkeyed, excluded by status,
    # missing a bound, or contributing a span.
    excluded_by_status = sum(t.records_excluded_by_status for t in timelines)
    missing_start = sum(t.records_missing_start for t in timelines)
    missing_end = sum(t.records_missing_end for t in timelines)
    inverted = sum(t.records_inverted_window for t in timelines)
    contributing = sum(t.records_contributing_spans for t in timelines)
    accounted = unkeyed + excluded_by_status + missing_start + missing_end + inverted + contributing
    if accounted != len(permit_records):
        raise AssertionError(
            f"row accounting does not balance: {accounted} accounted for vs "
            f"{len(permit_records)} pulled. A row is being dropped silently."
        )

    summary = summarise(timelines, sites, as_of, include_historical=args.include_historical)
    meta = {
        "run_id": run_id,
        "phase": "1-permit-timeline-core",
        "as_of": as_of.isoformat(),
        "generated_at": datetime.now(UTC).isoformat(),
        "sources": {
            "permits": permits_snapshot.provenance(),
            "fisp": fisp_snapshot.provenance(),
        },
        "coverage_convention": (
            "A permit is in force on day D when issued_date <= D <= expired_date. "
            "Both bounds inclusive. Every figure in this report uses this definition."
        ),
        "ingest": {
            "work_types": list(SHED_WORK_TYPES),
            "permit_rows_pulled": len(permit_records),
            "fisp_rows_pulled": len(fisp_records),
            "fisp_buildings": len(fisp_by_bin),
            "records_without_bin_or_bbl": unkeyed,
            "non_coverage_statuses_applied": sorted(NON_COVERAGE_STATUSES),
            "records_excluded_by_status": excluded_by_status,
            "records_missing_start_date": missing_start,
            "records_missing_end_date": missing_end,
            # Split out from missing_end: an expiry before its issuance is a
            # different data-quality problem, and was previously invisible.
            "records_inverted_window": inverted,
            "records_contributing_spans": contributing,
            "row_accounting_balances": accounted == len(permit_records),
            # Observes the CORPUS, not the configured exclusion set. If DOB adds
            # a status nobody listed, it shows up here on first appearance
            # instead of being silently counted as full coverage.
            "permit_status_counts_in_corpus": dict(
                Counter(record.permit_status for record in permit_records)
            ),
            "timelines_with_incomplete_records": sum(
                1 for t in timelines if t.has_unbounded_records
            ),
        },
        "limit_applied": args.limit or None,
        "summary": summary,
        "churn_permittees": dict(sorted(churn.items(), key=lambda kv: -kv[1])[:25]),
        "limitations": [
            "Candidate cases for human review. Not legal determinations.",
            "SIGN-OFF ASSUMPTION (the largest interpretive choice here): a permit "
            "whose status is Signed-off is counted as coverage through its full "
            "window, because no sign-off date is published. 1,576 in-force "
            "timelines rest on such a permit; excluding them would take covered "
            "buildings from 9,789 to 8,819 (-9.9%). Roughly one in ten buildings "
            "counted as having a shed standing are buildings whose own records "
            "report the work complete. See SPEC.md section 3.1.",
            "No accuracy, precision or confidence figures are reported; no labelled "
            "evaluation set exists for this tool.",
            f"{DATASET_PERMITS} covers the DOB NOW era only. Coverage that began before "
            "the DOB NOW migration is not represented.",
            f"{DATASET_FISP} reports on a filing-cycle cadence, not in real time.",
            "Coverage gaps are suppressed for buildings with unparseable permit rows, "
            "so the gap count is a floor rather than a total.",
        ],
    }

    write_outputs(run_dir, sites, meta, permits_by_site=permits_by_site)
    print(json.dumps(summary, indent=2))
    print(f"wrote {len(sites)} sites to {run_dir}")
    return run_dir


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", default="")
    parser.add_argument("--as-of", default="", help="Observation date, defaults to today.")
    parser.add_argument("--limit", type=int, default=0, help="Keep only the N longest timelines.")
    parser.add_argument("--cache-dir", default="", help="Override the raw-pull cache directory.")
    parser.add_argument("--refresh", action="store_true", help="Re-pull instead of using cache.")
    parser.add_argument(
        "--include-historical",
        action="store_true",
        help="Also emit buildings whose coverage ended before --as-of. Off by default: "
        "historical coverage is context, not a present-tense case.",
    )
    try:
        run(parser.parse_args())
    except SocrataError as exc:
        raise SystemExit(f"ingest failed: {exc}") from exc


if __name__ == "__main__":
    main()
