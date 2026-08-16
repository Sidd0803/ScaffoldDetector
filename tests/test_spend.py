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


def test_preflight_within_cap_reserves_the_budget(tmp_path):
    led = ledger(tmp_path, run_usd=2.00)
    commitment = led.preflight("tier1", TIER_1_MODEL, 2_000, 500, requests=100)
    assert commitment.outstanding_usd > 0
    assert led.run_committed_usd == pytest.approx(commitment.outstanding_usd)
    assert [e.kind for e in led.entries] == ["estimate"]


def test_estimate_retires_in_proportion_to_results_settled(tmp_path):
    """G1 regression. One settled response used to retire the whole tier's
    estimate, so response 1 of 948 released the other 947 and a following tier
    was admitted against budget that was already promised."""
    led = ledger(tmp_path)
    commitment = led.preflight("tier1", TIER_1_MODEL, 2_000, 500, requests=100)
    reserved = led.run_committed_usd
    per_request = commitment.estimate_per_request_usd

    led.settle(commitment, input_tokens=2_000, output_tokens=50, requests=1)
    # Exactly one request's worth of the reservation is released, not all of it.
    assert commitment.outstanding_requests == 99
    assert led.run_committed_usd == pytest.approx(
        reserved - per_request + commitment.settled_usd
    )
    assert led.run_committed_usd > reserved * 0.9

    for _ in range(99):
        led.settle(commitment, input_tokens=2_000, output_tokens=50, requests=1)
    assert commitment.outstanding_requests == 0
    assert led.run_committed_usd == pytest.approx(led.run_actual_usd)


def test_one_settled_response_does_not_admit_an_oversized_next_tier(tmp_path):
    """The measured consequence of G1: a $2.00 cap admitting $2.71 of work."""
    led = ledger(tmp_path, run_usd=2.00)
    commitment = led.preflight("tier1", TIER_1_MODEL, 2_000, 300, requests=948)
    led.settle(commitment, input_tokens=2_000, output_tokens=60, requests=1)
    with pytest.raises(SpendLimitExceeded):
        led.preflight("tier2", TIER_1_MODEL, 2_000, 300, requests=1_900)


def test_outstanding_reservation_from_another_tier_still_counts(tmp_path):
    led = ledger(tmp_path)
    first = led.preflight("tier1", TIER_1_MODEL, 2_000, 500, requests=10)
    second = led.preflight("tier2", TIER_2_MODEL, 2_000, 500, requests=10)
    for _ in range(10):
        led.settle(first, input_tokens=2_000, output_tokens=50, requests=1)
    led.close_commitment(first)
    assert led.run_estimated_usd == pytest.approx(second.outstanding_usd)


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


def test_cancelling_a_reservation_releases_it(tmp_path):
    led = ledger(tmp_path)
    commitment = led.preflight("tier1", TIER_1_MODEL, 2_000, 300, requests=100)
    assert led.run_committed_usd > 0
    led.cancel_commitment(commitment)
    assert led.run_committed_usd == 0.0


def test_a_settled_commitment_cannot_be_cancelled(tmp_path):
    led = ledger(tmp_path)
    commitment = led.preflight("tier1", TIER_1_MODEL, 2_000, 300, requests=10)
    led.settle(commitment, input_tokens=2_000, output_tokens=50, requests=1)
    with pytest.raises(ValueError, match="has settled"):
        led.cancel_commitment(commitment)


def test_closing_releases_only_the_unsettled_remainder(tmp_path):
    led = ledger(tmp_path)
    commitment = led.preflight("tier1", TIER_1_MODEL, 2_000, 300, requests=10)
    for _ in range(4):
        led.settle(commitment, input_tokens=2_000, output_tokens=50, requests=1)
    led.close_commitment(commitment)
    assert commitment.requests_unsettled_at_close == 6
    assert led.run_committed_usd == pytest.approx(led.run_actual_usd)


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


def test_token_count_is_per_model_tier_not_shared():
    """Replaces an earlier test that asserted a fixed 5:1 Haiku:Opus ratio.
    That invariant was invalid and enforced a bug: models differ by image
    resolution TIER as well as rate, so two correctly-computed figures should
    NOT sit at the rate-card ratio."""
    from scaffold_audit.pricing import image_tier_for, image_tokens

    assert image_tier_for(TIER_1_MODEL).name == "standard"
    assert image_tier_for(TIER_2_MODEL).name == "high_res"
    # A frame above the standard tier's max edge tokenises differently.
    assert image_tokens(1920, 1080, TIER_1_MODEL) != image_tokens(1920, 1080, TIER_2_MODEL)
    # Below both tiers' max edge, the count is identical — which is why 97.5%
    # of this corpus is unaffected by the distinction.
    assert image_tokens(352, 240, TIER_1_MODEL) == image_tokens(352, 240, TIER_2_MODEL)


def test_patch_formula_matches_documented_maximum():
    from scaffold_audit.pricing import image_tokens

    # 28x28 patches: ceil(352/28) * ceil(240/28) = 13 * 9 = 117.
    assert image_tokens(352, 240, TIER_1_MODEL) == 117
    # A 4K frame lands exactly on the documented high-res per-image maximum.
    assert image_tokens(3840, 2160, TIER_2_MODEL) == 4784


def test_batch_discount_preserves_the_ratio():
    """Still valid after the tier correction: the batch discount is a flat 0.5
    on both input and output for every model, regardless of image tier."""
    from scaffold_audit.pricing import compare_models

    batched = compare_models(352, 240, 150, 150, batch=True)
    full = compare_models(352, 240, 150, 150, batch=False)
    for model in batched:
        assert batched[model]["usd"] == pytest.approx(full[model]["usd"] * 0.5)


def test_sonnet_is_pinned_at_the_permanent_rate_with_no_expiry():
    from scaffold_audit.pricing import PROMOTIONAL_RATES, rate_for

    rate = rate_for("claude-sonnet-5")
    assert (rate.input_per_mtok, rate.output_per_mtok) == (2.00, 10.00)
    # A date-conditional branch would have started over-estimating by 50% on
    # 2026-09-01 and aborting jobs early against the cap.
    assert PROMOTIONAL_RATES == {}


# --- G2: a submitted batch that never settles must survive the process ---


def test_unsettled_commitment_persists_to_the_lifetime_ledger(tmp_path):
    """G2 regression. The Batches API commits money at create and settles up to
    24h later. Writing only settled spend meant a crash between submit and
    results left a real charge with no trace, and the next run believed the
    budget was untouched — the ordinary failure mode for an async batch job."""
    first = ledger(tmp_path, run_usd=2.00, lifetime_usd=20.00, run_id="run-1")
    commitment = first.preflight("tier1", TIER_1_MODEL, 2_000, 300, requests=948)
    assert commitment.outstanding_usd > 0
    # Process dies here: batch submitted, no results read, no settle() called.

    payload = json.loads(first.lifetime_ledger_path.read_text())
    assert payload["total_committed_usd"] == pytest.approx(first.run_committed_usd)
    assert payload["total_committed_usd"] > 0

    # A fresh ledger must see the unsettled commitment as spent budget.
    second = ledger(tmp_path, run_usd=2.00, lifetime_usd=20.00, run_id="run-2")
    assert second.lifetime_before_run_usd == pytest.approx(first.run_committed_usd)


def test_unsettled_commitment_detail_is_recoverable_after_a_crash(tmp_path):
    led = ledger(tmp_path)
    commitment = led.preflight("tier1", TIER_1_MODEL, 2_000, 300, requests=100)
    led.attach_provider_ref(commitment, "msgbatch_abc123")
    entry = json.loads(led.lifetime_ledger_path.read_text())["runs"]
    unsettled = next(iter(entry.values()))["unsettled_commitments"]
    assert len(unsettled) == 1
    assert unsettled[0]["provider_ref"] == "msgbatch_abc123"
    assert unsettled[0]["outstanding_requests"] == 100


def test_rerunning_the_same_run_id_does_not_overwrite_lifetime_spend(tmp_path):
    """G3 regression. Keyed by run_id, two $1.00 runs left $1.00 on disk. In-run
    enforcement was safe because it over-counted, but the persisted total is
    what the NEXT run reads, so the error compounded across runs."""
    first = ledger(tmp_path, run_usd=10.0, lifetime_usd=20.0, run_id="same-id")
    first.record_actual("tier1", TIER_1_MODEL, 1_000_000, 0, requests=1)
    second = ledger(tmp_path, run_usd=10.0, lifetime_usd=20.0, run_id="same-id")
    second.record_actual("tier1", TIER_1_MODEL, 1_000_000, 0, requests=1)
    third = ledger(tmp_path, run_usd=10.0, lifetime_usd=20.0, run_id="same-id")
    assert third.lifetime_before_run_usd == pytest.approx(1.00)


def test_lifetime_ledger_is_written_atomically(tmp_path):
    """G4. A torn write leaves invalid JSON, and the ledger fails closed on
    unreadable input — so it would brick every future run."""
    led = ledger(tmp_path)
    led.preflight("tier1", TIER_1_MODEL, 1_000, 100, requests=5)
    leftovers = list(led.lifetime_ledger_path.parent.glob("*.tmp*"))
    assert leftovers == []
    json.loads(led.lifetime_ledger_path.read_text())  # parses


def test_no_path_leaks_a_reservation_permanently(tmp_path):
    """A leaked reservation would slowly starve the budget with phantom spend
    and present as the cap malfunctioning. Every terminal path — settle+close,
    cancel, and close-with-unsettled — must return committed spend to settled."""
    led = ledger(tmp_path, run_usd=10.0, lifetime_usd=100.0)

    settled = led.preflight("t1", TIER_1_MODEL, 1_000, 100, requests=5)
    for _ in range(5):
        led.settle(settled, input_tokens=1_000, output_tokens=20, requests=1)
    led.close_commitment(settled)

    cancelled = led.preflight("t2", TIER_1_MODEL, 1_000, 100, requests=5)
    led.cancel_commitment(cancelled)

    partial = led.preflight("t3", TIER_1_MODEL, 1_000, 100, requests=5)
    led.settle(partial, input_tokens=1_000, output_tokens=20, requests=1)
    led.close_commitment(partial)

    assert led.run_estimated_usd == 0.0
    assert led.run_committed_usd == pytest.approx(led.run_actual_usd)
    assert all(c.closed_at is not None for c in led.commitments)


def test_a_zero_usage_settlement_still_blocks_cancellation(tmp_path):
    """A result reporting zero usage settles a request but leaves settled_usd
    at 0.0, which is falsy — a dollars-only guard accepted the cancellation and
    removed the whole commitment. The reservation-leak class from the other
    direction."""
    led = ledger(tmp_path)
    commitment = led.preflight("tier1", TIER_1_MODEL, 1_000, 100, requests=10)
    led.settle(commitment, input_tokens=0, output_tokens=0, requests=1)
    assert commitment.settled_usd == 0.0
    assert commitment.requests_settled == 1
    with pytest.raises(ValueError, match="settled"):
        led.cancel_commitment(commitment)
    assert led.run_committed_usd > 0


def test_every_rate_carries_its_own_provenance():
    """A single file-level date proved only that the rates matched one
    snapshot. When that snapshot went stale on Sonnet, the two entries the cap
    enforces against had never been checked."""
    from scaffold_audit.pricing import RATES, RATES_AS_OF

    for model_id, rate in RATES.items():
        assert rate.verified_on, f"{model_id} has no verification date"
        assert rate.source.startswith("https://"), f"{model_id} has no source URL"
    assert RATES_AS_OF == min(r.verified_on for r in RATES.values())


def test_a_legacy_lifetime_ledger_is_read_not_reset(tmp_path):
    """The file predates commitments, when a run's entry was a bare float.
    Failing to read it would hand the next run budget that was already spent —
    the lifetime file exists precisely to survive this."""
    cache = tmp_path / "cache"
    cache.mkdir(parents=True)
    (cache / "spend_ledger_lifetime.json").write_text(
        json.dumps({"runs": {"old-run": 3.25}, "total_usd": 3.25})
    )
    led = SpendLedger.create("new-run", tmp_path / "run", cache)
    assert led.lifetime_before_run_usd == pytest.approx(3.25)


# --- lifetime ledger format handling ---


def write_lifetime(tmp_path, payload) -> None:
    cache = tmp_path / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "spend_ledger_lifetime.json").write_text(json.dumps(payload))


def make(tmp_path):
    return SpendLedger.create("r", tmp_path / "run", tmp_path / "cache")


def test_a_newer_format_is_refused_not_guessed_at(tmp_path):
    """The worst failure this file has. A newer writer may store committed
    spend under a key this reader does not know, which reads as $0.00 and lets
    a run spend against a budget already gone. Nothing detects that — it is not
    a corrupt file, it is a confidently misread one."""
    write_lifetime(tmp_path, {"format_version": 3, "runs": {"a": {"committed_usd": 5.0}}})
    with pytest.raises(SpendLimitExceeded) as exc:
        make(tmp_path)
    assert "newer than this build understands" in str(exc.value)


def test_the_current_format_is_accepted(tmp_path):
    write_lifetime(tmp_path, {"format_version": 2, "runs": {"a": {"committed_usd": 5.0}}})
    assert make(tmp_path).lifetime_before_run_usd == pytest.approx(5.0)


def test_a_versionless_file_takes_the_legacy_path(tmp_path):
    write_lifetime(tmp_path, {"runs": {"a": 3.25}})
    assert make(tmp_path).lifetime_before_run_usd == pytest.approx(3.25)


@pytest.mark.parametrize(
    "payload",
    [
        {"runs": []},                       # runs is a list
        {"runs": {"a": None}},              # null entry
        {"runs": {"a": [1, 2]}},            # list entry
        {"runs": {"a": "1.50"}},            # string entry — must NOT read as $1.50
        {"runs": {"a": {"committed_usd": "1.50"}}},
    ],
)
def test_an_unrecognised_shape_refuses_instead_of_crashing_or_guessing(tmp_path, payload):
    """A string reading as $1.50, or a null becoming a TypeError, are the same
    class of bug: a plausible figure or a bare stack trace where there should
    have been a refusal naming the problem."""
    write_lifetime(tmp_path, payload)
    with pytest.raises(SpendLimitExceeded) as exc:
        make(tmp_path)
    assert "refusing to spend" in str(exc.value)


def test_a_non_object_ledger_is_refused(tmp_path):
    write_lifetime(tmp_path, [1, 2, 3])
    with pytest.raises(SpendLimitExceeded, match="not an object"):
        make(tmp_path)


def test_the_stale_legacy_total_is_dropped_on_write(tmp_path):
    """Two totals in one file, where one is a lie a reader would reasonably
    trust."""
    write_lifetime(tmp_path, {"runs": {"old": 2.0}, "total_usd": 2.0})
    led = make(tmp_path)
    led.record_actual("t", TIER_1_MODEL, 1_000_000, 0, requests=1)
    payload = json.loads(led.lifetime_ledger_path.read_text())
    assert "total_usd" not in payload
    assert payload["format_version"] == 2
    assert payload["total_committed_usd"] == pytest.approx(2.5)
