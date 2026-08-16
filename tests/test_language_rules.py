"""Repo-wide enforcement of SPEC.md sections 4 and 5.

The earlier tests asserted over ``Finding`` objects built in categories.py — the
one module that already complied. They could not see review_app.py rendering
"Likely illegal", or the detector emitting confidence floats. These tests scan
the source tree instead, so a violation anywhere in reachable code fails the
suite rather than waiting to be noticed in a demo.

Scope is source we ship: Python, Markdown, SQL, and shell. SPEC.md is exempt
only where it states the rules it is defining.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

SCANNED_SUFFIXES = (".py", ".md", ".sql", ".sh", ".env")
SKIP_DIRS = {".venv", ".git", "__pycache__", "runs", "data_cache", "frames-rain", ".pytest_cache"}

# SPEC.md and this file state the rules, so they necessarily contain the words.
# categories.py and review_app.py state them in the comments that enforce them.
RULE_STATING_FILES = {
    "SPEC.md",
    "test_language_rules.py",
    "test_categories.py",
    "categories.py",
    "detector.py",
    "models.py",
    "pricing.py",
    "review_app.py",
    "duration_report.py",
    "README.md",
}

# SPEC.md section 5.
BANNED_WORDS = ("illegal", "violation", "unpermitted", "offender")

# SPEC.md decision 4: no accuracy, precision, recall, or probability-styled
# confidence anywhere in output.
BANNED_METRIC_IDENTIFIERS = (
    "detection_confidence",
    "confidence_score",
    "precision_score",
    "accuracy_score",
)


def source_files() -> list[Path]:
    found: list[Path] = []
    for path in REPO.rglob("*"):
        if not path.is_file() or path.suffix not in SCANNED_SUFFIXES:
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        found.append(path)
    return sorted(found)


def scannable_files() -> list[Path]:
    return [p for p in source_files() if p.name not in RULE_STATING_FILES]


def test_the_scan_actually_covers_the_repo():
    # A scan that silently matched nothing would pass every test below.
    names = {p.name for p in source_files()}
    assert {"review_app.py", "categories.py", "timeline.py", "SPEC.md"} <= names
    assert len(scannable_files()) >= 5


@pytest.mark.parametrize("word", BANNED_WORDS)
def test_no_banned_legal_language_in_source(word):
    pattern = re.compile(rf"\b{word}\w*", re.IGNORECASE)
    offenders = []
    for path in scannable_files():
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                offenders.append(f"{path.relative_to(REPO)}:{lineno}: {line.strip()[:100]}")
    assert not offenders, "SPEC.md section 5 forbids this word:\n" + "\n".join(offenders)


# Prose may discuss confidence — the prompt forbids it, the docs explain why.
# What decision 4 actually bans is *emitting* one, so the scan targets the
# syntax of emission rather than the word.
CONFIDENCE_EMISSION = re.compile(
    r"""
      ["']confidence["']\s*:          # a JSON / dict key
    | \bconfidence\s*[:=]\s*(?!\s*$)  # a dataclass field or assignment
      (?!.*(?:not|never|no)\b)
    | \.confidence\b                  # reading the attribute off an object
    | \$\{[^}]*\.confidence           # a JS template rendering it
    """,
    re.VERBOSE | re.IGNORECASE,
)

# Lines that construct a violation deliberately in order to assert it is
# rejected are the tests for this rule, not breaches of it.
CONFIDENCE_TEST_FILES = {"test_language_rules.py", "test_detector.py", "test_categories.py"}


def test_no_confidence_value_is_emitted_anywhere():
    """A confidence value must not be emitted. Prose about the ban is fine."""
    offenders = []
    for path in source_files():
        if path.name in CONFIDENCE_TEST_FILES:
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if CONFIDENCE_EMISSION.search(line):
                offenders.append(f"{path.relative_to(REPO)}:{lineno}: {line.strip()[:100]}")
    assert not offenders, (
        "SPEC.md decision 4 forbids emitting a confidence value:\n" + "\n".join(offenders)
    )


def test_the_confidence_scan_would_catch_a_real_violation():
    """Guards the guard: a scan that matches nothing passes vacuously."""
    assert CONFIDENCE_EMISSION.search('"confidence": 0.87,')
    assert CONFIDENCE_EMISSION.search("    confidence: float")
    assert CONFIDENCE_EMISSION.search("print(detection.confidence)")
    assert CONFIDENCE_EMISSION.search("`${d.label}, ${d.confidence}`")
    # ...and does not fire on prose that forbids it.
    assert not CONFIDENCE_EMISSION.search("Do not report a confidence, probability, or score.")
    assert not CONFIDENCE_EMISSION.search("No detector reports a confidence value.")


@pytest.mark.parametrize("identifier", BANNED_METRIC_IDENTIFIERS)
def test_no_accuracy_or_precision_metric_fields(identifier):
    offenders = [
        f"{path.relative_to(REPO)}"
        for path in scannable_files()
        if identifier in path.read_text(encoding="utf-8")
    ]
    assert not offenders, f"{identifier} violates SPEC.md decision 4: {offenders}"


def test_no_percentage_styled_accuracy_claim():
    """Catches 'precision: 87%' / '92% accurate' style claims in any source."""
    pattern = re.compile(
        r"(accuracy|precision|recall|f1)\W{0,3}\d+(\.\d+)?\s*%|\d+(\.\d+)?\s*%\s*(accurate|precise)",
        re.IGNORECASE,
    )
    offenders = []
    for path in scannable_files():
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                offenders.append(f"{path.relative_to(REPO)}:{lineno}: {line.strip()[:100]}")
    assert not offenders, "SPEC.md decision 4 forbids accuracy claims:\n" + "\n".join(offenders)


def test_no_live_gemini_code_path():
    """The credential is dead. Prose recording its removal is fine; a reachable
    call path is not, because it would fail at runtime having promised to work."""
    live_markers = ("GeminiDetector", "google.genai", "from google import genai", "google-genai")
    offenders = []
    for path in source_files():
        if path.name in {"test_language_rules.py", "test_detector.py"}:
            continue  # these assert the absence, so they must name it
        text = path.read_text(encoding="utf-8")
        for marker in live_markers:
            if marker in text:
                offenders.append(f"{path.relative_to(REPO)}: {marker}")
    assert not offenders, f"live Gemini code path remains: {offenders}"
