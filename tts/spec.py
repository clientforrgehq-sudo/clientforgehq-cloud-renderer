"""Strict validation of the TTS spec (schema_version 1) fetched from the private Drive input folder.

Rules: unknown keys are rejected; the script is plain text only (never executed, never interpolated into a shell, never
used to fetch anything); the voice is a PROFILE name from a fixed allow-list; the output format is an allow-list.
The worker never rewrites the script: script writing and approval happen upstream.
"""
from __future__ import annotations

import re

from .errors import SpecError
from .profiles import PROFILES

ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}\Z")
KEYS = {"schema_version", "request_id", "approved_for_tts", "voice_profile", "output_format", "script"}
OUTPUT_FORMATS = {"mp3"}
MAX_SCRIPT_CHARS = 900
MAX_SCRIPT_WORDS = 140
MIN_SCRIPT_CHARS = 5
# Estimated speaking time, checked BEFORE any model download or synthesis. Deliberately pessimistic (150 words/min, 15 chars/s)
# and kept below the 60 s audio QC ceiling (tts.audio.MAX_DURATION_S) so an over-long script fails fast instead of after synthesis.
WORDS_PER_SECOND = 2.5
CHARS_PER_SECOND = 15.0
MAX_ESTIMATED_S = 58.0
# control characters (newline, tab and carriage return are allowed as whitespace), braces, backslash, angle brackets, backticks
FORBIDDEN_RE = re.compile(r"[{}\\<>`\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
PLACEHOLDER_RE = re.compile(r"\{\{|\}\}|\bTODO\b|\bTBD\b|PLACEHOLDER|lorem ipsum|\bXXX+\b|\[[A-Z_ ]{3,}\]", re.I)
URL_RE = re.compile(r"://|\bwww\.", re.I)


def estimate_duration_s(script: str, speed: float = 1.0) -> float:
    """Pessimistic speaking-time estimate in seconds for a script at a profile's pace multiplier."""
    text = script.strip()
    return round(max(len(text.split()) / WORDS_PER_SECOND, len(text) / CHARS_PER_SECOND) / speed, 1)


def validate_script(script, speed: float = 1.0) -> str:
    if not isinstance(script, str):
        raise SpecError("script must be a string", "script_invalid")
    text = script.strip()
    if not (MIN_SCRIPT_CHARS <= len(text) <= MAX_SCRIPT_CHARS):
        raise SpecError(f"script length must be {MIN_SCRIPT_CHARS}-{MAX_SCRIPT_CHARS} characters", "script_invalid")
    if len(text.split()) > MAX_SCRIPT_WORDS:
        raise SpecError(f"script exceeds {MAX_SCRIPT_WORDS} words", "script_invalid")
    if FORBIDDEN_RE.search(text):
        raise SpecError("script contains forbidden characters", "script_invalid")
    if PLACEHOLDER_RE.search(text):
        raise SpecError("script contains placeholder text", "script_invalid")
    if URL_RE.search(text):
        raise SpecError("script must not contain URLs", "script_invalid")
    if not re.search(r"[A-Za-z]", text):
        raise SpecError("script has no letters", "script_invalid")
    if estimate_duration_s(text, speed) > MAX_ESTIMATED_S:
        raise SpecError(f"script is estimated to run longer than {MAX_ESTIMATED_S:.0f} seconds", "script_invalid")
    return text


def validate_spec(spec, request_id: str) -> dict:
    """Returns a normalized dict (script stripped). Never echoes script content in errors."""
    if not isinstance(spec, dict):
        raise SpecError("spec must be a JSON object")
    extra = set(spec) - KEYS
    if extra:
        raise SpecError(f"spec has unknown keys: {sorted(extra)}")
    for k in sorted(KEYS):
        if k not in spec:
            raise SpecError(f"spec.{k} is required")
    sv = spec["schema_version"]
    if isinstance(sv, bool) or sv != 1:
        raise SpecError("unsupported schema_version")
    rid = spec["request_id"]
    if not isinstance(rid, str) or not ID_RE.match(rid):
        raise SpecError("spec.request_id is invalid")
    if rid != request_id:
        raise SpecError("spec.request_id does not match the dispatched request_id")
    if spec["approved_for_tts"] is not True:
        raise SpecError("spec is not approved for TTS", "not_approved")
    vp = spec["voice_profile"]
    if not isinstance(vp, str) or vp not in PROFILES:
        raise SpecError("voice_profile is not an approved profile", "voice_unsupported")
    fmt = spec["output_format"]
    if not isinstance(fmt, str) or fmt not in OUTPUT_FORMATS:
        raise SpecError("output_format is not allowed")
    return {"schema_version": 1, "request_id": rid, "voice_profile": vp, "output_format": fmt,
            "script": validate_script(spec["script"], PROFILES[vp].speed)}
