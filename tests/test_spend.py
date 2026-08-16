from __future__ import annotations

import json

import pytest

from scaffold_audit.pricing import (
    BATCH_DISCOUNT,
    TIER_1_MODEL,
    TIER_2_MODEL,
    UnknownModelError,
    cost_usd,
    rate_for,
)
from scaffold_audit.spend import SpendLedger, SpendLimitExceeded


def ledger(tmp_path, run_usd=2.00, lifetime_usd=20.00, run_id="run-1") -> SpendLedger:
    return SpendLedger.create(
        run_id=run_id,
        run_dir=tmp_path / "runs" / run_id,
        cache_dir=tmp_path / "cache",
        max_run_usd=run_usd,
        max_lifetime_usd=lifetime_usd,
    )


# --- pricing ---


def test_cost_is_rate_times_tokens():
    # Haiku 4.5: $1.00 per Mtok in, $5.00 per Mtok out.
    assert cost_usd("claude-haiku-4-5", 1_000_000, 0) == pytest.approx(1.00)
    assert cost_usd("claude-haiku-4-5", 0, 1_000_000) == pytest.approx(5.00)


def test_batch_halves_the_cost():
    full = cost_usd(TIER_1_MODEL, 500_000, 1_000)
    assert cost_usd(TIER_1_MODEL, 500_000, 1_000, batch=True) == pytest.approx(
        full * BATCH_DISCOUNT
    )


def test_unpriced_model_raises_rather_than_guessing():
    with pytest.raises(UnknownModelError):
        rate_for("gemini-2.5-flash")
    with pytest.raises(UnknownModelError):
        cost_usd("some-future-model", 1000, 100)


def test_tier_models_are_priced():
    assert rate_for(TIER_1_MODEL).input_per_mtok > 0
    assert rate_for(TIER_2_MODEL).input_per_mtok > 0


# --- the abort path, at a deliberately low cap ---


def test_preflight_aborts_before_sending_when_over_run_cap(tmp_path):
    led = ledger(tmp_path, run_usd=0.01)
    with pytest.raises(SpendLimitExceeded) as exc:
        led.preflight(
            tier="tier1",
            model=TIER_1_MODEL,
            input_tokens=2_000,
            max_output_tokens=500,
            requests=964,
        )
    assert "per-run cap" in str(exc.value)
    assert "No request was sent" in str(exc.value)
    # Nothing was committed: the aborted tier must not appear in the ledger.
    assert led.run_committed_usd == 0.0
    assert led.entries == []


def test_preflight_aborts_on_lifetime_cap_even_when_run_cap_is_fine(tmp_path):
    led = ledger(tmp_path, run_usd=100.00, lifetime_usd=0.01)
    with pytest.raises(SpendLimitExceeded) as exc:
        led.preflight("tier1", TIER_1_MODEL, 2_000, 500, requests=964)
    assert "lifetime cap" in str(exc.value)


def test_lifetime_cap_counts_spend_from_previous_runs(tmp_path):
    first = ledger(tmp_path, run_usd=10.0, lifetime_usd=1.0, run_id="run-1")
    first.record_actual("tier1", TIER_1_MODEL, 1_000_000, 200_000, requests=1)
    assert first.run_actual_usd == pytest.approx(1.0)  # (1.00 + 1.00) * 0.5

    second = ledger(tmp_path, run_usd=10.0, lifetime_usd=1.0, run_id="run-2")
    assert second.lifetime_before_run_usd == pytest.approx(1.0)
    with pytest.raises(SpendLimitExceeded) as exc:
        second.preflight("tier1", TIER_1_MODEL, 10_000, 500, requests=10)
    assert "lifetime cap" in str(exc.value)


def test_preflight_within_cap_records_the_estimate(tmp_path):
    led = ledger(tmp_path, run_usd=2.00)
    estimate = led.preflight("tier1", TIER_1_MODEL, 2_000, 500, requests=100)
    assert estimate > 0
    assert led.run_committed_usd == pytest.approx(estimate)
    assert [e.kind for e in led.entries] == ["estimate"]


def test_estimate_stops_counting_once_actuals_land(tmp_path):
    led = ledger(tmp_path)
    led.preflight("tier1", TIER_1_MODEL, 2_000, 500, requests=100)
    committed_on_estimate = led.run_committed_usd
    led.record_actual("tier1", TIER_1_MODEL, 200_000, 5_000, requests=100)
    # The tier is settled, so it is charged once — at actuals, not estimate+actual.
    assert led.run_committed_usd == pytest.approx(led.run_actual_usd)
    assert led.run_committed_usd < committed_on_estimate


def test_outstanding_estimate_from_another_tier_still_counts(tmp_path):
    led = ledger(tmp_path)
    led.preflight("tier1", TIER_1_MODEL, 2_000, 500, requests=10)
    led.preflight("tier2", TIER_2_MODEL, 2_000, 500, requests=10)
    led.record_actual("tier1", TIER_1_MODEL, 20_000, 500, requests=10)
    tier2_estimate = next(e for e in led.entries if e.tier == "tier2" and e.kind == "estimate")
    assert led.run_estimated_usd == pytest.approx(tier2_estimate.usd)


def test_second_tier_is_blocked_when_first_tier_actuals_overran(tmp_path):
    led = ledger(tmp_path, run_usd=0.50)
    led.record_actual("tier1", TIER_2_MODEL, 1_000_000, 100_000, requests=1)
    assert led.run_actual_usd > 0.50
    with pytest.raises(SpendLimitExceeded) as exc:
        led.check_still_within_caps("tier2")
    assert "refusing to start" in str(exc.value)


def test_record_actual_never_raises_on_overrun(tmp_path):
    # The money is already spent; refusing to record only corrupts the ledger.
    led = ledger(tmp_path, run_usd=0.001)
    led.record_actual("tier1", TIER_1_MODEL, 1_000_000, 1_000_000, requests=1)
    assert led.run_actual_usd > led.max_run_usd


def test_exactly_at_the_cap_is_allowed(tmp_path):
    led = ledger(tmp_path, run_usd=0.50)
    # 1M input tokens on Haiku batched = $0.50 exactly.
    led.preflight("tier1", TIER_1_MODEL, 1_000_000, 0, requests=1)
    assert led.run_committed_usd == pytest.approx(0.50)


def test_one_cent_over_the_cap_aborts(tmp_path):
    led = ledger(tmp_path, run_usd=0.49)
    with pytest.raises(SpendLimitExceeded):
        led.preflight("tier1", TIER_1_MODEL, 1_000_000, 0, requests=1)


def test_unpriced_model_aborts_preflight_before_estimating(tmp_path):
    led = ledger(tmp_path)
    with pytest.raises(UnknownModelError):
        led.preflight("tier1", "gemini-2.5-flash", 1_000, 100, requests=1)
    assert led.entries == []


# --- trimming to fit ---


def test_affordable_requests_trims_to_the_tighter_cap(tmp_path):
    led = ledger(tmp_path, run_usd=0.50, lifetime_usd=20.0)
    # $0.05 per request batched: 1M input tokens on Haiku = $0.50 full, $0.25 batched.
    per_request_tokens = 100_000  # $0.05 batched
    assert led.affordable_requests(TIER_1_MODEL, per_request_tokens, 0) == 10


def test_affordable_requests_is_zero_when_exhausted(tmp_path):
    led = ledger(tmp_path, run_usd=0.50)
    led.record_actual("tier1", TIER_1_MODEL, 1_000_000, 0, requests=1)
    assert led.affordable_requests(TIER_1_MODEL, 100_000, 0) == 0


# --- persistence ---


def test_ledger_is_written_to_the_run_dir(tmp_path):
    led = ledger(tmp_path)
    led.preflight("tier1", TIER_1_MODEL, 1_000, 100, requests=5)
    payload = json.loads(led.run_ledger_path.read_text())
    assert payload["caps_usd"] == {"per_run": 2.00, "lifetime": 20.00}
    assert payload["rates_as_of"]
    assert len(payload["entries"]) == 1


def test_unreadable_lifetime_ledger_fails_closed(tmp_path):
    led = ledger(tmp_path)
    led.lifetime_ledger_path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(SpendLimitExceeded) as exc:
        SpendLedger.create("run-2", tmp_path / "runs" / "run-2", tmp_path / "cache")
    assert "unreadable" in str(exc.value)


def test_env_vars_configure_the_caps(tmp_path, monkeypatch):
    monkeypatch.setenv("MAX_SPEND_USD", "0.25")
    monkeypatch.setenv("MAX_LIFETIME_SPEND_USD", "3.50")
    led = SpendLedger.create("run-env", tmp_path / "runs" / "e", tmp_path / "cache")
    assert led.max_run_usd == 0.25
    assert led.max_lifetime_usd == 3.50


# --- one estimator, not two ---


def test_model_costs_derive_from_one_token_count_in_fixed_ratio():
    """Haiku 4.5 and Opus 5 are exactly 5x on both input and output, so any
    correctly-computed pair must sit at 5:1. A mismatch means the two figures
    came from different token assumptions — the same arithmetic the ledger's
    preflight uses, so the inconsistency would reach the spend guardrail."""
    from scaffold_audit.pricing import compare_models

    costs = compare_models(413, 300, requests=948, batch=True)
    assert costs[TIER_2_MODEL] / costs[TIER_1_MODEL] == pytest.approx(5.0)


def test_batch_discount_preserves_the_ratio():
    from scaffold_audit.pricing import compare_models

    batched = compare_models(413, 300, batch=True)
    full = compare_models(413, 300, batch=False)
    for model in batched:
        assert batched[model] == pytest.approx(full[model] * 0.5)


def test_image_token_estimate_matches_the_published_divisor():
    from scaffold_audit.pricing import image_tokens

    assert image_tokens(352, 240) == 113  # 84,480 / 750
