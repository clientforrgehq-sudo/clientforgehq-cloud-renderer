"""Integration tests: real ffmpeg on synthetic media, fake Drive."""
import json
import subprocess

import pytest

from renderer.errors import RenderError
from renderer.pipeline import run_pipeline
from tests.conftest import FID, REQ, make_drive

JOB = "20260101T000000Z-1-1-" + REQ
FOLDER = "output_folder_id"


def go(tmp_path, files, spec):
    drive, work = make_drive(tmp_path, files, spec)
    out = tmp_path / "out"
    try:
        res = run_pipeline(drive, FID["spec"], REQ, JOB, work, FOLDER, str(out))
    finally:
        go.drive = drive
    return res, drive


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", path],
                       capture_output=True, text=True, check=True)
    return json.loads(r.stdout)


def write_mp4(drive, tmp_path):
    p = tmp_path / "result.mp4"
    p.write_bytes(drive.uploads[f"{REQ}.mp4"][2])
    return str(p)


def test_happy_path_wav_multiscene(tmp_path, files, spec):
    res, drive = go(tmp_path, files, spec)
    info = probe(write_mp4(drive, tmp_path))
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = next(s for s in info["streams"] if s["codec_type"] == "audio")
    assert (v["width"], v["height"], v["codec_name"], v["pix_fmt"]) == (720, 1280, "h264", "yuv420p")
    assert v["r_frame_rate"] == "24/1" and a["codec_name"] == "aac" and a["sample_rate"] == "48000"
    assert float(info["format"]["duration"]) == pytest.approx(6.0, abs=0.15)
    # uploaded into the private output folder; manifest first, MP4 last
    assert list(drive.uploads) == [f"{REQ}.manifest.json", f"{REQ}.mp4"]
    assert {u[1] for u in drive.uploads.values()} == {FOLDER}
    assert res["output_file_id"] == drive.uploads[f"{REQ}.mp4"][0]
    man = json.loads(drive.uploads[f"{REQ}.manifest.json"][2])
    assert man["fallback_scenes"] == {} and man["qc"]["subtitle_samples_checked"] == 3
    assert {p["asset"] for p in man["provenance"]} == {"nar", "logo", "img1", "vid1", "img2"}
    assert "Hook line" not in json.dumps(man)  # manifest never carries creative text


def test_happy_path_mp3_narration(tmp_path, files, spec, media):
    files[FID["nar"]] = (media["nar_mp3"], "audio/mpeg")
    res, drive = go(tmp_path, files, spec)
    assert res["output_file_id"] and f"{REQ}.mp4" in drive.uploads


def test_missing_media_falls_back_and_is_recorded(tmp_path, files, spec):
    del files[FID["img1"]]  # scene s1 media unavailable
    res, drive = go(tmp_path, files, spec)
    assert res["manifest"]["fallback_scenes"] == {"s1": "asset_unavailable"}
    info = probe(write_mp4(drive, tmp_path))
    assert float(info["format"]["duration"]) == pytest.approx(6.0, abs=0.15)


def test_corrupt_media_falls_back(tmp_path, files, spec, media):
    files[FID["vid1"]] = (media["img1"], "video/mp4")  # a jpeg claiming to be mp4
    res, _ = go(tmp_path, files, spec)
    assert res["manifest"]["fallback_scenes"] == {"s2": "asset_invalid"}


def test_no_fallback_when_scene_forbids_it(tmp_path, files, spec):
    spec["scenes"][0]["fallback_on_error"] = False
    del files[FID["img1"]]
    with pytest.raises(RenderError) as e:
        go(tmp_path, files, spec)
    assert e.value.reason == "asset_unavailable"


def test_license_failure_never_falls_back_and_fetches_nothing_else(tmp_path, files, spec):
    del spec["assets"]["vid1"]["license"]
    with pytest.raises(RenderError) as e:
        go(tmp_path, files, spec)
    assert e.value.reason == "license_blocked"
    assert go.drive.fetched == [FID["spec"]]  # failed before any asset was downloaded


def test_unapproved_spec_fetches_only_the_spec(tmp_path, files, spec):
    spec["approved_for_render"] = False
    with pytest.raises(RenderError) as e:
        go(tmp_path, files, spec)
    assert e.value.reason == "not_approved" and go.drive.fetched == [FID["spec"]]


def test_logo_is_mandatory(tmp_path, files, spec):
    del files[FID["logo"]]
    with pytest.raises(RenderError) as e:
        go(tmp_path, files, spec)
    assert e.value.reason == "asset_unavailable"


def test_silent_narration_rejected(tmp_path, files, spec, media):
    files[FID["nar"]] = (media["silent"], "audio/wav")
    with pytest.raises(RenderError) as e:
        go(tmp_path, files, spec)
    assert e.value.reason == "narration_invalid"


def test_narration_timeline_mismatch_rejected(tmp_path, files, spec, media):
    files[FID["nar"]] = (media["long_wav"], "audio/wav")  # 9s voiceover vs 6s timeline
    with pytest.raises(RenderError) as e:
        go(tmp_path, files, spec)
    assert e.value.reason == "sync_mismatch"


def test_narration_mime_must_match_content(tmp_path, files, spec, media):
    files[FID["nar"]] = (media["nar_wav"], "audio/mpeg")
    with pytest.raises(RenderError) as e:
        go(tmp_path, files, spec)
    assert e.value.reason == "narration_invalid"


def test_nothing_uploaded_when_qc_or_render_fails(tmp_path, files, spec, monkeypatch):
    import renderer.pipeline as P

    def boom(*a, **k):
        raise RenderError("qc_failed", "forced")
    monkeypatch.setattr(P, "run_qc", boom)
    with pytest.raises(RenderError):
        go(tmp_path, files, spec)
    assert go.drive.uploads == {}  # fail closed: no partial delivery


def test_subtitles_visible_and_logo_composited(tmp_path, files, spec):
    """Independent of QC: the final frame differs from the pre-burn video in subtitle zone and logo corner."""
    _, drive = go(tmp_path, files, spec)
    out = write_mp4(drive, tmp_path)

    def frame(path, t, crop):
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", str(t), "-i", path, "-frames:v", "1",
                            "-vf", f"crop={crop},format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True)
        return r.stdout
    joined = tmp_path / "work" / "joined.mp4"
    sub = "720:150:0:930"  # inside bottom safe zone (y 880..1080)
    a, b = frame(out, 1.3, sub), frame(str(joined), 1.3, sub)
    assert sum(abs(x - y) for x, y in zip(a, b)) / len(a) > 2
    logo = "120:120:540:130"  # top-right inside safe zone
    a, b = frame(out, 1.3, logo), frame(str(joined), 1.3, logo)
    assert sum(abs(x - y) for x, y in zip(a, b)) / len(a) > 10


def test_existing_output_is_reused_without_rendering(tmp_path, files, spec, monkeypatch):
    """A retried or duplicate dispatch of the same request must not render or upload a second time."""
    import renderer.pipeline as P
    drive, work = make_drive(tmp_path, files, spec)
    drive.uploads[f"{REQ}.mp4"] = ("existing_file_id_01", FOLDER, b"already rendered")
    monkeypatch.setattr(P, "render_video", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not render")))
    res = run_pipeline(drive, FID["spec"], REQ, JOB, work, FOLDER, str(tmp_path / "out"))
    assert res["output_file_id"] == "existing_file_id_01" and res["reused"] is True
    assert drive.fetched == [FID["spec"]]  # only the spec was downloaded
    assert drive.upload_log == []


def test_output_in_another_folder_is_not_reused(tmp_path, files, spec):
    drive, work = make_drive(tmp_path, files, spec)
    drive.uploads[f"{REQ}.mp4"] = ("other_file_id_0001", "some_other_folder", b"x")
    res = run_pipeline(drive, FID["spec"], REQ, JOB, work, FOLDER, str(tmp_path / "out"))
    assert res["output_file_id"] != "other_file_id_0001" and "reused" not in res
    assert drive.upload_log == [f"{REQ}.manifest.json", f"{REQ}.mp4"]


def test_unapproved_spec_is_not_reused_even_if_an_output_exists(tmp_path, files, spec):
    spec["approved_for_render"] = False
    drive, work = make_drive(tmp_path, files, spec)
    drive.uploads[f"{REQ}.mp4"] = ("existing_file_id_01", FOLDER, b"x")
    with pytest.raises(RenderError) as e:
        run_pipeline(drive, FID["spec"], REQ, JOB, work, FOLDER, str(tmp_path / "out"))
    assert e.value.reason == "not_approved"


def test_retry_after_partial_upload_does_not_duplicate_the_manifest(tmp_path, files, spec):
    drive, work = make_drive(tmp_path, files, spec)
    drive.uploads[f"{REQ}.manifest.json"] = ("manifest_file_id_1", FOLDER, b"{}")
    res = run_pipeline(drive, FID["spec"], REQ, JOB, work, FOLDER, str(tmp_path / "out"))
    assert drive.upload_log == [f"{REQ}.mp4"] and res["output_file_id"]


def test_duplicate_dispatch_of_the_same_request_renders_and_uploads_once(tmp_path, files, spec):
    """Run 1 renders; a duplicate run for the same request_id returns the SAME output without re-uploading."""
    drive, work = make_drive(tmp_path, files, spec)
    first = run_pipeline(drive, FID["spec"], REQ, JOB, work, FOLDER, str(tmp_path / "out"))
    uploads_after_first = list(drive.upload_log)
    second = run_pipeline(drive, FID["spec"], REQ, JOB + "-dup", work, FOLDER, str(tmp_path / "out2"))
    assert second["output_file_id"] == first["output_file_id"] and second["reused"] is True
    assert drive.upload_log == uploads_after_first == [f"{REQ}.manifest.json", f"{REQ}.mp4"]
