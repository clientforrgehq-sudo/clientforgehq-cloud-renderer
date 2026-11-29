"""ffprobe/ffmpeg helpers and media validation. All commands use fixed argv lists (no shell)."""
from __future__ import annotations

import json
import subprocess

from .errors import RenderError

MAX_IMG_PX = 4096
MIN_IMG_PX = 256
NARRATION_MIN_S, NARRATION_MAX_S = 1.0, 60.0
AUDIO_CODECS = {"mp3", "pcm_s16le", "pcm_s24le"}
IMAGE_FORMATS = {"image2", "png_pipe", "jpeg_pipe"}  # plain image files only (no playlists or other containers)
AUDIO_FORMATS = {"mp3", "wav"}
MAX_VIDEO_S = 120.0


def run(argv: list[str], timeout: int = 300, reason: str = "render_error", cwd: str | None = None) -> subprocess.CompletedProcess:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL, cwd=cwd)
    except subprocess.TimeoutExpired as e:
        raise RenderError(reason, f"{argv[0]} timed out") from e
    except FileNotFoundError as e:
        raise RenderError("not_configured", f"{argv[0]} is not installed") from e
    if p.returncode != 0:
        # stderr can name private files/text; keep only the tool name and last line for logs.
        tail = (p.stderr or "").strip().splitlines()[-1:] or [""]
        raise RenderError(reason, f"{argv[0]} exited {p.returncode}: {tail[0][:200]}")
    return p


def probe(path: str) -> dict:
    p = run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-show_format", "-show_streams",
             "-of", "json", path], timeout=60, reason="asset_invalid")
    return json.loads(p.stdout or "{}")


def _streams(info: dict, kind: str) -> list[dict]:
    return [s for s in info.get("streams", []) if s.get("codec_type") == kind]


def decoded_duration(path: str) -> float:
    """Exact decoded audio duration (gapless-aware); ignores container metadata."""
    p = run(["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-i", path, "-vn",
             "-f", "null", "-progress", "pipe:1", "-nostats", "-"], timeout=120, reason="narration_invalid")
    t = 0
    for line in p.stdout.splitlines():
        if line.startswith("out_time_us=") and line.split("=", 1)[1].strip().isdigit():
            t = int(line.split("=", 1)[1])
    return round(t / 1e6, 3)


def validate_image(path: str, mime: str) -> tuple[int, int]:
    info = probe(path)
    vs = _streams(info, "video")
    if len(vs) != 1:
        raise RenderError("asset_invalid", "image must have exactly one video stream")
    codec = vs[0].get("codec_name")
    if (info.get("format", {}).get("format_name") or "") not in IMAGE_FORMATS:
        raise RenderError("asset_invalid", "image container is not a plain jpeg/png file")
    if (mime == "image/jpeg" and codec != "mjpeg") or (mime == "image/png" and codec != "png"):
        raise RenderError("asset_invalid", "image content does not match its Drive mime type")
    w, h = int(vs[0].get("width", 0)), int(vs[0].get("height", 0))
    if not (MIN_IMG_PX <= w <= MAX_IMG_PX and MIN_IMG_PX <= h <= MAX_IMG_PX):
        raise RenderError("asset_invalid", "image dimensions out of range")
    return w, h


def validate_video(path: str) -> float:
    info = probe(path)
    vs = _streams(info, "video")
    if not vs:
        raise RenderError("asset_invalid", "video has no video stream")
    if "mp4" not in (info.get("format", {}).get("format_name") or ""):
        raise RenderError("asset_invalid", "video container is not mp4")
    w, h = int(vs[0].get("width", 0)), int(vs[0].get("height", 0))
    if not (MIN_IMG_PX <= w <= MAX_IMG_PX and MIN_IMG_PX <= h <= MAX_IMG_PX):
        raise RenderError("asset_invalid", "video dimensions out of range")
    try:
        dur = float(info["format"]["duration"])
    except (KeyError, ValueError, TypeError) as e:
        raise RenderError("asset_invalid", "video duration unknown") from e
    if not (0.5 <= dur <= MAX_VIDEO_S):
        raise RenderError("asset_invalid", "video duration out of range")
    return dur


def validate_narration(path: str, mime: str) -> float:
    """Validate the voiceover (mp3 or PCM WAV) and return its DECODED duration in seconds."""
    info = probe(path)
    a = _streams(info, "audio")
    if len(a) != 1 or _streams(info, "video"):
        raise RenderError("narration_invalid", "narration must be a single audio stream")
    codec = a[0].get("codec_name")
    if (info.get("format", {}).get("format_name") or "") not in AUDIO_FORMATS:
        raise RenderError("narration_invalid", "narration container must be plain mp3 or wav")
    if codec not in AUDIO_CODECS:
        raise RenderError("narration_invalid", "unsupported audio codec")
    is_mp3_mime = mime in ("audio/mpeg", "audio/mp3")
    if (is_mp3_mime and codec != "mp3") or (not is_mp3_mime and not codec.startswith("pcm_")):
        raise RenderError("narration_invalid", "audio content does not match its Drive mime type")
    if int(a[0].get("channels", 0)) not in (1, 2) or not (8000 <= int(a[0].get("sample_rate", 0)) <= 96000):
        raise RenderError("narration_invalid", "unsupported channel layout or sample rate")
    dur = decoded_duration(path)
    if not (NARRATION_MIN_S <= dur <= NARRATION_MAX_S):
        raise RenderError("narration_invalid", "narration duration out of range 1-60s")
    return dur
