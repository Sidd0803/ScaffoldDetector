from __future__ import annotations

from .matcher import NearbyPermits
from .models import Detection


def classify_case(detection: Detection | None, nearby: NearbyPermits) -> tuple[str, str, str, str]:
    if detection:
        if detection.confidence < 0.55 or detection.label == "uncertain_scaffold":
            return (
                "needs_review_uncertain_visual",
                "needs_review",
                "medium",
                "Gemini saw a possible scaffold, but confidence or label is uncertain.",
            )
        if nearby.nearest_lapsed:
            return (
                "likely_illegal_visible_lapsed",
                "likely_illegal",
                "high",
                "Gemini detected a visible scaffold near an expired or lapsed scaffold permit.",
            )
        if nearby.nearest_active:
            return (
                "likely_permitted_visible_active",
                "likely_permitted",
                "low",
                "Gemini detected a visible scaffold near an apparently active scaffold permit.",
            )
        return (
            "needs_investigation_visible_no_permit_match",
            "needs_investigation",
            "high",
            "Gemini detected a visible scaffold, but no nearby scaffold permit record was matched.",
        )
    if nearby.nearest_lapsed:
        return (
            "no_visual_violation_lapsed_record",
            "no_visual_violation",
            "low",
            "A lapsed scaffold permit is near the camera, but Gemini did not detect a scaffold in the snapshot.",
        )
    return (
        "no_case",
        "no_action",
        "none",
        "No visible scaffold detection and no nearby lapsed scaffold permit.",
    )
