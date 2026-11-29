"""FFmpeg orchestration: per-scene clips -> concat -> one final pass (subtitles, logo, loudness).

Every ffmpeg call is a fixed argv list. Spec values reach ffmpeg only after validation, and
free text (headlines, subtitles) reaches ffmpeg only through the ASS file, never through argv.
"""
from __future__ import annotations

import json
import os
import re

from .errors import RenderError
from .media import run
from .timeline import build_ass, scene_frames

ENC = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]


def _fit(w, h, fps):
    return f"fps={fps},scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,format=yuv420p"


def _clip(argv_in: list[str], vf: str | None, frames: int, fps: int, out: str):
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file", *argv_in]
    if vf:
        cmd += ["-vf", vf]
    cmd += ["-an", "-r", str(fps), "-frames:v", str(frames), *ENC, "-y", out]
    run(cmd, timeout=300)


def render_scene_clip(scene: dict, media_path: str | None, kind: str | None, spec: dict, frames: int, out: str):
    w, h, fps = spec["canvas"]["width"], spec["canvas"]["height"], spec["canvas"]["fps"]
    dur = f"{frames / fps:.6f}"
    if media_path and kind == "image":
        _clip(["-loop", "1", "-framerate", str(fps), "-t", dur, "-i", media_path], _fit(w, h, fps), frames, fps, out)
    elif media_path and kind == "video":
        _clip(["-stream_loop", "-1", "-t", dur, "-i", media_path], _fit(w, h, fps), frames, fps, out)
    else:  # typography / CTA / fallback: brand background (text is added in the final ASS pass)
        colour = "0x" + spec["branding"]["background_color"][1:]
        _clip(["-f", "lavfi", "-i", f"color=c={colour}:s={w}x{h}:r={fps}:d={dur}"], None, frames, fps, out)


def concat_clips(clips: list[str], workdir: str, out: str):
    lst = os.path.join(workdir, "clips.txt")
    with open(lst, "w") as f:
        for c in clips:
            f.write(f"file '{os.path.basename(c)}'\n")  # basenames only, inside workdir
    run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
         "-i", os.path.basename(lst), "-c", "copy", "-y", os.path.basename(out)], timeout=120, cwd=workdir)


def measure_loudness(audio_path: str, lufs: float, tp: float) -> dict:
    p = run(["ffmpeg", "-nostdin", "-hide_banner", "-protocol_whitelist", "file", "-i", audio_path, "-af",
             f"loudnorm=I={lufs}:TP={tp}:LRA=11:print_format=json", "-f", "null", "-"], timeout=120,
            reason="narration_invalid")
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", p.stderr, re.S)
    if not m:
        raise RenderError("narration_invalid", "could not measure narration loudness")
    d = json.loads(m.group(0))
    if str(d.get("input_i", "")).strip() in ("-inf", "inf", "nan"):
        raise RenderError("narration_invalid", "narration is silent")
    return d


def final_pass(video: str, narration: str, logo: str, spec: dict, fallback_ids: set[str], dur: float,
               workdir: str, out: str) -> None:
    w, h, fps = spec["canvas"]["width"], spec["canvas"]["height"], spec["canvas"]["fps"]
    sz, au = spec["safe_zone"], spec["audio"]
    with open(os.path.join(workdir, "subs.ass"), "w", encoding="utf-8") as f:
        f.write(build_ass(spec, fallback_ids))
    m = measure_loudness(narration, au["loudness_target_lufs"], au["true_peak_dbtp"])
    ln = (f"loudnorm=I={au['loudness_target_lufs']}:TP={au['true_peak_dbtp']}:LRA=11:"
          f"measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}:"
          f"measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true")
    logo_w = round(w * 0.16)
    fc = (f"[0:v]tpad=stop_mode=clone:stop_duration=1,ass=filename=subs.ass[v1];"
          f"[2:v]scale={logo_w}:-1,format=rgba[lg];"
          f"[v1][lg]overlay=x=W-w-{sz['right']}:y={sz['top']}:shortest=1,format=yuv420p[v];"
          f"[1:a]aresample=48000,{ln},aformat=sample_rates=48000:channel_layouts=stereo,apad[a]")
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file",
           "-i", os.path.basename(video), "-i", narration, "-loop", "1", "-framerate", str(fps), "-i", logo,
           "-filter_complex", fc, "-map", "[v]", "-map", "[a]", "-t", f"{dur:.3f}", "-r", str(fps), *ENC,
           "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", "-y", out]
    run(cmd, timeout=600, cwd=workdir)  # cwd=workdir so ass=filename=subs.ass needs no path escaping


def render_video(spec: dict, narration: str, narration_dur: float, logo: str,
                 scene_media: dict[str, tuple[str, str]], workdir: str, out: str) -> dict:
    """scene_media: scene_id -> (path, kind) for scenes whose media validated. Others fall back.
    Returns {'fallbacks': [...], 'video': path}."""
    fps = spec["canvas"]["fps"]
    frames = scene_frames(spec["scenes"], fps)
    clips, fallbacks = [], []
    for i, (s, n) in enumerate(zip(spec["scenes"], frames)):
        media = scene_media.get(s["id"])
        if s["type"] == "media" and media is None:
            fallbacks.append(s["id"])
        clip = os.path.join(workdir, f"clip{i:02d}.mp4")
        render_scene_clip(s, media[0] if media else None, media[1] if media else None, spec, n, clip)
        clips.append(clip)
    joined = os.path.join(workdir, "joined.mp4")
    concat_clips(clips, workdir, joined)
    final_pass(joined, narration, logo, spec, set(fallbacks), narration_dur, workdir, out)
    return {"fallbacks": fallbacks, "video": joined, "video_s": sum(frames) / fps}
