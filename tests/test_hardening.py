"""Regression tests for the hardening pass: strict ids, malformed-JSON handling, QC bounds, media containers."""
import subprocess

import pytest

from renderer import media as M
from renderer import qc
from renderer.errors import RenderError, SpecError
from renderer.spec import FILE_ID_RE, ID_RE, validate_spec
from tests.conftest import REQ


def _expect_spec_error(spec):
    with pytest.raises(SpecError) as e:
        validate_spec(spec, REQ)
    assert e.value.reason != "unexpected"
    return e.value


def test_id_regexes_reject_a_trailing_newline():
    assert ID_RE.match(REQ) and FILE_ID_RE.match("file_id_000000")
    assert not ID_RE.match(REQ + "\n")
    assert not FILE_ID_RE.match("file_id_000000\n")


def test_spec_rejects_trailing_newline_in_ids(spec):
    spec["assets"]["img1"]["file_id"] = "file_id_000000\n"
    assert "file_id" in str(_expect_spec_error(spec))


def test_spec_rejects_trailing_newline_in_scene_id(spec):
    spec["scenes"][0]["id"] = "s1\n"
    _expect_spec_error(spec)


@pytest.mark.parametrize("mutate", [
    lambda s: s["scenes"][0].__setitem__("asset", ["img1"]),
    lambda s: s["audio"].__setitem__("narration_asset", ["nar"]),
    lambda s: s["assets"]["img1"].__setitem__("license", ["cc0"]),
    lambda s: s["scenes"][0].__setitem__("type", {"x": 1}),
])
def test_wrong_typed_json_is_a_spec_error_not_unexpected(spec, mutate):
    mutate(spec)
    _expect_spec_error(spec)


@pytest.mark.parametrize("bottom", [0, 600])
def test_subtitle_zone_stays_inside_the_frame(bottom):
    y0, y1 = qc.subtitle_zone(1280, {"bottom": bottom})
    assert 0 <= y0 < y1 <= 1280


def test_frame_sampling_timeout_is_qc_failed_not_unexpected(monkeypatch):
    def boom(*a, **k):
        raise subprocess.TimeoutExpired("ffmpeg", 60)
    monkeypatch.setattr(subprocess, "run", boom)
    with pytest.raises(RenderError) as e:
        qc._gray_crop("x.mp4", 1.0, 720, 1280, 100, 200)
    assert e.value.reason == "qc_failed"


def _info(fmt, kind, codec, **extra):
    return {"format": {"format_name": fmt}, "streams": [{"codec_type": kind, "codec_name": codec, **extra}]}


def test_narration_in_a_non_plain_container_is_rejected(monkeypatch):
    monkeypatch.setattr(M, "probe", lambda p: _info("mpegts", "audio", "mp3", channels=2, sample_rate=44100))
    monkeypatch.setattr(M, "decoded_duration", lambda p: 5.0)
    with pytest.raises(RenderError) as e:
        M.validate_narration("x", "audio/mpeg")
    assert e.value.reason == "narration_invalid"


def test_plain_mp3_narration_is_accepted(monkeypatch):
    monkeypatch.setattr(M, "probe", lambda p: _info("mp3", "audio", "mp3", channels=2, sample_rate=44100))
    monkeypatch.setattr(M, "decoded_duration", lambda p: 5.0)
    assert M.validate_narration("x", "audio/mpeg") == 5.0


def test_image_in_a_non_plain_container_is_rejected(monkeypatch):
    monkeypatch.setattr(M, "probe", lambda p: _info("matroska,webm", "video", "mjpeg", width=800, height=800))
    with pytest.raises(RenderError) as e:
        M.validate_image("x", "image/jpeg")
    assert e.value.reason == "asset_invalid"


@pytest.mark.parametrize("fmt,codec,mime", [("png_pipe", "png", "image/png"), ("image2", "mjpeg", "image/jpeg"),
                                            ("jpeg_pipe", "mjpeg", "image/jpeg")])
def test_plain_images_are_accepted(monkeypatch, fmt, codec, mime):
    monkeypatch.setattr(M, "probe", lambda p: _info(fmt, "video", codec, width=800, height=600))
    assert M.validate_image("x", mime) == (800, 600)
