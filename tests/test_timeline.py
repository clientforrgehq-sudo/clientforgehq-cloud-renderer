from renderer.spec import validate_spec
from renderer.timeline import _ass_color, _ass_time, build_ass, scene_frames
from tests.conftest import REQ


def test_scene_frames_are_integral_and_sum_to_total(spec):
    n = validate_spec(spec, REQ)
    frames = scene_frames(n["scenes"], 24)
    assert frames == [48, 36, 36, 24] and sum(frames) / 24 == 6.0


def test_ass_time_and_color():
    assert _ass_time(0) == "0:00:00.00" and _ass_time(62.5) == "0:01:02.50" and _ass_time(3661.01) == "1:01:01.01"
    assert _ass_color("#F5A623") == "&H0023A6F5"  # ASS is BGR


def test_ass_subtitles_use_safe_zone_margins(spec):
    n = validate_spec(spec, REQ)
    ass = build_ass(n, set())
    sub_style = next(line for line in ass.splitlines() if line.startswith("Style: Sub,"))
    fields = sub_style.split(",")
    # Alignment=2 (bottom centre); MarginL, MarginR, MarginV come from safe_zone
    assert fields[18] == "2" and fields[19:22] == ["40", "60", "200"]
    assert ass.count("Dialogue: 2,") == 3  # all cues


def test_ass_headline_placement_and_fallback(spec):
    n = validate_spec(spec, REQ)
    ass = build_ass(n, {"s1"})
    heads = [line for line in ass.splitlines() if line.startswith("Dialogue: 1,")]
    assert len(heads) == 4
    assert ",HeadCenter,,0,0,0,,Hook line" in heads[0]      # fallback scene is centred
    assert ",HeadTop,,0,0,0,,Proof point" in heads[1]       # media scene headline sits top
    assert ",HeadCenter,,0,0,0,,Book a free audit" in heads[3]  # CTA is centred
