"""Pluggable scaffold detectors.

``Detector`` is batch-first. The Message Batches API is billed at half the
standard rate and every tier here screens hundreds of frames at once, so a
one-frame-at-a-time interface would have been the wrong shape and twice the price.

The Gemini detector is gone: the credential is dead, and the interface it
implemented could not express batching or a spend ledger.

**No detector reports a confidence value.** No labelled evaluation set exists for
this tool, so a per-frame probability would be an unfounded number (SPEC.md
decision 4). Ranking uses the agreement rate across frames of the same camera,
computed in Phase 3, not model self-report.

Prompt caching is deliberately not used: the prompt is ~300 tokens, below the
cacheable minimum for every model here, so a breakpoint would silently never
cache while still reading as an optimisation.
"""

from __future__ import annotations

import base64
import json
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from random import Random
from typing import Any, Iterable, Sequence

from .config import Settings
from .models import Detection
from .pricing import TIER_1_MODEL
from .spend import SpendLedger

LABELS = ("sidewalk_shed", "supported_scaffold", "suspended_scaffold", "uncertain")

PROMPT = """You are screening a NYC DOT traffic camera still for structures over the sidewalk.

Report only what is visible in this image. Do not infer permits, legality, or duration.

Labels:
- sidewalk_shed: an overhead plywood-and-pipe canopy over the sidewalk
- supported_scaffold: pipe scaffolding rising up a building facade
- suspended_scaffold: a platform hung from above
- uncertain: something structure-like you cannot resolve

Return only JSON:
{"detections":[{"label":"sidewalk_shed","box_2d":[ymin,xmin,ymax,xmax],"evidence":"short visual reason"}]}

box_2d uses normalized coordinates from 0 to 1000. Return {"detections":[]} if nothing is visible.
Do not report a confidence, probability, or score. Omit anything you are not describing from the image itself.
"""

# The response is a small JSON object — a handful of detections with short
# evidence strings. This is a genuine ceiling, not a round number: preflight
# estimates at max_tokens, so a loose value here inflates every estimate and
# aborts runs that would have been affordable. 300 tokens fits roughly four
# detections; output beyond that is a malformed response, not a useful one.
MAX_OUTPUT_TOKENS = 300


@dataclass(frozen=True)
class DetectionRequest:
    """One frame to screen. ``frame_id`` becomes the batch ``custom_id``."""

    frame_id: str
    image_path: Path
    camera_name: str

    @property
    def media_type(self) -> str:
        suffix = self.image_path.suffix.lower()
        return "image/png" if suffix == ".png" else "image/jpeg"


@dataclass
class DetectionResult:
    frame_id: str
    detections: list[Detection] = field(default_factory=list)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def positive(self) -> bool:
        return self.ok and bool(self.detections)


class Detector(ABC):
    """A real interface: implementations differ in backend, not in shape."""

    name: str = "detector"
    model_id: str = ""

    @abstractmethod
    def detect_batch(self, requests: Sequence[DetectionRequest]) -> dict[str, DetectionResult]:
        """Screen every request. Returns results keyed by ``frame_id``.

        Implementations must return an entry for every request — a failed frame
        gets a result carrying ``error``, never a missing key, so a caller can
        never mistake a dropped frame for a negative.
        """


class MockDetector(Detector):
    """Deterministic stand-in for repeatable demos with no API key and no spend.

    Makes no visual claim whatsoever; the output exists to exercise the pipeline.
    """

    name = "mock"
    model_id = "mock"

    def __init__(self, hit_rate: float = 0.16, seed: str = "scaffold-audit") -> None:
        self.hit_rate = hit_rate
        self.seed = seed

    def detect_batch(self, requests: Sequence[DetectionRequest]) -> dict[str, DetectionResult]:
        results: dict[str, DetectionResult] = {}
        for request in requests:
            rng = Random(f"{self.seed}:{request.frame_id}")
            if rng.random() > self.hit_rate:
                results[request.frame_id] = DetectionResult(request.frame_id)
                continue
            xmin = rng.randint(40, 420)
            ymin = rng.randint(180, 620)
            results[request.frame_id] = DetectionResult(
                request.frame_id,
                detections=[
                    Detection(
                        label="uncertain",
                        box_2d=[
                            ymin,
                            xmin,
                            min(ymin + rng.randint(90, 240), 950),
                            min(xmin + rng.randint(160, 420), 980),
                        ],
                        evidence="Mock output for pipeline testing. Not a visual claim.",
                    )
                ],
            )
        return results


class ClaudeDetector(Detector):
    """Screens frames through the Message Batches API, under the spend ledger.

    The ledger is not optional. ``preflight`` runs before the batch is created
    and raises if the estimate does not fit, so the abort happens before any
    request leaves the process.
    """

    name = "claude"

    def __init__(
        self,
        model_id: str = TIER_1_MODEL,
        ledger: SpendLedger | None = None,
        tier: str = "tier1",
        poll_seconds: float = 20.0,
        timeout_seconds: float = 24 * 3600,
        client: Any = None,
    ) -> None:
        self.model_id = model_id
        self.ledger = ledger
        self.tier = tier
        self.poll_seconds = poll_seconds
        self.timeout_seconds = timeout_seconds
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            try:
                import anthropic
            except ImportError as exc:
                raise RuntimeError(
                    "Install the `anthropic` package to use DETECTOR_MODE=claude"
                ) from exc
            self._client = anthropic.Anthropic()
        return self._client

    # --- request construction ---

    def _content(self, request: DetectionRequest) -> list[dict[str, Any]]:
        image_b64 = base64.standard_b64encode(request.image_path.read_bytes()).decode("utf-8")
        return [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": request.media_type,
                    "data": image_b64,
                },
            },
            {"type": "text", "text": f"{PROMPT}\nCamera: {request.camera_name}"},
        ]

    def _params(self, request: DetectionRequest) -> dict[str, Any]:
        return {
            "model": self.model_id,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "messages": [{"role": "user", "content": self._content(request)}],
        }

    def count_input_tokens(self, request: DetectionRequest) -> int:
        counted = self.client.messages.count_tokens(
            model=self.model_id, messages=self._params(request)["messages"]
        )
        return counted.input_tokens

    def affordable_subset(
        self, requests: Sequence[DetectionRequest]
    ) -> tuple[list[DetectionRequest], int]:
        """Trim a tier to what the remaining budget covers.

        Preflight estimates at ``max_tokens``, so a large tier can be judged
        unaffordable even though its real output is far shorter. Screening the
        frames that fit and recording how many were skipped is more useful than
        aborting the run outright — and the skipped count is written to
        ``run_meta`` so a partial pass is never mistaken for a complete one.
        """
        if self.ledger is None or not requests:
            return list(requests), 0
        input_tokens = self.count_input_tokens(requests[0])
        affordable = self.ledger.affordable_requests(
            self.model_id, input_tokens, MAX_OUTPUT_TOKENS, batch=True
        )
        if affordable >= len(requests):
            return list(requests), 0
        return list(requests[:affordable]), len(requests) - affordable

    def preflight(self, requests: Sequence[DetectionRequest]):
        """Count tokens on a representative frame, then reserve budget.

        count_tokens is the authoritative figure — it accounts for the model's
        image resolution tier without us reimplementing the patch arithmetic,
        which is where the offline estimate went wrong twice.

        Raises ``SpendLimitExceeded`` from the ledger if this tier does not fit.
        """
        if self.ledger is None or not requests:
            return None
        self.ledger.check_still_within_caps(self.tier)
        counted = self.client.messages.count_tokens(
            model=self.model_id, messages=self._params(requests[0])["messages"]
        )
        return self.ledger.preflight(
            tier=self.tier,
            model=self.model_id,
            input_tokens=counted.input_tokens,
            max_output_tokens=MAX_OUTPUT_TOKENS,
            requests=len(requests),
            batch=True,
        )

    # --- execution ---

    def detect_batch(self, requests: Sequence[DetectionRequest]) -> dict[str, DetectionResult]:
        if not requests:
            return {}
        # preflight reserves the budget before anything is submitted. The
        # Batches API commits money at create and settles it up to 24 hours
        # later, so the reservation must already be on disk by then.
        commitment = self.preflight(requests)

        try:
            batch = self.client.messages.batches.create(
                requests=[
                    {"custom_id": request.frame_id, "params": self._params(request)}
                    for request in requests
                ]
            )
        except Exception:
            # Nothing was submitted, so nothing will be charged. Release the
            # reservation rather than leaving it counting against the cap.
            if commitment is not None and self.ledger is not None:
                self.ledger.cancel_commitment(commitment)
            raise
        if commitment is not None and self.ledger is not None:
            self.ledger.attach_provider_ref(commitment, batch.id)

        try:
            batch = self._await_batch(batch.id)

            results = {r.frame_id: DetectionResult(r.frame_id) for r in requests}
            for entry in self.client.messages.batches.results(batch.id):
                frame_id = entry.custom_id
                outcome = entry.result
                if outcome.type != "succeeded":
                    results[frame_id] = DetectionResult(
                        frame_id, error=f"batch_result_{outcome.type}"
                    )
                    continue
                message = outcome.message
                usage = getattr(message, "usage", None)
                if commitment is not None and self.ledger is not None and usage is not None:
                    # Settles exactly one request's worth of the commitment, so
                    # the remaining outstanding estimate stays committed.
                    self.ledger.settle(
                        commitment,
                        input_tokens=getattr(usage, "input_tokens", 0) or 0,
                        output_tokens=getattr(usage, "output_tokens", 0) or 0,
                        requests=1,
                    )
                text = "".join(
                    block.text
                    for block in message.content
                    if getattr(block, "type", "") == "text"
                )
                try:
                    results[frame_id] = DetectionResult(
                        frame_id, detections=parse_detections(text)
                    )
                except (json.JSONDecodeError, ValueError, TypeError) as exc:
                    results[frame_id] = DetectionResult(
                        frame_id, error=f"unparseable_response: {exc}"
                    )
        except Exception:
            # The batch was accepted and may still be billing. Leaving the
            # commitment OPEN is the correct outcome for both interrupted
            # cases, and they are separate:
            #   - the process dies: nothing runs here, and the commitment is
            #     already on disk from open_commitment;
            #   - this raises (a 24h poll timeout, or the results loop failing
            #     mid-iteration): we must not close, because closing would
            #     release the outstanding estimate for work that was submitted.
            # A poll timeout is the most likely way a real batch run ends
            # badly, so this path matters more than the crash one.
            raise
        # Closed only on success, once every result has actually been read.
        if commitment is not None and self.ledger is not None:
            self.ledger.close_commitment(commitment)
        return results

    def _await_batch(self, batch_id: str) -> Any:
        deadline = time.monotonic() + self.timeout_seconds
        while True:
            batch = self.client.messages.batches.retrieve(batch_id)
            if batch.processing_status == "ended":
                return batch
            if time.monotonic() > deadline:
                raise TimeoutError(
                    f"batch {batch_id} still {batch.processing_status} after "
                    f"{self.timeout_seconds}s"
                )
            time.sleep(self.poll_seconds)


def parse_detections(text: str) -> list[Detection]:
    """Parse a model response into detections, dropping anything malformed.

    A ``confidence`` key in the response is ignored rather than stored: the
    schema has no field for it, so an unfounded probability cannot reach the
    output even if a model volunteers one.
    """
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?", "", cleaned).strip()
        cleaned = re.sub(r"```$", "", cleaned).strip()
    data = json.loads(cleaned)
    detections: list[Detection] = []
    for item in data.get("detections", []):
        raw_box = item.get("box_2d") or []
        try:
            box = [int(value) for value in raw_box[:4]]
        except (TypeError, ValueError):
            continue
        if len(box) != 4:
            continue
        label = str(item.get("label", "uncertain")).strip().lower()
        detections.append(
            Detection(
                label=label if label in LABELS else "uncertain",
                box_2d=box,
                evidence=str(item.get("evidence", ""))[:500],
            )
        )
    return detections


def build_detector(
    settings: Settings, ledger: SpendLedger | None = None, tier: str = "tier1"
) -> Detector:
    mode = settings.detector_mode.strip().lower()
    if mode == "mock":
        return MockDetector()
    if mode == "claude":
        return ClaudeDetector(model_id=settings.claude_model, ledger=ledger, tier=tier)
    raise ValueError(
        f"unknown DETECTOR_MODE {settings.detector_mode!r}; expected 'mock' or 'claude'"
    )


def frames_to_requests(paths: Iterable[Path]) -> list[DetectionRequest]:
    return [
        DetectionRequest(frame_id=path.stem, image_path=path, camera_name=path.stem.replace("_", " "))
        for path in paths
    ]
