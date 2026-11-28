"""Frame-exact scene timeline and the ASS subtitle/headline script (burned in one pass)."""
from __future__ import annotations

import os

FONT = os.environ.get("RENDER_FONT", "DejaVu Sans")


def scene_frames(scenes: list[dict], fps: int) -> list[int]:
    """Frames per scene (rounded once, so video length is an exact multiple of 1/fps)."""
    return [max(1, round(s["duration_s"] * fps)) for s in scenes]


def _ass_time(t: float) -> str:
    cs = int(round(t * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_color(hex_rgb: str) -> str:
    r, g, b = hex_rgb[1:3], hex_rgb[3:5], hex_rgb[5:7]
    return f"&H00{b}{g}{r}".upper()


def build_ass(spec: dict, fallback_scene_ids: set[str]) -> str:
    """ASS script: subtitles live inside the safe zone; headlines for typography/CTA/fallback scenes
    are centred, headlines on media scenes sit at the top of the safe zone."""
    W, H = spec["canvas"]["width"], spec["canvas"]["height"]
    sz, br = spec["safe_zone"], spec["branding"]
    sub_fs, head_fs = round(H * 0.034), round(H * 0.05)
    text, accent = _ass_color(br["text_color"]), _ass_color(br["accent_color"])
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 0",
        "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding",
        f"Style: Sub,{FONT},{sub_fs},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,4,0,2,"
        f"{sz['left']},{sz['right']},{sz['bottom']},1",
        f"Style: HeadCenter,{FONT},{head_fs},{text},&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,0,0,5,"
        f"{sz['left']},{sz['right']},0,1",
        f"Style: HeadTop,{FONT},{round(head_fs * 0.8)},{accent},&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,4,0,8,"
        f"{sz['left']},{sz['right']},{sz['top'] + round(H * 0.06)},1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for s in spec["scenes"]:
        if not s["headline"]:
            continue
        centred = s["type"] in ("typography", "cta") or s["id"] in fallback_scene_ids
        style = "HeadCenter" if centred else "HeadTop"
        end = s["start_s"] + s["duration_s"]
        lines.append(f"Dialogue: 1,{_ass_time(s['start_s'])},{_ass_time(end)},{style},,0,0,0,,{s['headline']}")
    for c in spec["subtitles"]["cues"]:
        lines.append(f"Dialogue: 2,{_ass_time(c['start_s'])},{_ass_time(c['end_s'])},Sub,,0,0,0,,{c['text']}")
    return "\n".join(lines) + "\n"
