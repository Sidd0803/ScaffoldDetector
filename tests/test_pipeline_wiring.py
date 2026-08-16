"""Integration tests: the pipeline must actually CALL the tier-0 rules.

Rules that are correct but unwired are the same failure class as a join that
matches 12 of 964 — correct-looking code producing a plausible result. Tier 0
had final rules and nothing invoked them, and every unit test passed, because
the units worked in isolation. These assert the wiring itself.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from random import Random

import pytest
from PIL import Image

from scaffold_audit.frames import MANIFEST_NAME, MAX_LONG_EDGE_PX
from scaffold_audit.pipeline import run_screening


def write_jpeg(path: Path, size: tuple[int, int], seed: int = 0) -> Path:
    """A noisy frame, so it compresses past the 8KB floor.

    A flat colour compresses to a couple of hundred bytes and would be dropped
    as undersized — which is correct behaviour, and not what these tests are
    exercising.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = Random(seed)
    width, height = size
    # Mid-grey noise: bright enough to clear the luminance floor comfortably.
    noise = bytes(rng.randint(90, 190) for _ in range(width * height * 3))
    Image.frombytes("RGB", size, noise).save(path, format="JPEG", quality=92)
    return path


@pytest.fixture
def corpus(tmp_path, monkeypatch) -> Path:
    """A miniature corpus with one of every tier-0 condition."""
    frames = tmp_path / "frames"
    # Normal frames, distinct colours so they do not deduplicate.
    for index in range(4):
        write_jpeg(frames / f"normal{index}.jpg", (352, 240), seed=index)
    # Oversized: must be downscaled, not dropped.
    # Comfortably over MAX_LONG_EDGE_PX without paying 4K noise generation.
    write_jpeg(frames / "huge.jpg", (2000, 1200), seed=99)
    # Undersized: dropped by the byte floor.
    (frames / "tiny.jpg").write_bytes(b"\xff\xd8\xff" + b"\x00" * 100)
    # Undecodable: dropped rather than submitted.
    (frames / "corrupt.jpg").write_bytes(b"\xff\xd8\xff" + b"\x11" * 20000)

    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("DATA_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DETECTOR_MODE", "mock")
    return frames


def run(corpus: Path, run_id: str = "wiring") -> Path:
    return run_screening(
        argparse.Namespace(
            run_id=run_id, as_of="2026-08-16", limit=0, frame_dir=str(corpus)
        )
    )


def meta(run_dir: Path) -> dict:
    return json.loads((run_dir / "run_meta.json").read_text())


def test_pipeline_drops_undersized_and_undecodable_frames(corpus):
    reasons = meta(run(corpus))["tier0"]["dropped_by_reason"]
    assert reasons.get("undersized_frame") == 1
    assert reasons.get("undecodable_image") == 1


def test_pipeline_downscales_the_oversized_frame_rather_than_dropping_it(corpus):
    run_dir = run(corpus)
    tier0 = meta(run_dir)["tier0"]
    assert tier0["frames_oversized_qualifying"] == 1
    assert tier0["frames_downscaled_for_submission"] == 1
    # It survived into the kept set...
    assert "huge.jpg" not in [
        name for names in tier0["dropped_frames"].values() for name in names
    ]
    # ...and a downscaled copy was actually written for submission.
    prepared = run_dir / "prepared_frames" / "huge.jpg"
    assert prepared.is_file()
    with Image.open(prepared) as image:
        assert max(image.size) <= MAX_LONG_EDGE_PX


def test_pipeline_freezes_the_manifest(corpus):
    run_dir = run(corpus)
    manifest = json.loads((run_dir / MANIFEST_NAME).read_text())
    assert manifest["run_id"] == "wiring"
    assert manifest["frame_count"] == meta(run_dir)["tier0"]["frames_kept"]
    assert all(entry["sha256"] for entry in manifest["frames"])


def test_pipeline_writes_a_spend_ledger_even_with_the_mock_detector(corpus):
    run_dir = run(corpus)
    ledger = json.loads((run_dir / "spend_ledger.json").read_text())
    assert ledger["caps_usd"]["per_run"] > 0
    assert ledger["run_actual_usd"] == 0.0  # mock spends nothing
    assert meta(run_dir)["spend"]["rates_as_of"]


def test_pipeline_screens_the_downscaled_path_not_the_original(corpus, monkeypatch):
    """The whole point of the downscale is that the SUBMITTED bytes are the
    smaller ones. Screening the original would leave the cost unchanged.

    This spies on the detector, because that is the only place the property is
    observable. An earlier version of this test asserted that the prepared file
    existed and that frame ids were strings — neither of which observes what
    the detector received, so it would have passed green with submit_paths
    built from the originals. That is precisely the failure class this file's
    docstring warns about.
    """
    from scaffold_audit.detector import MockDetector

    submitted: list[Path] = []
    original = MockDetector.detect_batch

    def spy(self, requests):
        submitted.extend(r.image_path for r in requests)
        return original(self, requests)

    monkeypatch.setattr(MockDetector, "detect_batch", spy)
    run_dir = run(corpus)

    assert submitted, "the detector was never called"
    by_name = {p.name: p for p in submitted}
    assert "huge.jpg" in by_name, "the oversized frame was not submitted at all"

    # The oversized frame must arrive from prepared_frames, not the corpus.
    huge = by_name["huge.jpg"]
    assert huge.parent.name == "prepared_frames", f"submitted the original: {huge}"
    assert huge.parent.parent == run_dir
    with Image.open(huge) as image:
        assert max(image.size) <= MAX_LONG_EDGE_PX

    # ...and a normal frame must NOT be copied — only oversized ones are.
    normal = by_name["normal0.jpg"]
    assert normal.parent == corpus, f"a normal frame was needlessly rewritten: {normal}"


def test_run_meta_records_the_tier_distinction_is_moot_after_downscaling(corpus):
    limitations = " ".join(meta(run(corpus))["limitations"]).lower()
    assert "downscaled" in limitations
    assert "tier" in limitations


def test_the_spy_test_would_fail_if_originals_were_submitted(corpus, monkeypatch):
    """Guards the guard. The test above is only worth having if it goes red
    when submit_paths is built from the originals."""
    from scaffold_audit import pipeline
    from scaffold_audit.detector import MockDetector

    submitted: list[Path] = []
    original = MockDetector.detect_batch

    def spy(self, requests):
        submitted.extend(r.image_path for r in requests)
        return original(self, requests)

    # Neuter the downscale so the pipeline submits the originals.
    monkeypatch.setattr(pipeline, "downscale_frame", lambda path, destination: path)
    monkeypatch.setattr(MockDetector, "detect_batch", spy)
    run(corpus, run_id="regression")

    huge = next(p for p in submitted if p.name == "huge.jpg")
    assert huge.parent.name != "prepared_frames"  # i.e. the real assertion would fail
