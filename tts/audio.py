"""Audio processing and QC: PCM16 -> loudness-normalized mono MP3, then measured QC. Fixed argv lists, no shell."""
from __future__ import annotations

import json
import re
import subprocess
import wave

from .errors import TtsError

OUT_RATE = 48000          # consistent output sample rate (matches the renderer's final 48 kHz audio)
CHANNELS = 1
TARGET_LUFS = -16.0
TARGET_TP = -1.5          # true-peak ceiling; the QC gate is exactly this value
NORMALIZE_I = -15.6       # internal targets are calibrated on real Kokoro output so the FINAL mp3 measures -16.0 +/- 0.1 LUFS
NORMALIZE_TP = -1.7       # (ebur128 reads ~0.4 dB differently from loudnorm); final true peak measures about -2.0 dBTP
LEVELER = "acompressor=threshold=0.063:ratio=3:attack=5:release=120:makeup=2"  # gentle leveler: Kokoro peaks are 20+ dB above its loudness
LUFS_TOL = 1.0
MIN_DURATION_S, MAX_DURATION_S = 1.0, 60.0
SILENCE_DB, SILENCE_MIN_S = -45, 0.35
MAX_LEAD_S, MAX_TAIL_S, MAX_INNER_S = 1.2, 2.0, 2.0
BITRATE = "128k"


def _run(argv: list[str], timeout: int, reason: str) -> subprocess.CompletedProcess:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as e:
        raise TtsError(reason, f"{argv[0]} timed out") from e
    except FileNotFoundError as e:
        raise TtsError("not_configured", f"{argv[0]} is not installed") from e
    if p.returncode != 0:
        tail = (p.stderr or "").strip().splitlines()[-1:] or [""]
        raise TtsError(reason, f"{argv[0]} exited {p.returncode}: {tail[0][:160]}")
    return p


def write_wav(pcm: bytes, sample_rate: int, path: str):
    if not pcm or len(pcm) % 2:
        raise TtsError("audio_empty" if not pcm else "audio_invalid", "synthesis produced no usable samples")
    if not (8000 <= sample_rate <= 96000):
        raise TtsError("audio_invalid", "unsupported synthesis sample rate")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)


def _measure(path: str) -> dict:
    p = _run(["ffmpeg", "-nostdin", "-hide_banner", "-i", path, "-af",
              f"loudnorm=I={NORMALIZE_I}:TP={NORMALIZE_TP}:LRA=11:print_format=json", "-f", "null", "-"], 180, "audio_invalid")
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", p.stderr, re.S)
    if not m:
        raise TtsError("audio_invalid", "could not measure loudness")
    d = json.loads(m.group(0))
    if str(d.get("input_i", "")).strip() in ("-inf", "inf", "nan"):
        raise TtsError("audio_invalid", "audio is silent")
    return d


def normalize_to_mp3(wav_path: str, mp3_path: str):
    """Gentle leveler, then two-pass linear loudnorm (calibrated targets), mono, 48 kHz, MP3 (libmp3lame)."""
    pre = wav_path + ".lvl.wav"
    _run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", wav_path, "-af", LEVELER, pre], 180,
         "audio_invalid")
    d = _measure(pre)
    af = (f"loudnorm=I={NORMALIZE_I}:TP={NORMALIZE_TP}:LRA=11:measured_I={d['input_i']}:measured_TP={d['input_tp']}:"
          f"measured_LRA={d['input_lra']}:measured_thresh={d['input_thresh']}:offset={d['target_offset']}:linear=true")
    _run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", pre, "-af", af, "-ar", str(OUT_RATE),
          "-ac", str(CHANNELS), "-c:a", "libmp3lame", "-b:a", BITRATE, "-map_metadata", "-1", mp3_path], 180, "audio_invalid")


def probe(path: str) -> dict:
    p = _run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", path], 60, "audio_invalid")
    return json.loads(p.stdout or "{}")


def decoded_duration(path: str) -> float:
    p = _run(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-vn", "-f", "null", "-progress", "pipe:1", "-nostats", "-"],
             120, "audio_invalid")
    t = 0
    for line in p.stdout.splitlines():
        if line.startswith("out_time_us=") and line.split("=", 1)[1].strip().isdigit():
            t = int(line.split("=", 1)[1])
    return round(t / 1e6, 3)


def loudness(path: str) -> tuple[float, float]:
    p = _run(["ffmpeg", "-nostdin", "-hide_banner", "-i", path, "-vn", "-af", "ebur128=peak=true", "-f", "null", "-"], 180,
             "qc_failed")
    summ = p.stderr.split("Summary:")[-1]
    i = re.search(r"\bI:\s+(-?[\d.]+) LUFS", summ)
    pk = re.search(r"True peak:\s+Peak:\s+(-?[\d.]+) dBFS", summ)
    if not i or not pk:
        raise TtsError("qc_failed", "could not measure output loudness")
    return float(i.group(1)), float(pk.group(1))


def silences(path: str, duration: float) -> list[dict]:
    p = _run(["ffmpeg", "-nostdin", "-hide_banner", "-i", path, "-af", f"silencedetect=noise={SILENCE_DB}dB:d={SILENCE_MIN_S}",
              "-f", "null", "-"], 120, "qc_failed")
    out, start = [], None
    for line in p.stderr.splitlines():
        a = re.search(r"silence_start:\s*(-?[\d.]+)", line)
        b = re.search(r"silence_end:\s*(-?[\d.]+)", line)
        if a:
            start = max(0.0, float(a.group(1)))
        elif b and start is not None:
            out.append({"start_s": round(start, 3), "end_s": round(float(b.group(1)), 3)})
            start = None
    if start is not None:  # trailing silence runs to the end of the file
        out.append({"start_s": round(start, 3), "end_s": round(duration, 3)})
    return out


def run_qc(mp3_path: str) -> dict:
    """Measured QC of the FINAL mp3. Returns the machine-readable audio block; raises TtsError on any failed gate."""
    info = probe(mp3_path)
    au = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    if len(au) != 1 or any(s.get("codec_type") == "video" for s in info.get("streams", [])):
        raise TtsError("audio_invalid", "output must be a single audio stream")
    a = au[0]
    if (info.get("format", {}).get("format_name") or "") != "mp3" or a.get("codec_name") != "mp3":
        raise TtsError("audio_invalid", "output is not a plain mp3")
    sr, ch = int(a.get("sample_rate", 0)), int(a.get("channels", 0))
    if sr != OUT_RATE or ch != CHANNELS:
        raise TtsError("qc_failed", f"output must be {OUT_RATE} Hz mono")
    dur = decoded_duration(mp3_path)
    if dur < MIN_DURATION_S:
        raise TtsError("audio_empty" if dur <= 0 else "qc_failed", "audio is too short")
    if dur > MAX_DURATION_S:
        raise TtsError("audio_limit_exceeded", f"audio longer than {MAX_DURATION_S:.0f}s")
    lufs, tp = loudness(mp3_path)
    sil = silences(mp3_path, dur)
    lead = sil[0]["end_s"] if sil and sil[0]["start_s"] <= 0.05 else 0.0
    tail = dur - sil[-1]["start_s"] if sil and sil[-1]["end_s"] >= dur - 0.05 else 0.0
    inner = [s for s in sil if s["start_s"] > 0.05 and s["end_s"] < dur - 0.05]
    longest_inner = max((s["end_s"] - s["start_s"] for s in inner), default=0.0)
    block = {"duration_s": dur, "sample_rate": sr, "channels": ch, "integrated_lufs": lufs, "true_peak_dbtp": tp,
             "silence_detected": bool(sil), "leading_silence_s": round(lead, 3), "trailing_silence_s": round(tail, 3),
             "longest_inner_silence_s": round(longest_inner, 3), "silence_threshold_db": SILENCE_DB}
    if abs(lufs - TARGET_LUFS) > LUFS_TOL:
        raise TtsError("qc_failed", f"integrated loudness {lufs} LUFS is outside {TARGET_LUFS} +/- {LUFS_TOL}")
    if tp > TARGET_TP:
        raise TtsError("qc_failed", f"true peak {tp} dBTP is above the {TARGET_TP} dBTP ceiling (clipping risk)")
    if lead > MAX_LEAD_S or tail > MAX_TAIL_S or longest_inner > MAX_INNER_S:
        raise TtsError("qc_failed", "excessive silence (lead/tail/inner)")
    return block
