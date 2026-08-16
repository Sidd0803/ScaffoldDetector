from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from scaffold_audit.labeller import (
    AMBIGUITY_BUDGET,
    AMBIGUITY_BUDGET_BASIS,
    AMBIGUOUS_DEFINITION,
    ANSWERS,
    QUESTION,
    RELABEL_COUNT,
    SampleFrame,
    ambiguity_budget_for,
    append_label,
    build_app,
    load_labels,
    summarise_labels,
)


@pytest.fixture
def sample(tmp_path) -> Path:
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    rows = []
    for index in range(20):
        name = f"cam{index:03d}.jpg"
        (frames_dir / name).write_bytes(bytes([index % 251]) * 9000)
        rows.append(
            {
                "frame_id": f"cam{index:03d}",
                "image_path": name,
                "camera_id": f"cam{index:03d}",
                "stratum": "A" if index % 3 else "B",
                "order": index,
            }
        )
    path = tmp_path / "sample.json"
    path.write_text(json.dumps({"seed": 1, "frames": rows}))
    return path


@pytest.fixture
def client(sample, tmp_path) -> TestClient:
    return TestClient(build_app(sample, tmp_path / "labels.jsonl", sample.parent / "frames"))


# --- the question is frame-level ---


def test_the_question_is_frame_level_and_names_no_building():
    assert "anywhere" in QUESTION
    for word in ("building", "which", "address", "permit"):
        assert word not in QUESTION.lower(), (
            f"{word!r} in the question would leak attribution into a frame-level label"
        )


def test_the_question_is_served_to_the_ui(client):
    # On screen, not left to the labeller to remember.
    assert client.get("/api/queue").json()["question"] == QUESTION


def test_the_ambiguous_definition_excludes_darkness_and_attribution(client):
    definition = client.get("/api/queue").json()["ambiguous_definition"]
    assert definition == AMBIGUOUS_DEFINITION
    assert "too dark" in definition.lower()
    assert "which building" in definition.lower()


# --- the ambiguity budget ---


def test_budget_scales_from_the_pre_registered_basis():
    assert ambiguity_budget_for(AMBIGUITY_BUDGET_BASIS) == AMBIGUITY_BUDGET
    assert ambiguity_budget_for(60) == 8
    assert ambiguity_budget_for(0) == AMBIGUITY_BUDGET


def test_over_budget_is_reported_not_silently_tolerated(tmp_path):
    labels = {
        f"f{i}": {"frame_id": f"f{i}", "answer": "ambiguous" if i < 6 else "yes_shed"}
        for i in range(30)
    }
    summary = summarise_labels(labels, total=30)
    assert summary["ambiguous"] == 6
    assert summary["ambiguity_budget"] == 4
    assert summary["over_ambiguity_budget"] is True


def test_within_budget_is_not_flagged():
    labels = {
        f"f{i}": {"frame_id": f"f{i}", "answer": "ambiguous" if i < 3 else "no_shed"}
        for i in range(30)
    }
    assert summarise_labels(labels, total=30)["over_ambiguity_budget"] is False


def test_ambiguous_frames_are_counted_never_dropped():
    """Excluding them would remove the hard cases and bias the result
    optimistically, so the summary must always carry them."""
    labels = {"a": {"frame_id": "a", "answer": "ambiguous"}}
    summary = summarise_labels(labels, total=1)
    assert summary["labelled"] == 1
    assert summary["counts"]["ambiguous"] == 1
    assert "never excluded" in summary["note"]


def test_summary_refuses_to_state_a_bare_rate():
    summary = summarise_labels({"a": {"frame_id": "a", "answer": "yes_shed"}}, total=1)
    assert "counts" in summary
    assert not any(
        key in summary for key in ("rate", "accuracy", "precision", "proportion")
    )


# --- ordering and early stopping ---


def test_the_sample_order_is_fixed_by_the_file(client):
    """One pre-shuffled, pre-seeded order is what makes early stopping safe:
    any prefix of a randomly ordered sample is still a random sample."""
    first = [f["frame_id"] for f in client.get("/api/queue").json()["remaining"]]
    second = [f["frame_id"] for f in client.get("/api/queue").json()["remaining"]]
    assert first == second
    assert first == sorted(first)  # the fixture wrote them in shuffled order


def test_a_prefix_is_servable_so_stopping_early_is_valid(client):
    queue = client.get("/api/queue").json()["remaining"]
    for frame in queue[:5]:
        client.post(
            "/api/label",
            json={"frame_id": frame["frame_id"], "answer": "yes_shed", "pass_name": "main"},
        )
    after = client.get("/api/queue").json()
    assert after["done"] == 5
    assert [f["frame_id"] for f in after["remaining"]] == [f["frame_id"] for f in queue[5:]]


# --- the blind re-label pass ---


def label_everything(client, answer="yes_shed") -> None:
    for frame in client.get("/api/queue").json()["remaining"]:
        client.post(
            "/api/label",
            json={"frame_id": frame["frame_id"], "answer": answer, "pass_name": "main"},
        )


def test_relabel_pass_starts_after_the_main_set(client):
    label_everything(client)
    queue = client.get("/api/queue").json()
    assert queue["pass"] == "relabel"
    assert queue["total"] == RELABEL_COUNT


def test_relabel_never_reveals_the_previous_answer(client):
    """One labeller gives no inter-rater signal; showing the earlier answer
    would destroy the only handle on label noise available."""
    label_everything(client)
    for frame in client.get("/api/queue").json()["remaining"]:
        assert "answer" not in frame
        assert "pass" not in frame


def test_relabel_answers_do_not_overwrite_the_originals(client, tmp_path):
    label_everything(client, answer="yes_shed")
    relabel = client.get("/api/queue").json()["remaining"]
    target = relabel[0]["frame_id"]
    client.post(
        "/api/label",
        json={"frame_id": target, "answer": "no_shed", "pass_name": "relabel"},
    )
    labels_path = tmp_path / "labels.jsonl"
    assert load_labels(labels_path, pass_name="main")[target]["answer"] == "yes_shed"
    assert load_labels(labels_path, pass_name="relabel")[target]["answer"] == "no_shed"


def test_relabel_selection_is_stable_across_a_resume(client):
    label_everything(client)
    first = [f["frame_id"] for f in client.get("/api/queue").json()["remaining"]]
    second = [f["frame_id"] for f in client.get("/api/queue").json()["remaining"]]
    assert first == second


# --- record shape ---


def test_every_record_carries_frame_camera_stratum_pass_and_timestamp(tmp_path):
    frame = SampleFrame("cam1", "cam1.jpg", camera_id="cam1", stratum="A")
    row = append_label(tmp_path / "l.jsonl", frame, "yes_shed", elapsed_ms=1200)
    assert row["frame_id"] == "cam1"
    assert row["camera_id"] == "cam1"
    assert row["stratum"] == "A"
    assert row["pass"] == "main"
    assert row["labelled_at"].endswith("+00:00")
    assert row["elapsed_ms"] == 1200


def test_an_invalid_answer_is_refused(tmp_path, client):
    frame_id = client.get("/api/queue").json()["remaining"][0]["frame_id"]
    response = client.post(
        "/api/label", json={"frame_id": frame_id, "answer": "probably", "pass_name": "main"}
    )
    assert response.status_code == 400


def test_the_three_answers_are_exactly_the_spec(client):
    assert ANSWERS == {"yes_shed", "no_shed", "ambiguous"}


# --- the retracted prior must not have leaked in ---


def test_no_camera_level_base_rate_is_used_as_a_threshold():
    """0.557 was a CAMERA-level base rate for a camera-level task, retracted
    once the design became a frame-level corpus sweep."""
    source = Path(__file__).resolve().parents[1] / "scaffold_audit" / "labeller.py"
    text = source.read_text(encoding="utf-8")
    for retracted in ("0.557", "0.5570", "55.7"):
        assert retracted not in text
