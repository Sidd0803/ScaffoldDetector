from __future__ import annotations

import json
import os
import random
import re
from pathlib import Path

from .config import Settings
from .models import Detection


PROMPT = """Detect visible sidewalk sheds or construction scaffolds in this NYC traffic camera image.
Return only JSON in this shape:
{"detections":[{"label":"sidewalk_shed|supported_scaffold|suspended_scaffold|uncertain_scaffold","box_2d":[ymin,xmin,ymax,xmax],"confidence":0.0,"evidence":"short visual reason"}]}
Use normalized coordinates from 0 to 1000. If nothing is visible, return {"detections":[]}.
"""


class Detector:
    def detect(self, image_path: str, camera_name: str) -> list[Detection]:
        raise NotImplementedError


class MockDetector(Detector):
    """Deterministic stand-in so the app can be developed before Gemini creds exist."""

    def detect(self, image_path: str, camera_name: str) -> list[Detection]:
        seed = f"{Path(image_path).name}:{camera_name}"
        rng = random.Random(seed)
        likely = bool(re.search(r"broadway|ave|street|st|plaza|canal|madison|lexington", camera_name, re.I))
        if not likely or rng.random() > 0.16:
            return []
        xmin = rng.randint(40, 420)
        ymin = rng.randint(180, 620)
        return [
            Detection(
                label="uncertain_scaffold",
                box_2d=[ymin, xmin, min(ymin + rng.randint(90, 240), 950), min(xmin + rng.randint(160, 420), 980)],
                confidence=round(rng.uniform(0.52, 0.78), 2),
                evidence="Mock detection for pipeline testing; replace with Gemini output.",
            )
        ]


class GeminiDetector(Detector):
    def __init__(self, settings: Settings) -> None:
        try:
            from google import genai
            from google.genai.types import Part
        except ImportError as exc:
            raise RuntimeError("Install google-genai to use DETECTOR_MODE=gemini") from exc
        if not settings.gcp_project:
            raise RuntimeError("Set GOOGLE_CLOUD_PROJECT or GCP_PROJECT for Gemini detection")
        self._part_cls = Part
        self._client = genai.Client(
            vertexai=True,
            project=settings.gcp_project,
            location=settings.gcp_location,
        )
        self._model = settings.gemini_model

    def detect(self, image_path: str, camera_name: str) -> list[Detection]:
        image_bytes = Path(image_path).read_bytes()
        response = self._client.models.generate_content(
            model=self._model,
            contents=[
                PROMPT + f"\nCamera name: {camera_name}",
                self._part_cls.from_bytes(data=image_bytes, mime_type="image/jpeg"),
            ],
        )
        return parse_detections(response.text or "")


def parse_detections(text: str) -> list[Detection]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?", "", cleaned).strip()
        cleaned = re.sub(r"```$", "", cleaned).strip()
    data = json.loads(cleaned)
    detections: list[Detection] = []
    for item in data.get("detections", []):
        box = [int(v) for v in item.get("box_2d", [])[:4]]
        if len(box) != 4:
            continue
        detections.append(
            Detection(
                label=str(item.get("label", "uncertain_scaffold")),
                box_2d=box,
                confidence=float(item.get("confidence", 0)),
                evidence=str(item.get("evidence", ""))[:500],
            )
        )
    return detections


def build_detector(settings: Settings) -> Detector:
    mode = settings.detector_mode
    if mode == "gemini":
        return GeminiDetector(settings)
    if mode == "auto" and settings.gcp_project and os.getenv("GOOGLE_APPLICATION_CREDENTIALS"):
        return GeminiDetector(settings)
    return MockDetector()

