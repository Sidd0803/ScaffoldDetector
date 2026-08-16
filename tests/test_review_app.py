"""Dossier UI tests.

Where a test guards a property rather than a return value, it is paired with a
negative case proving it goes red — a guard that cannot fail is worse than no
guard, because it reads as coverage.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


def build_run(tmp_path: Path, *, fisp=True, unbounded=False, future=0, signed_off=False) -> Path:
    run_dir = tmp_path / "runs" / "r1"
    run_dir.mkdir(parents=True)
    categories = ["long_standing_shed"]
    if signed_off:
        categories.append("signed_off_permit_unexpired")
    site = {
        "site_id": "1000001:Sidewalk Shed",
        "priority": "high",
        "priority_assessment": {"priority": "high", "score": 8, "drivers": ["coverage 3467d"]},
        "categories": categories,
        "findings": [
            {
                "category": "long_standing_shed",
                "evidence_class": "records",
                "priority": "high",
                "explanation": "Permit records on file show continuous coverage.",
                "details": {"elapsed_coverage_days": 3196},
            }
        ],
        "timeline": {
            "bin": "1000001",
            "bbl": "1000010001",
            "address": "9 BRUCKNER BOULEVARD BRONX",
            "borough": "BRONX",
            "work_type": "Sidewalk Shed",
            "elapsed_coverage_days": 3196,
            "permitted_coverage_days": 3196 + future,
            "future_dated_coverage_days": future,
            "age_since_first_permit_days": 3196,
            "coverage_shortfall_days": 0,
            "first_permit_date": "2017-11-16",
            "last_expiry_date": "2027-05-14",
            "n_permits": 15,
            "n_renewals": 14,
            "n_gaps": 0,
            "has_unbounded_records": unbounded,
            "spans": [{"start": "2017-11-16", "end": "2027-05-14", "days": 3467}],
            "gaps": [],
        },
        "fisp": {"current_status": "UNSAFE", "cycle": "9", "filing_date": "2024-01-01",
                 "owner_business_name": "OWNER LLC"} if fisp else None,
        "attributes": {
            "permittee_business_name": "SKYLINE SCAFFOLDING GROUP",
            "permittee_long_standing_buildings": 11,
            "permittee_holds_portfolio": True,
        },
    }
    (run_dir / "sites.json").write_text(json.dumps([site]))
    (run_dir / "permits_by_site.json").write_text(
        json.dumps({"1000001:Sidewalk Shed": [
            {"permit_id": "P1", "filing_reason": "Initial Permit",
             "permit_status": "Permit Issued", "issued_date": "2017-11-16",
             "expired_date": "2018-11-16"}
        ]})
    )
    (run_dir / "run_meta.json").write_text(json.dumps({
        "run_id": "r1",
        "as_of": "2026-08-16",
        "coverage_convention": "issued <= D <= expired, both bounds inclusive.",
        "sources": {
            "permits": {"dataset_id": "rbx6-tga4", "snapshot_date": "2026-08-16",
                        "row_count": 176834},
            "fisp": {"dataset_id": "xubg-57si", "snapshot_date": "2026-08-16",
                     "row_count": 86914},
        },
        "summary": {
            "currently_covered_buildings": 9789,
            "category_counts": {"long_standing_shed": 263},
            "duration_metric_definitions": {
                "elapsed_coverage_days": "HEADLINE. Longest unbroken stretch that elapsed.",
                "age_since_first_permit_days": "First permit to today, ignoring gaps.",
            },
        },
        "limitations": ["Candidate cases for human review."],
    }))
    (run_dir / "spend_ledger.json").write_text(json.dumps({
        "run_id": "r1", "rates_as_of": "2026-08-16",
        "caps_usd": {"per_run": 2.0, "lifetime": 20.0},
        "run_actual_usd": 0.31, "run_committed_usd": 0.64,
        "lifetime_committed_usd": 1.02,
    }))
    return run_dir


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    run_dir = build_run(tmp_path)
    from scaffold_audit import review_app

    monkeypatch.setattr(review_app, "RUN_DIR", run_dir)
    review_app._load.cache_clear()
    return TestClient(review_app.app)


def dossier(client, site_id="1000001:Sidewalk Shed"):
    return client.get(f"/api/site/{site_id}").json()


# --- listing ---


def test_index_renders(client):
    assert client.get("/").status_code == 200


def test_summary_exposes_run_provenance(client):
    payload = client.get("/api/summary").json()
    assert payload["run_id"] == "r1"
    assert payload["sources"]["permits"]["dataset_id"] == "rbx6-tga4"
    assert payload["coverage_convention"]


def test_site_list_is_paginated_not_whole(client):
    from scaffold_audit.review_app import PAGE_SIZE

    payload = client.get("/api/sites").json()
    assert payload["page_size"] == PAGE_SIZE
    assert len(payload["sites"]) <= PAGE_SIZE


def test_the_list_payload_omits_permits(client):
    """Permits are lazy-loaded; embedding them made the payload 56MB."""
    row = client.get("/api/sites").json()["sites"][0]
    assert "permits" not in row
    assert "findings" not in row
    assert row["address"]


def test_filters_narrow_the_list(client):
    assert client.get("/api/sites?priority=high").json()["total"] == 1
    assert client.get("/api/sites?priority=low").json()["total"] == 0
    assert client.get("/api/sites?category=long_standing_shed").json()["total"] == 1
    assert client.get("/api/sites?category=coverage_gap_observed").json()["total"] == 0
    assert client.get("/api/sites?q=bruckner").json()["total"] == 1
    assert client.get("/api/sites?q=nowhere").json()["total"] == 0


# --- the dossier ---


def test_permits_are_attached_on_the_detail_call(client):
    assert len(dossier(client)["permits"]) == 1


def test_unknown_site_is_404(client):
    assert client.get("/api/site/nope:Sidewalk Shed").status_code == 404


def test_provenance_names_the_dataset_and_snapshot_for_each_field(client):
    provenance = dossier(client)["provenance"]
    assert provenance["coverage, renewals, parties"]["dataset_id"] == "rbx6-tga4"
    assert provenance["coverage, renewals, parties"]["snapshot_date"] == "2026-08-16"
    assert provenance["facade filing status"]["dataset_id"] == "xubg-57si"
    assert provenance["observation date"] == "2026-08-16"


def test_both_duration_metrics_are_present_with_definitions(client, tmp_path):
    timeline = dossier(client)["timeline"]
    assert timeline["elapsed_coverage_days"] == 3196
    assert timeline["age_since_first_permit_days"] == 3196
    defs = client.get("/api/summary").json()["duration_metric_definitions"]
    assert "elapsed_coverage_days" in defs and "age_since_first_permit_days" in defs


# --- uncertainty is conditioned on the site, not boilerplate ---


def test_uncertainty_always_states_it_is_not_a_determination(client):
    points = " ".join(dossier(client)["uncertainty"]).lower()
    assert "not a legal determination" in points
    assert "no image has been consulted" in points
    assert "no accuracy, precision or confidence" in points


def test_an_unmatched_facade_filing_adds_the_coverage_caveat(tmp_path, monkeypatch):
    from scaffold_audit import review_app

    monkeypatch.setattr(review_app, "RUN_DIR", build_run(tmp_path, fisp=False))
    review_app._load.cache_clear()
    points = " ".join(dossier(TestClient(review_app.app))["uncertainty"])
    assert "4,470 of 9,789" in points
    assert "not a clean bill of health" in points


def test_a_matched_facade_filing_does_not_add_it(client):
    """Negative case: the caveat must be conditioned, not always-on."""
    assert not any("4,470" in p for p in dossier(client)["uncertainty"])


def test_incomplete_records_add_the_gap_suppression_note(tmp_path, monkeypatch):
    from scaffold_audit import review_app

    monkeypatch.setattr(review_app, "RUN_DIR", build_run(tmp_path, unbounded=True))
    review_app._load.cache_clear()
    points = " ".join(dossier(TestClient(review_app.app))["uncertainty"])
    assert "artefact of the missing row" in points


def test_complete_records_do_not(client):
    assert not any("artefact" in p for p in dossier(client)["uncertainty"])


def test_a_future_dated_window_is_disclosed(tmp_path, monkeypatch):
    from scaffold_audit import review_app

    monkeypatch.setattr(review_app, "RUN_DIR", build_run(tmp_path, future=271))
    review_app._load.cache_clear()
    points = " ".join(dossier(TestClient(review_app.app))["uncertainty"])
    assert "271 days" in points
    assert "not yet elapsed" in points


def test_a_fully_elapsed_window_is_not_flagged(client):
    assert not any("not yet elapsed" in p for p in dossier(client)["uncertainty"])


def test_the_signed_off_assumption_is_surfaced_when_it_applies(tmp_path, monkeypatch):
    from scaffold_audit import review_app

    monkeypatch.setattr(review_app, "RUN_DIR", build_run(tmp_path, signed_off=True))
    review_app._load.cache_clear()
    points = " ".join(dossier(TestClient(review_app.app))["uncertainty"])
    assert "largest interpretive assumption" in points


def test_it_is_not_surfaced_when_it_does_not_apply(client):
    assert not any("interpretive assumption" in p for p in dossier(client)["uncertainty"])


# --- spend ---


def test_the_spend_ledger_is_served_to_the_ui(client):
    spend = client.get("/api/summary").json()["spend"]
    assert spend["caps_usd"]["per_run"] == 2.0
    assert spend["run_committed_usd"] == 0.64
    assert spend["rates_as_of"]


# --- reviews ---


def test_a_decision_is_appended(client, tmp_path):
    response = client.post(
        "/api/review",
        json={"site_id": "1000001:Sidewalk Shed", "decision": "confirmed", "notes": "x"},
    )
    assert response.json() == {"ok": True}
    written = (tmp_path / "runs" / "r1" / "reviews.jsonl").read_text().strip()
    assert json.loads(written)["decision"] == "confirmed"


def test_an_unknown_decision_is_refused(client):
    response = client.post(
        "/api/review", json={"site_id": "x", "decision": "guilty", "notes": ""}
    )
    assert response.status_code == 400


# --- language rules bind to the served HTML too ---


def test_the_served_page_uses_no_banned_language(client):
    html = client.get("/").text.lower()
    for word in ("illegal", "violation", "unpermitted", "offender"):  # spec-rule-text
        assert word not in html, f"SPEC.md section 5 forbids {word!r} in the UI"


def test_the_served_page_makes_no_accuracy_claim(client):
    html = client.get("/").text.lower()
    assert "confidence" not in html
    assert "% accurate" not in html
