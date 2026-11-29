"""Reuse by request_id: an existing verified output is returned as-is, so a changed script needs a NEW request_id.

The worker cannot read outputs back from the private output folder (the shared Drive client reads the input folder only),
so it fails closed on bad specs but never silently re-renders, overwrites or compares an existing output.
"""
import hashlib
import json

import pytest

from tts import pipeline
from tts.errors import TtsError

from .tts_helpers import OUT_FOLDER, REQ, SCRIPT, SPEC_ID, factory_for, good_spec, run

NEW_SCRIPT = "A completely different approved script about website speed and local search rankings."
REQ2 = "cfhq-tts-test-0000000002"


def sha(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def second_dispatch(tmp_path, drive, spec_obj, factory):
    """Dispatch the same request_id again with a different spec stored in the same private input folder."""
    p = tmp_path / "spec2.json"
    p.write_text(json.dumps(spec_obj))
    drive.files[SPEC_ID] = (str(p), "application/json")
    work = tmp_path / "w2"
    work.mkdir(exist_ok=True)
    drive.work = str(work)
    return pipeline.run_pipeline(drive, SPEC_ID, REQ, "job-2", str(work), OUT_FOLDER, str(work / "o"), "m", engine_factory=factory)


def test_changed_script_with_same_request_id_reuses_the_first_output_without_synthesis(tmp_path):
    res1, drive, _ = run(tmp_path)
    mp3, manifest = drive.uploads[f"{REQ}.mp3"][2], drive.uploads[f"{REQ}.tts-qc.json"][2]
    f2 = factory_for()
    res2 = second_dispatch(tmp_path, drive, good_spec(script=NEW_SCRIPT), f2)
    assert res2["reused"] is True
    assert (res2["output_file_id"], res2["qc_manifest_file_id"]) == (res1["output_file_id"], res1["qc_manifest_file_id"])
    assert f2.state["calls"] == 0                                              # the model is never loaded
    assert drive.upload_log == [f"{REQ}.tts-qc.json", f"{REQ}.mp3"]            # nothing uploaded or overwritten
    assert drive.uploads[f"{REQ}.mp3"][2] == mp3 and drive.uploads[f"{REQ}.tts-qc.json"][2] == manifest


def test_reused_output_still_describes_the_first_script_only(tmp_path):
    _, drive, _ = run(tmp_path)
    second_dispatch(tmp_path, drive, good_spec(script=NEW_SCRIPT), factory_for())
    m = json.loads(drive.uploads[f"{REQ}.tts-qc.json"][2])
    assert m["script_sha256"] == sha(SCRIPT) and m["script_sha256"] != sha(NEW_SCRIPT)   # auditable: the manifest is not rewritten


@pytest.mark.parametrize("bad,reason", [(good_spec(script="TODO write this"), "script_invalid"),
                                        (good_spec(approved_for_tts=False, script=NEW_SCRIPT), "not_approved"),
                                        (good_spec(voice_profile="af_heart", script=NEW_SCRIPT), "voice_unsupported")])
def test_an_invalid_changed_spec_never_reuses_an_existing_output(tmp_path, bad, reason):
    _, drive, _ = run(tmp_path)
    with pytest.raises(TtsError) as e:
        second_dispatch(tmp_path, drive, bad, factory_for())
    assert e.value.reason == reason


def test_a_new_request_id_with_the_changed_script_synthesizes_a_new_output(tmp_path):
    run(tmp_path)                                         # the first request already has its output
    (tmp_path / "b").mkdir()
    f = factory_for()
    res, drive2, _ = run(tmp_path / "b", spec_obj=good_spec(request_id=REQ2, script=NEW_SCRIPT), factory=f, request_id=REQ2)
    assert not res.get("reused") and f.state["calls"] == 1
    assert drive2.upload_log == [f"{REQ2}.tts-qc.json", f"{REQ2}.mp3"]
    assert json.loads(drive2.uploads[f"{REQ2}.tts-qc.json"][2])["script_sha256"] == sha(NEW_SCRIPT)


def test_over_long_script_fails_before_the_model_loads_or_anything_uploads(tmp_path):
    long_script = " ".join(["abcdefgh"] * 98)            # inside the hard caps, estimated at ~58.7 s
    f = factory_for()
    with pytest.raises(TtsError) as e:
        run(tmp_path, spec_obj=good_spec(script=long_script), factory=f)
    assert e.value.reason == "script_invalid" and f.state["calls"] == 0
