from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scaffold_audit.detector import (
    LABELS,
    MAX_OUTPUT_TOKENS,
    PROMPT,
    ClaudeDetector,
    DetectionRequest,
    MockDetector,
    build_detector,
    frames_to_requests,
    parse_detections,
)
from scaffold_audit.frames import (
    DROP_DUPLICATE,
    DROP_NO_CANDIDATE_BUILDING,
    DROP_UNDERSIZED,
    MIN_FRAME_BYTES,
    collect_frames,
    triage_frames,
)
from scaffold_audit.models import Detection
from scaffold_audit.pricing import TIER_1_MODEL
from scaffold_audit.spend import SpendLedger, SpendLimitExceeded


# --- Tier 0 hygiene ---


def write_frame(directory: Path, name: str, size: int, fill: bytes = b"x") -> Path:
    path = directory / name
    path.write_bytes(fill * size)
    return path


def test_undersized_frames_are_dropped(tmp_path):
    write_frame(tmp_path, "live.jpg", MIN_FRAME_BYTES + 1)
    write_frame(tmp_path, "offline.jpg", 4173, fill=b"y")
    triage = triage_frames(collect_frames(tmp_path), check_pixels=False)
    assert [p.name for p in triage.kept] == ["live.jpg"]
    assert triage.dropped[DROP_UNDERSIZED] == ["offline.jpg"]


def test_frame_exactly_at_the_threshold_is_kept(tmp_path):
    write_frame(tmp_path, "edge.jpg", MIN_FRAME_BYTES)
    assert len(triage_frames(collect_frames(tmp_path), check_pixels=False).kept) == 1


def test_byte_identical_frames_are_deduplicated(tmp_path):
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        write_frame(tmp_path, name, MIN_FRAME_BYTES + 10, fill=b"z")
    write_frame(tmp_path, "different.jpg", MIN_FRAME_BYTES + 10, fill=b"q")
    triage = triage_frames(collect_frames(tmp_path), check_pixels=False)
    assert len(triage.kept) == 2
    assert sorted(triage.dropped[DROP_DUPLICATE]) == ["b.jpg", "c.jpg"]


def test_frames_without_a_candidate_building_are_dropped(tmp_path):
    write_frame(tmp_path, "has_building.jpg", MIN_FRAME_BYTES + 1, fill=b"a")
    write_frame(tmp_path, "midtown_tunnel.jpg", MIN_FRAME_BYTES + 1, fill=b"b")
    triage = triage_frames(
        collect_frames(tmp_path), cameras_with_candidates={"has_building"}, check_pixels=False
    )
    assert [p.name for p in triage.kept] == ["has_building.jpg"]
    assert triage.dropped[DROP_NO_CANDIDATE_BUILDING] == ["midtown_tunnel.jpg"]


def test_candidate_filter_is_skipped_when_not_supplied(tmp_path):
    write_frame(tmp_path, "anything.jpg", MIN_FRAME_BYTES + 1)
    assert len(triage_frames(collect_frames(tmp_path), cameras_with_candidates=None, check_pixels=False).kept) == 1


def test_triage_reports_every_dropped_frame_by_name(tmp_path):
    write_frame(tmp_path, "dead.jpg", 100)
    write_frame(tmp_path, "live.jpg", MIN_FRAME_BYTES + 1)
    payload = triage_frames(collect_frames(tmp_path), check_pixels=False).to_dict()
    assert payload["frames_kept"] == 1
    assert payload["frames_dropped"] == 1
    assert payload["dropped_frames"][DROP_UNDERSIZED] == ["dead.jpg"]


def test_collect_frames_ignores_non_images(tmp_path):
    write_frame(tmp_path, "frame.jpg", MIN_FRAME_BYTES + 1)
    (tmp_path / "notes.txt").write_text("not a frame")
    assert [p.name for p in collect_frames(tmp_path)] == ["frame.jpg"]


def test_collect_frames_on_a_missing_directory_is_empty(tmp_path):
    assert collect_frames(tmp_path / "nope") == []


# --- prompt and parsing ---


def test_prompt_does_not_ask_for_a_confidence_value():
    # The only mention of confidence in the prompt is the instruction not to
    # report one; the schema it asks for has no such field.
    before_prohibition = PROMPT.split("Do not report")[0]
    assert "confidence" not in before_prohibition.lower()
    assert "Do not report a confidence, probability, or score." in PROMPT


def test_detection_has_no_confidence_field():
    assert "confidence" not in Detection.__dataclass_fields__


def test_parse_ignores_a_volunteered_confidence(tmp_path):
    text = json.dumps(
        {
            "detections": [
                {
                    "label": "sidewalk_shed",
                    "box_2d": [10, 20, 30, 40],
                    "confidence": 0.97,
                    "evidence": "plywood canopy",
                }
            ]
        }
    )
    detections = parse_detections(text)
    assert len(detections) == 1
    assert not hasattr(detections[0], "confidence")
    assert detections[0].label == "sidewalk_shed"


def test_parse_handles_fenced_json():
    text = '```json\n{"detections":[{"label":"uncertain","box_2d":[1,2,3,4],"evidence":"x"}]}\n```'
    assert len(parse_detections(text)) == 1


def test_parse_empty_detections():
    assert parse_detections('{"detections":[]}') == []


def test_parse_drops_malformed_boxes():
    text = json.dumps(
        {
            "detections": [
                {"label": "sidewalk_shed", "box_2d": [1, 2], "evidence": "too short"},
                {"label": "sidewalk_shed", "box_2d": "nonsense", "evidence": "wrong type"},
                {"label": "sidewalk_shed", "box_2d": [1, 2, 3, 4], "evidence": "good"},
            ]
        }
    )
    detections = parse_detections(text)
    assert len(detections) == 1
    assert detections[0].evidence == "good"


def test_unknown_label_falls_back_to_uncertain():
    text = '{"detections":[{"label":"skyscraper","box_2d":[1,2,3,4],"evidence":"x"}]}'
    assert parse_detections(text)[0].label == "uncertain"
    assert "uncertain" in LABELS


# --- mock detector ---


def test_mock_detector_returns_a_result_for_every_request(tmp_path):
    write_frame(tmp_path, "a.jpg", MIN_FRAME_BYTES + 1, fill=b"a")
    write_frame(tmp_path, "b.jpg", MIN_FRAME_BYTES + 1, fill=b"b")
    requests = frames_to_requests(collect_frames(tmp_path))
    results = MockDetector().detect_batch(requests)
    assert set(results) == {r.frame_id for r in requests}


def test_mock_detector_is_deterministic(tmp_path):
    write_frame(tmp_path, "a.jpg", MIN_FRAME_BYTES + 1)
    requests = frames_to_requests(collect_frames(tmp_path))
    first = MockDetector().detect_batch(requests)
    second = MockDetector().detect_batch(requests)
    assert first["a"].detections == second["a"].detections


def test_mock_detector_makes_no_visual_claim(tmp_path):
    detector = MockDetector(hit_rate=1.0)
    write_frame(tmp_path, "a.jpg", MIN_FRAME_BYTES + 1)
    result = detector.detect_batch(frames_to_requests(collect_frames(tmp_path)))["a"]
    assert "Not a visual claim" in result.detections[0].evidence


def test_empty_batch_is_a_no_op():
    assert MockDetector().detect_batch([]) == {}


# --- the Claude detector, against a fake client ---


class FakeBatches:
    def __init__(self, client):
        self.client = client

    def create(self, requests):
        self.client.created_requests = requests
        return SimpleNamespace(id="batch_1")

    def retrieve(self, batch_id):
        return SimpleNamespace(id=batch_id, processing_status="ended")

    def results(self, batch_id):
        for request in self.client.created_requests:
            yield SimpleNamespace(
                custom_id=request["custom_id"],
                result=SimpleNamespace(
                    type=self.client.result_type,
                    message=SimpleNamespace(
                        content=[SimpleNamespace(type="text", text=self.client.response_text)],
                        usage=SimpleNamespace(input_tokens=1_500, output_tokens=60),
                    ),
                ),
            )


class FakeMessages:
    def __init__(self, client):
        self.client = client
        self.batches = FakeBatches(client)

    def count_tokens(self, model, messages):
        self.client.count_tokens_calls += 1
        return SimpleNamespace(input_tokens=self.client.counted_input_tokens)


class FakeAnthropic:
    """Stands in for the SDK so the ledger and batch paths run without spending."""

    def __init__(self, counted_input_tokens=1_500, response_text=None, result_type="succeeded"):
        self.counted_input_tokens = counted_input_tokens
        self.response_text = response_text or json.dumps(
            {"detections": [{"label": "sidewalk_shed", "box_2d": [1, 2, 3, 4], "evidence": "shed"}]}
        )
        self.result_type = result_type
        self.created_requests: list = []
        self.count_tokens_calls = 0
        self.messages = FakeMessages(self)


def requests_for(tmp_path, count=3):
    for index in range(count):
        # Distinct content per frame so dedupe does not collapse them; the byte
        # value wraps because a large count would otherwise overflow bytes().
        write_frame(tmp_path, f"cam{index:04d}.jpg", MIN_FRAME_BYTES + 1 + index, fill=bytes([65 + index % 26]))
    return frames_to_requests(collect_frames(tmp_path))


def make_ledger(tmp_path, run_usd=2.00) -> SpendLedger:
    return SpendLedger.create(
        "run-1", tmp_path / "run", tmp_path / "cache", max_run_usd=run_usd, max_lifetime_usd=20.0
    )


def test_preflight_uses_count_tokens_and_reserves_the_budget(tmp_path):
    ledger = make_ledger(tmp_path)
    client = FakeAnthropic(counted_input_tokens=2_000)
    detector = ClaudeDetector(ledger=ledger, client=client)
    commitment = detector.preflight(requests_for(tmp_path))
    assert client.count_tokens_calls == 1
    # 3 requests x (2000 in @ $1/Mtok + 300 out @ $5/Mtok) x 0.5 batch discount
    expected = 3 * ((2_000 * 1.00 + MAX_OUTPUT_TOKENS * 5.00) / 1_000_000) * 0.5
    assert commitment.outstanding_usd == pytest.approx(expected)
    assert ledger.run_committed_usd == pytest.approx(expected)


def test_a_failed_submission_releases_the_reservation(tmp_path):
    """Nothing was submitted, so nothing will be charged — the reservation must
    not keep counting against the lifetime cap."""

    class FailingCreate(FakeAnthropic):
        def __init__(self):
            super().__init__()
            self.messages.batches.create = self._boom

        def _boom(self, requests):
            raise RuntimeError("network died")

    ledger = make_ledger(tmp_path)
    detector = ClaudeDetector(ledger=ledger, client=FailingCreate())
    with pytest.raises(RuntimeError, match="network died"):
        detector.detect_batch(requests_for(tmp_path, count=3))
    assert ledger.run_committed_usd == 0.0


def test_the_commitment_is_closed_after_all_results_are_read(tmp_path):
    ledger = make_ledger(tmp_path)
    detector = ClaudeDetector(ledger=ledger, client=FakeAnthropic())
    detector.detect_batch(requests_for(tmp_path, count=3))
    assert all(c.closed_at is not None for c in ledger.commitments)
    assert ledger.run_committed_usd == pytest.approx(ledger.run_actual_usd)


def test_detect_batch_aborts_before_creating_a_batch_when_over_cap(tmp_path):
    ledger = make_ledger(tmp_path, run_usd=0.000001)
    client = FakeAnthropic()
    detector = ClaudeDetector(ledger=ledger, client=client)
    with pytest.raises(SpendLimitExceeded):
        detector.detect_batch(requests_for(tmp_path))
    # The abort must happen before the batch is created — nothing was submitted.
    assert client.created_requests == []


def test_detect_batch_records_actual_usage_from_every_response(tmp_path):
    ledger = make_ledger(tmp_path)
    detector = ClaudeDetector(ledger=ledger, client=FakeAnthropic())
    detector.detect_batch(requests_for(tmp_path, count=3))
    actuals = [e for e in ledger.entries if e.kind == "actual"]
    assert len(actuals) == 3
    assert all(e.input_tokens == 1_500 and e.output_tokens == 60 for e in actuals)
    assert all(e.batch for e in actuals)


def test_detect_batch_parses_detections(tmp_path):
    detector = ClaudeDetector(ledger=make_ledger(tmp_path), client=FakeAnthropic())
    results = detector.detect_batch(requests_for(tmp_path, count=2))
    assert set(results) == {"cam0000", "cam0001"}
    assert results["cam0000"].detections[0].label == "sidewalk_shed"
    assert results["cam0000"].positive


def test_failed_batch_entries_become_errors_not_negatives(tmp_path):
    client = FakeAnthropic(result_type="errored")
    detector = ClaudeDetector(ledger=make_ledger(tmp_path), client=client)
    results = detector.detect_batch(requests_for(tmp_path, count=2))
    assert all(not r.ok for r in results.values())
    assert all(r.error == "batch_result_errored" for r in results.values())
    # An errored frame must never look like "no scaffold here".
    assert all(not r.positive for r in results.values())


def test_unparseable_response_becomes_an_error(tmp_path):
    client = FakeAnthropic(response_text="I could not analyse this image.")
    detector = ClaudeDetector(ledger=make_ledger(tmp_path), client=client)
    result = detector.detect_batch(requests_for(tmp_path, count=1))["cam0000"]
    assert not result.ok
    assert "unparseable_response" in result.error


def test_batch_requests_carry_the_frame_id_as_custom_id(tmp_path):
    client = FakeAnthropic()
    detector = ClaudeDetector(ledger=make_ledger(tmp_path), client=client)
    detector.detect_batch(requests_for(tmp_path, count=2))
    assert [r["custom_id"] for r in client.created_requests] == ["cam0000", "cam0001"]
    assert client.created_requests[0]["params"]["model"] == TIER_1_MODEL


def test_request_embeds_the_image_and_bounds_output(tmp_path):
    client = FakeAnthropic()
    detector = ClaudeDetector(ledger=make_ledger(tmp_path), client=client)
    detector.detect_batch(requests_for(tmp_path, count=1))
    params = client.created_requests[0]["params"]
    assert params["max_tokens"] == MAX_OUTPUT_TOKENS
    content = params["messages"][0]["content"]
    assert content[0]["type"] == "image"
    assert content[0]["source"]["media_type"] == "image/jpeg"


def test_png_frames_get_the_right_media_type(tmp_path):
    write_frame(tmp_path, "cam.png", MIN_FRAME_BYTES + 1)
    request = frames_to_requests(collect_frames(tmp_path))[0]
    assert request.media_type == "image/png"


def test_no_prompt_caching_is_configured(tmp_path):
    # The prompt is far below every model's cacheable minimum, so a breakpoint
    # would silently never cache while reading as an optimisation.
    client = FakeAnthropic()
    detector = ClaudeDetector(ledger=make_ledger(tmp_path), client=client)
    detector.detect_batch(requests_for(tmp_path, count=1))
    assert "cache_control" not in json.dumps(client.created_requests[0]["params"])


# --- construction ---


def test_build_detector_defaults_to_mock():
    settings = SimpleNamespace(detector_mode="mock", claude_model=TIER_1_MODEL)
    assert isinstance(build_detector(settings), MockDetector)


def test_build_detector_claude_mode(tmp_path):
    settings = SimpleNamespace(detector_mode="claude", claude_model=TIER_1_MODEL)
    detector = build_detector(settings, ledger=make_ledger(tmp_path))
    assert isinstance(detector, ClaudeDetector)
    assert detector.model_id == TIER_1_MODEL


def test_build_detector_rejects_an_unknown_mode():
    settings = SimpleNamespace(detector_mode="gemini", claude_model=TIER_1_MODEL)
    with pytest.raises(ValueError, match="unknown DETECTOR_MODE"):
        build_detector(settings)


def test_gemini_detector_is_gone():
    import scaffold_audit.detector as module

    assert not hasattr(module, "GeminiDetector")


def test_a_poll_timeout_leaves_the_commitment_open(tmp_path):
    """The batch was accepted and may still be billing. Closing on the failure
    path released the outstanding estimate for submitted work — and a 24h poll
    timeout is the most likely way a real batch run ends badly."""

    class TimingOut(FakeAnthropic):
        def __init__(self):
            super().__init__()
            self.messages.batches.retrieve = self._never_ends

        def _never_ends(self, batch_id):
            return SimpleNamespace(id=batch_id, processing_status="in_progress")

    ledger = make_ledger(tmp_path)
    detector = ClaudeDetector(
        ledger=ledger, client=TimingOut(), poll_seconds=0, timeout_seconds=-1
    )
    with pytest.raises(TimeoutError):
        detector.detect_batch(requests_for(tmp_path, count=120))

    commitment = ledger.commitments[-1]
    assert commitment.closed_at is None, "submitted work must stay committed"
    assert commitment.outstanding_requests == 120
    assert ledger.run_committed_usd > 0
    # And the next run must see it.
    successor = make_ledger(tmp_path)
    assert successor.lifetime_before_run_usd > 0


def test_a_failure_reading_results_leaves_the_commitment_open(tmp_path):
    class ResultsExplode(FakeAnthropic):
        def __init__(self):
            super().__init__()
            self.messages.batches.results = self._boom

        def _boom(self, batch_id):
            raise RuntimeError("connection reset mid-iteration")

    ledger = make_ledger(tmp_path)
    detector = ClaudeDetector(ledger=ledger, client=ResultsExplode())
    with pytest.raises(RuntimeError, match="connection reset"):
        detector.detect_batch(requests_for(tmp_path, count=3))
    assert ledger.commitments[-1].closed_at is None
    assert ledger.run_committed_usd > 0


# --- tier 0 final rules and the frozen manifest ---


def test_an_undecodable_frame_is_dropped_not_submitted(tmp_path):
    """The API would reject it, and the failure would arrive as a batch error
    rather than as a fact about the corpus."""
    from scaffold_audit.frames import DROP_UNDECODABLE

    write_frame(tmp_path, "corrupt.jpg", MIN_FRAME_BYTES + 100, fill=b"\xff\xd8notjpeg")
    triage = triage_frames(collect_frames(tmp_path))
    assert triage.kept == []
    assert triage.dropped[DROP_UNDECODABLE] == ["corrupt.jpg"]


def test_pixel_checks_can_be_skipped(tmp_path):
    write_frame(tmp_path, "any.jpg", MIN_FRAME_BYTES + 1)
    assert len(triage_frames(collect_frames(tmp_path), check_pixels=False).kept) == 1


def test_manifest_round_trips(tmp_path):
    from scaffold_audit.frames import verify_manifest, write_manifest

    frames = tmp_path / "frames"
    frames.mkdir()
    for index in range(3):
        write_frame(frames, f"f{index}.jpg", MIN_FRAME_BYTES + index, fill=bytes([index + 1]))
    triage = triage_frames(collect_frames(frames), check_pixels=False)
    manifest = tmp_path / "frame_manifest.json"
    payload = write_manifest(triage, manifest, run_id="r1")
    assert payload["frame_count"] == 3
    assert verify_manifest(manifest, frames)["verified"] == 3


def test_manifest_refuses_a_changed_universe(tmp_path):
    """A sample drawn against a different universe is not a smaller sample, it
    is a different experiment."""
    from scaffold_audit.frames import ManifestMismatch, verify_manifest, write_manifest

    frames = tmp_path / "frames"
    frames.mkdir()
    write_frame(frames, "f0.jpg", MIN_FRAME_BYTES + 1, fill=b"a")
    manifest = tmp_path / "m.json"
    write_manifest(triage_frames(collect_frames(frames), check_pixels=False), manifest, "r1")

    write_frame(frames, "f0.jpg", MIN_FRAME_BYTES + 1, fill=b"b")  # same name, new bytes
    with pytest.raises(ManifestMismatch, match="1 changed"):
        verify_manifest(manifest, frames)


def test_manifest_refuses_a_missing_frame(tmp_path):
    from scaffold_audit.frames import ManifestMismatch, verify_manifest, write_manifest

    frames = tmp_path / "frames"
    frames.mkdir()
    write_frame(frames, "f0.jpg", MIN_FRAME_BYTES + 1)
    manifest = tmp_path / "m.json"
    write_manifest(triage_frames(collect_frames(frames), check_pixels=False), manifest, "r1")
    (frames / "f0.jpg").unlink()
    with pytest.raises(ManifestMismatch, match="1 missing"):
        verify_manifest(manifest, frames)
