import pytest

from renderer.errors import SpecError
from renderer.spec import validate_spec
from tests.conftest import REQ


def check(spec, reason=None, match=None):
    with pytest.raises(SpecError) as e:
        validate_spec(spec, REQ)
    if reason:
        assert e.value.reason == reason
    if match:
        assert match in str(e.value)


def test_valid_spec_normalises(spec):
    out = validate_spec(spec, REQ)
    assert out["total_duration_s"] == pytest.approx(6.0)
    assert out["canvas"] == {"width": 720, "height": 1280, "fps": 24}
    assert [s["id"] for s in out["scenes"]] == ["s1", "s2", "s3", "s4"]


def test_request_id_must_match(spec):
    with pytest.raises(SpecError):
        validate_spec(spec, "another_request_id_999")


def test_not_approved_fails_closed(spec):
    spec["approved_for_render"] = False
    check(spec, "not_approved")
    del spec["approved_for_render"]
    check(spec, "not_approved")


def test_unknown_keys_rejected(spec):
    spec["ffmpeg_args"] = ["-i", "x"]
    check(spec, match="unknown keys")


def test_brand_values_must_be_confirmed(spec):
    spec["branding"]["values_confirmed"] = False
    check(spec, match="not confirmed")


def test_placeholder_text_rejected(spec):
    spec["scenes"][2]["headline"] = "TBD headline"
    check(spec, match="placeholder")
    spec["scenes"][2]["headline"] = "Hello {{brand}}"
    check(spec)


@pytest.mark.parametrize("bad", ["a{b}", "back\\slash", "tab\there", "nul\x00"])
def test_forbidden_text_characters(spec, bad):
    spec["subtitles"]["cues"][0]["text"] = bad
    check(spec, match="forbidden")


@pytest.mark.parametrize("missing", ["license", "source"])
def test_missing_provenance_blocks(spec, missing):
    del spec["assets"]["img1"][missing]
    check(spec, "license_blocked")


def test_unapproved_license_blocks(spec):
    spec["assets"]["img1"]["license"] = "all-rights-reserved"
    check(spec, "license_blocked")


def test_cc_by_requires_attribution(spec):
    del spec["assets"]["img2"]["attribution"]
    check(spec, "license_blocked", "attribution")


def test_scenes_must_be_contiguous(spec):
    spec["scenes"][1]["start_s"] = 2.5
    check(spec, match="contiguous")


def test_last_scene_must_be_single_cta(spec):
    spec["scenes"][3]["type"] = "typography"
    check(spec, match="CTA")
    spec["scenes"][3]["type"] = "cta"
    spec["scenes"][2]["type"] = "cta"
    check(spec, match="CTA")


def test_media_scene_needs_valid_asset(spec):
    spec["scenes"][0]["asset"] = "nar"  # audio asset on a media scene
    check(spec, match="image or video")


def test_fallback_requires_headline(spec):
    del spec["scenes"][0]["headline"]
    check(spec, match="fallback")
    spec["scenes"][0]["fallback_on_error"] = False  # no fallback -> headline optional
    validate_spec(spec, REQ)


def test_subtitles_must_be_retimed_to_measured_audio(spec):
    spec["subtitles"]["timing_basis"] = "planned_estimate_not_retimed"
    check(spec, match="not retimed")


def test_overlapping_or_late_cues_rejected(spec):
    spec["subtitles"]["cues"][1]["start_s"] = 2.0
    check(spec, match="overlaps")
    spec["subtitles"]["cues"][1]["start_s"] = 2.6
    spec["subtitles"]["cues"][2]["end_s"] = 9.0
    check(spec, match="after the video")


def test_canvas_and_fps_allowlist(spec):
    spec["canvas"]["width"] = 1000
    check(spec, match="unsupported canvas")
    spec["canvas"]["width"] = 720
    spec["canvas"]["fps"] = 60
    check(spec, match="fps")


def test_narration_and_logo_asset_kinds(spec):
    spec["audio"]["narration_asset"] = "img1"
    check(spec, match="audio asset")
    spec["audio"]["narration_asset"] = "nar"
    spec["branding"]["logo_asset"] = "vid1"
    check(spec, match="image asset")


def test_bad_file_id_and_asset_id(spec):
    spec["assets"]["img1"]["file_id"] = "short"
    check(spec, match="file_id")


def test_total_duration_cap(spec):
    spec["scenes"][0]["duration_s"] = 30
    spec["scenes"][1]["start_s"] = 30
    spec["scenes"][1]["duration_s"] = 30
    spec["scenes"][2]["start_s"] = 60
    spec["scenes"][3]["start_s"] = 61.5
    check(spec)
