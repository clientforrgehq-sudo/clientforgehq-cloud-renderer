import json
import os

import pytest

from renderer.errors import RenderError
from tests.conftest import FakeDrive
from tts import audio, pipeline
from tts.errors import TtsError, from_render

from .tts_helpers import (OUT_FOLDER, REQ, SCRIPT, FakeEngine, factory_for, good_spec, make_drive, reason_of, run, silence, tone)


def fail_reason(tmp_path, **kw):
    with pytest.raises(TtsError) as e:
        run(tmp_path, **kw)
    return e.value.reason


# ---- success path ---------------------------------------------------------------------------------------------------
def test_success_uploads_manifest_then_mp3_and_reports_ids(tmp_path):
    res, drive, f = run(tmp_path)
    assert drive.upload_log == [f"{REQ}.tts-qc.json", f"{REQ}.mp3"]          # MP3 last: its presence implies QC passed
    assert res["output_file_id"] and res["qc_manifest_file_id"] and res["output_file_id"] != res["qc_manifest_file_id"]
    mp3 = drive.uploads[f"{REQ}.mp3"]
    assert mp3[1] == OUT_FOLDER and mp3[2][:3] in (b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2") and len(mp3[2]) > 1000
    assert f.state["calls"] == 1


def test_manifest_content_is_complete_and_free_of_script(tmp_path):
    res, drive, _ = run(tmp_path)
    m = json.loads(drive.uploads[f"{REQ}.tts-qc.json"][2])
    for k in ("request_id", "engine", "voice_profile", "voice", "timings_s", "audio", "qc_result", "failure_reason", "script_sha256"):
        assert k in m
    assert m["request_id"] == REQ and m["qc_result"] == "pass" and m["failure_reason"] is None
    assert m["engine"]["name"] == "kokoro-onnx" and m["engine"]["version"] == "0.6.1"
    assert m["voice"] == "af_heart" and m["voice_profile"] == "warm_professional"
    a = m["audio"]
    assert a["sample_rate"] == 48000 and a["channels"] == 1 and a["format"] == "mp3"
    assert abs(a["integrated_lufs"] + 16) <= 1.0 and a["true_peak_dbtp"] <= -1.5 and a["duration_s"] > 4.5
    assert {"generation_s", "model_download_s", "model_load_s", "total_s"} <= set(m["timings_s"])
    blob = json.dumps(m)
    assert SCRIPT not in blob and "ClientForgeHQ" not in blob and "Google" not in blob


def test_profile_selects_fixed_voice_and_speed(tmp_path):
    eng = FakeEngine()
    run(tmp_path, spec_obj=good_spec(voice_profile="natural_american"), engine=eng)
    assert eng.calls == [("af_nicole", 1.1, "en-us")]


def test_duplicate_dispatch_reuses_verified_output_without_synthesis(tmp_path):
    res, drive, f = run(tmp_path)
    from tts import pipeline as p
    work = tmp_path / "work2"; work.mkdir()
    f2 = factory_for()
    drive.work = str(work)
    res2 = p.run_pipeline(drive, "spec_file_id_0000", REQ, "job-2", str(work), OUT_FOLDER, str(work / "o"), "m", engine_factory=f2)
    assert res2["reused"] and res2["output_file_id"] == res["output_file_id"] and f2.state["calls"] == 0
    assert drive.upload_log.count(f"{REQ}.mp3") == 1


def test_reuse_without_manifest_is_not_success(tmp_path):
    res, drive, _ = run(tmp_path)
    del drive.uploads[f"{REQ}.tts-qc.json"]
    work = tmp_path / "w3"; work.mkdir(); drive.work = str(work)
    assert reason_of(pipeline.run_pipeline, drive, "spec_file_id_0000", REQ, "j", str(work), OUT_FOLDER, str(work / "o"), "m",
                     engine_factory=factory_for()) == "upload_failed"


# ---- spec failures stop before the model is touched ----------------------------------------------------------------
@pytest.mark.parametrize("spec,expected", [
    ({"nope": 1}, "invalid_spec"),
    ("not json at all", "invalid_spec"),
    (good_spec(approved_for_tts=False), "not_approved"),
    (good_spec(request_id="cfhq-tts-other-00000001"), "invalid_spec"),
    (good_spec(voice_profile="af_heart"), "voice_unsupported"),
    (good_spec(script="TODO"), "script_invalid"),
    (good_spec(output_format="wav"), "invalid_spec"),
])
def test_spec_failures_never_load_the_model_or_upload(tmp_path, spec, expected):
    f = factory_for()
    drive_holder = {}
    with pytest.raises(TtsError) as e:
        res, drive, f = run(tmp_path, spec_obj=spec, factory=f)
    assert e.value.reason == expected and f.state["calls"] == 0


def test_spec_with_wrong_drive_mime_is_rejected(tmp_path):
    class Strict(FakeDrive):
        def fetch(self, file_id, kind, base, max_bytes=None):
            raise RenderError("asset_invalid", "spec: unsupported Drive mime type")
    assert fail_reason(tmp_path, drive_cls=Strict) == "asset_invalid"


@pytest.mark.parametrize("rr,expected", [("auth_failed", "auth_failed"), ("asset_forbidden", "asset_forbidden"),
                                         ("asset_unavailable", "asset_unavailable"), ("drive_quota", "drive_quota"),
                                         ("render_error", "unexpected"), ("narration_invalid", "unexpected")])
def test_drive_errors_map_to_fixed_tts_reasons(rr, expected):
    assert from_render(RenderError(rr, "detail")).reason == expected


def test_input_folder_restriction_is_the_shared_client(tmp_path):
    from renderer.drive import Drive
    import inspect
    assert "asset_forbidden" in inspect.getsource(Drive.fetch) and "input folder" in inspect.getsource(Drive.fetch)


# ---- model / synthesis failures -----------------------------------------------------------------------------------
def test_model_load_failure(tmp_path):
    f = factory_for(error=TtsError("model_load_failed", "boom"))
    assert fail_reason(tmp_path, factory=f) == "model_load_failed"


def test_synthesis_failure_uploads_nothing(tmp_path):
    uploaded = []

    class Spy(FakeDrive):
        def upload(self, *a, **k):
            uploaded.append(a[1]); return super().upload(*a, **k)
    assert fail_reason(tmp_path, engine=FakeEngine(error=TtsError("synthesis_failed", "x")), drive_cls=Spy) == "synthesis_failed"
    assert uploaded == []


def test_empty_audio(tmp_path):
    assert fail_reason(tmp_path, engine=FakeEngine(pcm=b"")) == "audio_empty"


def test_malformed_audio_odd_byte_count(tmp_path):
    assert fail_reason(tmp_path, engine=FakeEngine(pcm=b"\x01\x02\x03")) == "audio_invalid"


def test_bad_sample_rate_rejected(tmp_path):
    assert fail_reason(tmp_path, engine=FakeEngine(sr=100)) == "audio_invalid"


def test_silent_audio_rejected(tmp_path):
    assert fail_reason(tmp_path, engine=FakeEngine(pcm=silence(5))) == "audio_invalid"


def test_too_short_audio_fails_qc(tmp_path):
    assert fail_reason(tmp_path, engine=FakeEngine(pcm=tone(0.4))) == "qc_failed"


def test_audio_over_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "MAX_DURATION_S", 3.0)
    assert fail_reason(tmp_path, engine=FakeEngine(pcm=tone(5))) == "audio_limit_exceeded"


# ---- QC gates ---------------------------------------------------------------------------------------------------
def test_qc_rejects_wrong_loudness(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "loudness", lambda p: (-22.0, -3.0))
    assert fail_reason(tmp_path) == "qc_failed"


def test_qc_rejects_true_peak_over_ceiling(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "loudness", lambda p: (-16.0, -1.0))
    assert fail_reason(tmp_path) == "qc_failed"


def test_qc_rejects_long_inner_silence(tmp_path):
    assert fail_reason(tmp_path, engine=FakeEngine(pcm=tone(1.5) + silence(3.0) + tone(1.5))) == "qc_failed"


def test_qc_rejects_long_leading_silence(tmp_path):
    assert fail_reason(tmp_path, engine=FakeEngine(pcm=silence(2.0) + tone(4.0))) == "qc_failed"


def test_qc_rejects_long_trailing_silence(tmp_path):
    assert fail_reason(tmp_path, engine=FakeEngine(pcm=tone(4.0) + silence(3.0))) == "qc_failed"


def test_qc_reports_silence_and_passes_short_pause(tmp_path):
    res, drive, _ = run(tmp_path, engine=FakeEngine(pcm=tone(2.0) + silence(0.8) + tone(2.0)))
    a = res["manifest"]["audio"]
    assert a["silence_detected"] and 0.5 < a["longest_inner_silence_s"] < 1.2 and a["leading_silence_s"] == 0


def test_qc_rejects_non_mp3_and_garbage(tmp_path):
    wav = tmp_path / "a.wav"; audio.write_wav(tone(2), 24000, str(wav))
    assert reason_of(audio.run_qc, str(wav)) == "audio_invalid"
    junk = tmp_path / "junk.mp3"; junk.write_bytes(os.urandom(4000))
    assert reason_of(audio.run_qc, str(junk)) == "audio_invalid"
    empty = tmp_path / "empty.mp3"; empty.write_bytes(b"")
    assert reason_of(audio.run_qc, str(empty)) == "audio_invalid"


def test_qc_failure_stops_before_any_upload(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "loudness", lambda p: (-30.0, -9.0))
    uploads = []

    class Spy(FakeDrive):
        def upload(self, *a, **k):
            uploads.append(a[1]); return super().upload(*a, **k)
    assert fail_reason(tmp_path, drive_cls=Spy) == "qc_failed" and uploads == []


# ---- Drive upload failures --------------------------------------------------------------------------------------
class FailOn(FakeDrive):
    target = ""

    def upload(self, path, name, mime, folder_id):
        if name.endswith(self.target):
            raise RenderError("upload_failed", "uploaded file failed verification (name/parent/size/md5)")
        return super().upload(path, name, mime, folder_id)


def test_mp3_upload_failure_is_a_failure(tmp_path):
    class D(FailOn): target = ".mp3"
    assert fail_reason(tmp_path, drive_cls=D) == "upload_failed"


def test_manifest_upload_failure_means_mp3_is_never_uploaded(tmp_path):
    class D(FailOn): target = ".tts-qc.json"
    uploaded = []
    orig = D.upload

    def spy(self, path, name, mime, folder):
        uploaded.append(name); return orig(self, path, name, mime, folder)
    D.upload = spy
    assert fail_reason(tmp_path, drive_cls=D) == "upload_failed"
    assert not any(n.endswith(".mp3") for n in uploaded)


@pytest.mark.parametrize("code,expected", [("auth_failed", "auth_failed"), ("drive_quota", "drive_quota")])
def test_upload_auth_and_quota_failures(tmp_path, code, expected):
    class D(FakeDrive):
        def upload(self, *a, **k): raise RenderError(code, "x")
    assert fail_reason(tmp_path, drive_cls=D) == expected


def test_lookup_failure_is_reported(tmp_path):
    class D(FakeDrive):
        def find_output(self, *a): raise RenderError("upload_failed", "lookup: HTTP 500")
    assert fail_reason(tmp_path, drive_cls=D) == "upload_failed"
