"""Final rendered-media QC. Any failed check raises qc_failed (fail closed)."""
from __future__ import annotations

import re
import subprocess

from .errors import RenderError
from .media import decoded_duration, probe, run

LUFS_TOL = 2.0
TP_MARGIN = 0.5   # true peak may exceed target by at most this
DUR_TOL = 0.15
AUDIO_TOL = 0.12
SUB_DIFF_MIN = 2.0  # mean abs pixel difference (0-255) required in the subtitle zone


def _fail(msg):
    raise RenderError("qc_failed", msg)


def _loudness(path: str) -> tuple[float, float]:
    p = run(["ffmpeg", "-nostdin", "-hide_banner", "-protocol_whitelist", "file", "-i", path, "-vn",
             "-af", "ebur128=peak=true", "-f", "null", "-"], timeout=180, reason="qc_failed")
    summ = p.stderr.split("Summary:")[-1]
    i = re.search(r"\bI:\s+(-?[\d.]+) LUFS", summ)
    pk = re.search(r"True peak:\s+Peak:\s+(-?[\d.]+) dBFS", summ)
    if not i or not pk:
        _fail("could not measure output loudness")
    return float(i.group(1)), float(pk.group(1))


def _gray_crop_raw(path: str, t: float, w: int, h: int, y0: int, y1: int) -> bytes:
    import subprocess
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-ss", f"{t:.3f}",
                        "-i", path, "-frames:v", "1", "-vf", f"crop={w}:{y1 - y0}:0:{y0},format=gray",
                        "-f", "rawvideo", "-"], capture_output=True, timeout=60, check=False)
    if r.returncode != 0 or not r.stdout:
        _fail("could not sample a frame")
    return r.stdout


def _gray_crop(path: str, t: float, w: int, h: int, y0: int, y1: int) -> bytes:
    try:
        return _gray_crop_raw(path, t, w, h, y0, y1)
    except subprocess.TimeoutExpired:
        _fail("frame sampling timed out")


def subtitle_zone(h: int, sz: dict) -> tuple[int, int]:
    """Pixel rows [y0, y1) that must hold the burned-in subtitles; always inside the frame (safe_zone.bottom may be 0)."""
    y1 = min(h, h - sz["bottom"] + round(h * 0.01))
    y0 = max(0, min(y1 - 2, h - sz["bottom"] - round(h * 0.12)))
    return y0, y1


def run_qc(out: str, pre_burn: str, spec: dict, narration_dur: float) -> dict:
    cv = spec["canvas"]
    w, h, fps = cv["width"], cv["height"], cv["fps"]
    info = probe(out)
    vs = [s for s in info["streams"] if s["codec_type"] == "video"]
    au = [s for s in info["streams"] if s["codec_type"] == "audio"]
    if len(vs) != 1 or len(au) != 1:
        _fail("output must have exactly one video and one audio stream")
    v, a = vs[0], au[0]
    if (v.get("codec_name"), v.get("pix_fmt")) != ("h264", "yuv420p"):
        _fail("video must be H.264 yuv420p")
    if (int(v["width"]), int(v["height"])) != (w, h):
        _fail("output dimensions mismatch")
    num, den = (v.get("r_frame_rate") or "0/1").split("/")
    if abs(int(num) / max(int(den), 1) - fps) > 0.01:
        _fail("output frame rate mismatch")
    if a.get("codec_name") != "aac" or int(a.get("sample_rate", 0)) != 48000:
        _fail("audio must be AAC 48 kHz")
    if abs(float(info["format"]["duration"]) - narration_dur) > DUR_TOL:
        _fail("video length does not match the voiceover")
    out_a = decoded_duration(out)
    if abs(out_a - narration_dur) > AUDIO_TOL:
        _fail("output audio length differs from the voiceover (truncated or silent tail)")
    lufs, tp = _loudness(out)
    target, tpt = spec["audio"]["loudness_target_lufs"], spec["audio"]["true_peak_dbtp"]
    if abs(lufs - target) > LUFS_TOL:
        _fail(f"integrated loudness {lufs} LUFS is outside target {target} +/- {LUFS_TOL}")
    if tp > tpt + TP_MARGIN:
        _fail(f"true peak {tp} dBTP exceeds {tpt} dBTP")
    # subtitles are really burned in, inside the safe zone
    sz = spec["safe_zone"]
    y0, y1 = subtitle_zone(h, sz)
    cues = spec["subtitles"]["cues"]
    picks = {0, len(cues) // 2, len(cues) - 1}
    for idx in sorted(picks):
        c = cues[idx]
        t = min((c["start_s"] + c["end_s"]) / 2, narration_dur - 0.05)
        a_px, b_px = _gray_crop(out, t, w, h, y0, y1), _gray_crop(pre_burn, min(t, spec["total_duration_s"] - 0.05), w, h, y0, y1)
        n = min(len(a_px), len(b_px))
        diff = sum(abs(x - y) for x, y in zip(a_px[:n], b_px[:n])) / max(n, 1)
        if diff < SUB_DIFF_MIN:
            _fail(f"subtitle cue {idx} is not visible in the subtitle zone")
    return {"video_codec": "h264", "audio_codec": "aac", "width": w, "height": h, "fps": fps,
            "duration_s": float(info["format"]["duration"]), "integrated_lufs": lufs, "true_peak_dbtp": tp,
            "subtitle_samples_checked": len(picks)}
