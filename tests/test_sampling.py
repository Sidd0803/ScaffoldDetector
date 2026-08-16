from __future__ import annotations

import json

import pytest

from scaffold_audit.sampling import (
    CENSUS_THRESHOLD,
    DEFAULT_SEED,
    SAMPLE_A,
    SAMPLE_B,
    SAMPLE_C,
    TARGET_A,
    TARGET_B,
    TARGET_C,
    TARGET_TOTAL,
    build_eval_sample,
    finite_population_factor,
    write_eval_sample,
)


def frames(prefix: str, count: int) -> list[str]:
    return [f"{prefix}{i:04d}" for i in range(count)]


def design(pos=200, neg=300, dis=40, unc=50, seed=DEFAULT_SEED):
    return build_eval_sample(
        frames("pos", pos), frames("neg", neg), frames("dis", dis), frames("unc", unc), seed=seed
    )


def stratum(d, name):
    return next(s for s in d["strata"] if s["name"] == name)


# --- sizes ---


def test_draws_the_target_total():
    d = design()
    assert d["drawn_total"] == TARGET_TOTAL == 55
    assert stratum(d, SAMPLE_A)["drawn"] == TARGET_A == 30
    assert stratum(d, SAMPLE_B)["drawn"] == TARGET_B == 15
    assert stratum(d, SAMPLE_C)["drawn"] == TARGET_C == 10


def test_a_small_positive_pool_becomes_a_census():
    """A census has zero sampling error and costs no more human time at these
    sizes than a sample of 30 does."""
    d = design(pos=CENSUS_THRESHOLD)
    a = stratum(d, SAMPLE_A)
    assert a["census"] is True
    assert a["drawn"] == CENSUS_THRESHOLD
    assert "no sampling error" in a["note"]


def test_a_pool_one_over_the_threshold_is_sampled():
    a = stratum(design(pos=CENSUS_THRESHOLD + 1), SAMPLE_A)
    assert a["census"] is False
    assert a["drawn"] == TARGET_A


def test_a_pool_smaller_than_the_target_is_taken_whole():
    a = stratum(design(pos=7), SAMPLE_A)
    assert a["drawn"] == 7
    assert a["census"] is True


# --- determinism and ordering ---


def test_the_same_seed_reproduces_the_same_sample():
    assert design(seed=42)["frames"] == design(seed=42)["frames"]


def test_a_different_seed_draws_differently():
    assert design(seed=1)["frames"] != design(seed=2)["frames"]


def test_the_order_interleaves_all_three_strata():
    """One pre-shuffled order is what makes early stopping safe — a prefix of a
    randomly ordered sample is still a random sample."""
    order = [row["stratum"] for row in design()["frames"]]
    assert set(order) == {SAMPLE_A, SAMPLE_B, SAMPLE_C}
    # The first 15 should not be one solid block of a single stratum.
    assert len(set(order[:15])) > 1


def test_order_indices_are_contiguous():
    orders = [row["order"] for row in design()["frames"]]
    assert orders == list(range(len(orders)))


def test_no_frame_appears_twice():
    ids = [row["frame_id"] for row in design()["frames"]]
    assert len(ids) == len(set(ids))


# --- the design's own guarantees ---


def test_no_reweighting_step_exists():
    """Strata are defined by the model's own output, so pool sizes are exact
    and the naive proportion is valid. A reweighting step at n=55 with
    ambiguous labels would be a footgun."""
    d = design()
    assert "None, by design" in d["reweighting"]
    # No stratum carries a weight to apply — the explanatory key is the only
    # place the word appears, and it says there is no step.
    assert not any("weight" in s for stratum_dict in d["strata"] for s in stratum_dict)
    assert "sampling_weights" not in d
    assert "weights" not in d


def test_pool_sizes_are_recorded_exactly():
    d = design(pos=200, neg=300, dis=40)
    assert stratum(d, SAMPLE_A)["pool_size"] == 200
    assert stratum(d, SAMPLE_B)["pool_size"] == 300
    assert stratum(d, SAMPLE_C)["pool_size"] == 40


def test_sample_b_states_it_is_not_corpus_recall():
    note = stratum(design(), SAMPLE_B)["note"]
    assert "NEVER report as corpus recall" in note
    assert "conditioned on the hardest negatives" in note


def test_sample_b_states_records_are_the_sampling_frame_not_ground_truth():
    """Pre-empts the circularity objection: no permit ever becomes a label."""
    note = stratum(design(), SAMPLE_B)["note"]
    assert "SAMPLING FRAME" in note
    assert "not ground truth" in note
    assert "human supplies every label" in note


def test_sample_c_is_excluded_from_published_numbers():
    note = stratum(design(), SAMPLE_C)["note"]
    assert "EXCLUDED FROM EVERY PUBLISHED NUMBER" in note
    assert "bias both pessimistically" in note


def test_sample_c_records_the_positives_only_limitation():
    """The direct consequence of the cheaper second-model path: the pool cannot
    contain weaker-model false negatives."""
    note = stratum(design(), SAMPLE_C)["note"]
    assert "POSITIVES ONLY" in note
    assert "cannot contain weaker-model false" in note


def test_sample_c_tops_up_from_uncertain_when_disagreements_are_few():
    d = design(dis=3, unc=40)
    c = stratum(d, SAMPLE_C)
    assert c["drawn"] == TARGET_C
    assert c["pool_size"] == 3  # pool_size reports real disagreements only
    assert "Topped up with" in c["note"]


def test_rejected_strata_are_recorded_with_reasons():
    rejected = design()["rejected_strata"]
    assert "self-weighting" in rejected["resolution"]
    assert "daylight frames" in rejected["daylight"]


# --- finite population correction ---


def test_finite_population_factor_narrows_the_interval():
    factor = finite_population_factor(100, 30)
    assert 0.8 < factor < 0.85  # ~3pt narrower at N=100, n=30


def test_factor_is_zero_for_a_census():
    assert finite_population_factor(30, 30) == 0.0


# --- labeller handoff ---


def test_written_sample_is_readable_by_the_labeller(tmp_path):
    from scaffold_audit.labeller import load_sample

    path = write_eval_sample(design(), tmp_path / "eval_sample.json", tmp_path / "frames")
    loaded = load_sample(path)
    assert len(loaded) == TARGET_TOTAL
    assert {f.stratum for f in loaded} == {SAMPLE_A, SAMPLE_B, SAMPLE_C}
    assert all(f.image_path.endswith(".jpg") for f in loaded)
    assert [f.order for f in loaded] == list(range(TARGET_TOTAL))


def test_written_sample_keeps_the_design_metadata(tmp_path):
    path = write_eval_sample(design(), tmp_path / "s.json", tmp_path / "frames")
    payload = json.loads(path.read_text())
    assert payload["design"] == "eval-55-ABC"
    assert payload["seed"] == DEFAULT_SEED
    assert payload["reweighting"]
