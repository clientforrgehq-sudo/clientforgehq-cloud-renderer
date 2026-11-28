"""Strict validation of the M10 render spec (schema_version 1).

The spec is the single input contract between n8n (M10 "Build Render Spec") and this renderer.
It lives in PRIVATE Google Drive; only its file ID travels through the public workflow_dispatch.

Design rules:
  * Unknown keys are rejected (no silent contract drift).
  * Nothing the spec contains is ever executed or interpolated into a shell.
  * Fails closed: unconfirmed brand values, placeholders, missing licence/provenance,
    unretimed subtitles and missing approval all stop the render.
"""
from __future__ import annotations

import math
import re

from .errors import SpecError

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}\Z")  # \Z, not $: "$" also matches before a trailing newline
FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,100}\Z")
COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}\Z")
PLACEHOLDER_RE = re.compile(r"\{\{|\}\}|\bTODO\b|\bTBD\b|PLACEHOLDER|lorem ipsum|\bXXX+\b", re.I)
# ASS override/escape characters and control characters are refused outright.
FORBIDDEN_TEXT_RE = re.compile(r"[{}\\\x00-\x1f\x7f]")

RESOLUTIONS = {(1080, 1920), (720, 1280)}
FPS_ALLOWED = {24, 30}
LICENSES = {"owned", "licensed", "cc0", "cc-by", "ai-generated-own-account"}
KINDS = {"image", "video", "audio"}
SCENE_TYPES = {"media", "typography", "cta"}
MAX_SCENES = 20
MAX_TOTAL_S = 60.0
MIN_SCENE_S = 0.5
MAX_SCENE_S = 30.0
SYNC_TOL_S = 0.5  # |sum(scene durations) - decoded narration|


def _only(d, allowed, where):
    if not isinstance(d, dict):
        raise SpecError(f"{where} must be an object")
    extra = set(d) - set(allowed)
    if extra:
        raise SpecError(f"{where} has unknown keys: {sorted(extra)}")


def _req(d, key, where):
    if key not in d:
        raise SpecError(f"{where}.{key} is required")
    return d[key]


def _num(v, where, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise SpecError(f"{where} must be a finite number")
    if not (lo <= v <= hi):
        raise SpecError(f"{where} out of range [{lo}, {hi}]")
    return float(v)


def _int(v, where, lo, hi):
    if isinstance(v, bool) or not isinstance(v, int):
        raise SpecError(f"{where} must be an integer")
    if not (lo <= v <= hi):
        raise SpecError(f"{where} out of range [{lo}, {hi}]")
    return v


def _text(v, where, max_len):
    if not isinstance(v, str) or not v.strip():
        raise SpecError(f"{where} must be a non-empty string")
    if len(v) > max_len:
        raise SpecError(f"{where} longer than {max_len}")
    if FORBIDDEN_TEXT_RE.search(v):
        raise SpecError(f"{where} contains forbidden characters")
    if PLACEHOLDER_RE.search(v):
        raise SpecError(f"{where} contains placeholder text", reason="invalid_spec")
    return v.strip()


def _validate_spec(spec: dict, request_id: str) -> dict:
    """Return a normalised copy of the spec or raise SpecError."""
    _only(spec, {"schema_version", "request_id", "approved_for_render", "canvas", "audio",
                 "safe_zone", "branding", "assets", "scenes", "subtitles"}, "spec")
    if spec.get("schema_version") != 1:
        raise SpecError("schema_version must be 1")
    if spec.get("request_id") != request_id:
        raise SpecError("spec.request_id does not match the dispatched request_id")
    if spec.get("approved_for_render") is not True:
        raise SpecError("spec is not approved for render", reason="not_approved")

    # canvas
    canvas = _req(spec, "canvas", "spec")
    _only(canvas, {"width", "height", "fps"}, "canvas")
    w, h = _int(_req(canvas, "width", "canvas"), "canvas.width", 1, 10000), \
        _int(_req(canvas, "height", "canvas"), "canvas.height", 1, 10000)
    if (w, h) not in RESOLUTIONS:
        raise SpecError("unsupported canvas size")
    fps = _int(_req(canvas, "fps", "canvas"), "canvas.fps", 1, 120)
    if fps not in FPS_ALLOWED:
        raise SpecError("unsupported fps")

    # safe zone (pixel margins)
    sz = _req(spec, "safe_zone", "spec")
    _only(sz, {"top", "bottom", "left", "right"}, "safe_zone")
    safe = {k: _int(_req(sz, k, "safe_zone"), f"safe_zone.{k}", 0, 600) for k in ("top", "bottom", "left", "right")}
    if safe["top"] + safe["bottom"] >= h // 2 or safe["left"] + safe["right"] >= w // 2:
        raise SpecError("safe_zone leaves no usable area")

    # assets (provenance + licence are mandatory; fail closed)
    assets_in = _req(spec, "assets", "spec")
    if not isinstance(assets_in, dict) or not (1 <= len(assets_in) <= 40):
        raise SpecError("assets must be an object with 1-40 entries")
    assets = {}
    for aid, a in assets_in.items():
        if not ID_RE.match(aid):
            raise SpecError("invalid asset id")
        _only(a, {"file_id", "kind", "license", "source", "attribution"}, f"assets.{aid}")
        fid = _req(a, "file_id", f"assets.{aid}")
        if not isinstance(fid, str) or not FILE_ID_RE.match(fid):
            raise SpecError(f"assets.{aid}.file_id invalid")
        kind = _req(a, "kind", f"assets.{aid}")
        if kind not in KINDS:
            raise SpecError(f"assets.{aid}.kind invalid")
        lic = a.get("license")
        if lic not in LICENSES:
            raise SpecError(f"assets.{aid} has a missing or unapproved licence", reason="license_blocked")
        src = a.get("source")
        if not isinstance(src, str) or not src.strip() or len(src) > 200 or FORBIDDEN_TEXT_RE.search(src):
            raise SpecError(f"assets.{aid} has no valid provenance source", reason="license_blocked")
        attr = a.get("attribution")
        if lic == "cc-by":
            if not isinstance(attr, str) or not attr.strip():
                raise SpecError(f"assets.{aid} is cc-by but has no attribution", reason="license_blocked")
        assets[aid] = {"file_id": fid, "kind": kind, "license": lic, "source": src.strip(),
                       "attribution": attr.strip() if isinstance(attr, str) else None}

    # audio
    audio = _req(spec, "audio", "spec")
    _only(audio, {"narration_asset", "loudness_target_lufs", "true_peak_dbtp"}, "audio")
    nar = _req(audio, "narration_asset", "audio")
    if nar not in assets or assets[nar]["kind"] != "audio":
        raise SpecError("audio.narration_asset must reference an audio asset")
    lufs = _num(_req(audio, "loudness_target_lufs", "audio"), "audio.loudness_target_lufs", -23, -9)
    tp = _num(_req(audio, "true_peak_dbtp", "audio"), "audio.true_peak_dbtp", -6, -0.5)

    # branding: values must be confirmed, nothing invented
    br = _req(spec, "branding", "spec")
    _only(br, {"values_confirmed", "background_color", "text_color", "accent_color", "logo_asset"}, "branding")
    if br.get("values_confirmed") is not True:
        raise SpecError("brand values are not confirmed")
    for k in ("background_color", "text_color", "accent_color"):
        if not isinstance(br.get(k), str) or not COLOR_RE.match(br[k]):
            raise SpecError(f"branding.{k} must be #RRGGBB")
    logo = _req(br, "logo_asset", "branding")
    if logo not in assets or assets[logo]["kind"] != "image":
        raise SpecError("branding.logo_asset must reference an image asset")

    # scenes
    scenes_in = _req(spec, "scenes", "spec")
    if not isinstance(scenes_in, list) or not (2 <= len(scenes_in) <= MAX_SCENES):
        raise SpecError(f"scenes must be a list of 2-{MAX_SCENES}")
    scenes, seen, cursor = [], set(), 0.0
    for i, s in enumerate(scenes_in):
        where = f"scenes[{i}]"
        _only(s, {"id", "type", "start_s", "duration_s", "headline", "asset", "fallback_on_error"}, where)
        sid = _req(s, "id", where)
        if not isinstance(sid, str) or not re.match(r"^[A-Za-z0-9_-]{1,32}\Z", sid) or sid in seen:
            raise SpecError(f"{where}.id invalid or duplicated")
        seen.add(sid)
        stype = _req(s, "type", where)
        if stype not in SCENE_TYPES:
            raise SpecError(f"{where}.type invalid")
        start = _num(_req(s, "start_s", where), f"{where}.start_s", 0, MAX_TOTAL_S)
        dur = _num(_req(s, "duration_s", where), f"{where}.duration_s", MIN_SCENE_S, MAX_SCENE_S)
        if abs(start - cursor) > 0.01:
            raise SpecError(f"{where} is not contiguous with the previous scene")
        cursor += dur
        headline = s.get("headline")
        if headline is not None:
            headline = _text(headline, f"{where}.headline", 120)
        if stype in ("typography", "cta") and headline is None:
            raise SpecError(f"{where} ({stype}) requires a headline")
        asset = s.get("asset")
        if stype == "media":
            if asset not in assets or assets[asset]["kind"] not in ("image", "video"):
                raise SpecError(f"{where}.asset must reference an image or video asset")
        elif asset is not None:
            raise SpecError(f"{where}.asset is only allowed on media scenes")
        fb = s.get("fallback_on_error", True)
        if not isinstance(fb, bool):
            raise SpecError(f"{where}.fallback_on_error must be boolean")
        if stype == "media" and fb and headline is None:
            raise SpecError(f"{where} allows fallback but has no headline to fall back to")
        scenes.append({"id": sid, "type": stype, "start_s": start, "duration_s": dur,
                       "headline": headline, "asset": asset, "fallback_on_error": fb})
    total = cursor
    if total > MAX_TOTAL_S:
        raise SpecError("total duration exceeds 60s")
    if scenes[-1]["type"] != "cta" or sum(1 for s in scenes if s["type"] == "cta") != 1:
        raise SpecError("the last scene must be the single end-card CTA")

    # subtitles: must already be retimed to the measured audio
    sub = _req(spec, "subtitles", "spec")
    _only(sub, {"mode", "timing_basis", "cues"}, "subtitles")
    if sub.get("mode") != "burned_in":
        raise SpecError("subtitles.mode must be burned_in")
    if sub.get("timing_basis") != "measured_audio":
        raise SpecError("subtitle timing is not retimed to measured audio")
    cues_in = _req(sub, "cues", "subtitles")
    if not isinstance(cues_in, list) or not (1 <= len(cues_in) <= 200):
        raise SpecError("subtitles.cues must contain 1-200 cues")
    cues, prev_end = [], 0.0
    for i, c in enumerate(cues_in):
        where = f"subtitles.cues[{i}]"
        _only(c, {"start_s", "end_s", "text"}, where)
        st = _num(_req(c, "start_s", where), f"{where}.start_s", 0, MAX_TOTAL_S)
        en = _num(_req(c, "end_s", where), f"{where}.end_s", 0, MAX_TOTAL_S)
        if en - st < 0.2:
            raise SpecError(f"{where} is shorter than 0.2s")
        if st < prev_end - 0.01:
            raise SpecError(f"{where} overlaps the previous cue")
        if en > total + 0.05:
            raise SpecError(f"{where} ends after the video")
        prev_end = en
        cues.append({"start_s": st, "end_s": en, "text": _text(_req(c, "text", where), f"{where}.text", 160)})

    return {
        "request_id": request_id,
        "canvas": {"width": w, "height": h, "fps": fps},
        "safe_zone": safe,
        "audio": {"narration_asset": nar, "loudness_target_lufs": lufs, "true_peak_dbtp": tp},
        "branding": {"background_color": br["background_color"], "text_color": br["text_color"],
                     "accent_color": br["accent_color"], "logo_asset": logo},
        "assets": assets,
        "scenes": scenes,
        "subtitles": {"cues": cues},
        "total_duration_s": total,
    }


def validate_spec(spec: dict, request_id: str) -> dict:
    """Public entry point. Any structural surprise (wrong JSON types, unhashable values) is reported as
    invalid_spec - never as an opaque "unexpected" failure."""
    try:
        return _validate_spec(spec, request_id)
    except SpecError:
        raise
    except (TypeError, KeyError, AttributeError, ValueError, IndexError) as e:
        raise SpecError(f"spec is structurally invalid ({type(e).__name__})") from e
