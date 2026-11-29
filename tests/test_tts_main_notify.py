import json
import urllib.error

import pytest

from renderer import notify as render_notify
from tts import main as tmain, notify as tnotify, pipeline
from tts.errors import TtsError

from .tts_helpers import REQ, SCRIPT, SPEC_ID, FakeEngine, factory_for, good_spec, make_drive

SECRETS = {"GDRIVE_CLIENT_ID": "cid-0123456789", "GDRIVE_CLIENT_SECRET": "SECRET-client-0123456789",
           "GDRIVE_REFRESH_TOKEN": "SECRET-refresh-0123456789"}


def env(tmp_path, **over):
    e = {"REQUEST_ID": REQ, "SPEC_FILE_ID": SPEC_ID, **SECRETS, "GDRIVE_OUTPUT_FOLDER_ID": "output_folder_0000",
         "GDRIVE_INPUT_FOLDER_ID": "input_folder_00000", "GITHUB_RUN_ID": "77", "GITHUB_RUN_ATTEMPT": "1",
         "GITHUB_OUTPUT": str(tmp_path / "gh_output"), "RUNNER_TEMP": str(tmp_path)}
    e.update(over)
    return e


def outputs(tmp_path):
    p = tmp_path / "gh_output"
    return dict(l.split("=", 1) for l in p.read_text().splitlines()) if p.exists() else {}


def fake_drive_cls(tmp_path, spec=None):
    holder = {}

    def cls(cid, sec, rt, work, input_folder_id=None):
        d, _ = make_drive(tmp_path, good_spec() if spec is None else spec)
        d.work = work
        holder["d"] = d
        return d
    cls.holder = holder
    return cls


def runner(engine=None, error=None):
    def run(drive, spec_id, rid, job, work, folder, outdir, model_dir):
        return pipeline.run_pipeline(drive, spec_id, rid, job, work, folder, outdir, model_dir,
                                     engine_factory=factory_for(engine, error))
    return run


# ---- main ------------------------------------------------------------------------------------------------------
def test_main_success_emits_verified_ids_and_prints_no_script(tmp_path, capsys):
    cls = fake_drive_cls(tmp_path)
    assert tmain.main(env(tmp_path), drive_cls=cls, run=runner()) == 0
    o = outputs(tmp_path)
    assert o["reason"] == "ok" and o["output_file_id"].startswith("up_") and o["qc_manifest_file_id"].startswith("up_")
    out = capsys.readouterr()
    assert SCRIPT not in out.out + out.err and "SECRET" not in out.out + out.err and "TTS ok" in out.out


def test_main_failure_reports_reason_and_no_ids(tmp_path, capsys):
    cls = fake_drive_cls(tmp_path, good_spec(approved_for_tts=False))
    assert tmain.main(env(tmp_path), drive_cls=cls, run=runner()) == 1
    assert outputs(tmp_path) == {"reason": "not_approved", "output_file_id": "", "qc_manifest_file_id": ""}


@pytest.mark.parametrize("override,reason", [
    ({"GITHUB_RUN_ATTEMPT": "2"}, "rerun_rejected"),
    ({"REQUEST_ID": "short"}, "invalid_spec"), ({"REQUEST_ID": REQ + "\n"}, "invalid_spec"),
    ({"SPEC_FILE_ID": "../x"}, "not_configured"),
    ({"GDRIVE_CLIENT_ID": ""}, "not_configured"), ({"GDRIVE_CLIENT_SECRET": ""}, "not_configured"),
    ({"GDRIVE_REFRESH_TOKEN": "short"}, "not_configured"),
    ({"GDRIVE_OUTPUT_FOLDER_ID": ""}, "not_configured"), ({"GDRIVE_INPUT_FOLDER_ID": ""}, "not_configured"),
    ({"GDRIVE_INPUT_FOLDER_ID": "output_folder_0000"}, "not_configured"),
])
def test_main_configuration_failures(tmp_path, override, reason):
    assert tmain.main(env(tmp_path, **override), drive_cls=fake_drive_cls(tmp_path), run=runner()) == 1
    assert outputs(tmp_path)["reason"] == reason and outputs(tmp_path)["output_file_id"] == ""


def test_main_maps_unexpected_errors_to_fixed_reason(tmp_path, capsys):
    def boom(*a, **k): raise ValueError("secret script text")
    assert tmain.main(env(tmp_path), drive_cls=fake_drive_cls(tmp_path), run=boom) == 1
    assert outputs(tmp_path)["reason"] == "unexpected" and "secret" not in capsys.readouterr().err


def test_main_never_succeeds_without_both_ids(tmp_path):
    assert tmain.main(env(tmp_path), drive_cls=fake_drive_cls(tmp_path),
                      run=lambda *a, **k: {"output_file_id": "x" * 12, "qc_manifest_file_id": ""}) == 1
    assert outputs(tmp_path)["reason"] == "upload_failed" and outputs(tmp_path)["output_file_id"] == ""


def test_main_model_and_synthesis_failures(tmp_path):
    assert tmain.main(env(tmp_path), drive_cls=fake_drive_cls(tmp_path), run=runner(error=TtsError("model_load_failed", "x"))) == 1
    assert outputs(tmp_path)["reason"] == "model_load_failed"


def test_workdir_is_removed_after_run(tmp_path):
    import glob
    tmain.main(env(tmp_path), drive_cls=fake_drive_cls(tmp_path), run=runner())
    assert glob.glob(str(tmp_path / "tts.*")) == []


# ---- callback payload ------------------------------------------------------------------------------------------
E2 = {"TTS_RESULT": "success", "REASON": "ok", "OUTPUT_FILE_ID": "mp3_file_id_000", "QC_MANIFEST_FILE_ID": "qc_file_id_0000",
      "REQUEST_ID": REQ, "GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "1"}
FIELDS = {"request_id", "run_id", "run_attempt", "conclusion", "reason", "output_file_id", "qc_manifest_file_id"}


def test_payload_has_exactly_the_agreed_fields():
    p = tnotify.build_payload(E2)
    assert set(p) == FIELDS
    assert p == {"request_id": REQ, "run_id": 42, "run_attempt": 1, "conclusion": "success", "reason": "ok",
                 "output_file_id": "mp3_file_id_000", "qc_manifest_file_id": "qc_file_id_0000"}


def test_failure_payload_carries_no_ids():
    p = tnotify.build_payload({**E2, "TTS_RESULT": "failure", "REASON": "qc_failed"})
    assert p["conclusion"] == "failure" and p["reason"] == "qc_failed" and p["output_file_id"] == "" and p["qc_manifest_file_id"] == ""


@pytest.mark.parametrize("drop", ["OUTPUT_FILE_ID", "QC_MANIFEST_FILE_ID"])
def test_success_without_both_verified_ids_is_downgraded(drop):
    p = tnotify.build_payload({**E2, drop: ""})
    assert p["conclusion"] == "failure" and p["reason"] == "unexpected" and p["output_file_id"] == ""


def test_success_with_non_ok_reason_is_downgraded():
    assert tnotify.build_payload({**E2, "REASON": "qc_failed"})["conclusion"] == "failure"


def test_skipped_cancelled_and_unknown_reason():
    assert tnotify.build_payload({**E2, "TTS_RESULT": "skipped", "REASON": "", "OUTPUT_FILE_ID": "", "QC_MANIFEST_FILE_ID": "",
                                  "GITHUB_RUN_ATTEMPT": "2"})["reason"] == "rerun_rejected"
    assert tnotify.build_payload({**E2, "TTS_RESULT": "cancelled", "REASON": ""})["reason"] == "cancelled"
    assert tnotify.build_payload({**E2, "TTS_RESULT": "failure", "REASON": "<script>"})["reason"] == "unexpected"
    assert tnotify.build_payload({**E2, "TTS_RESULT": "failure", "REASON": "render_error"})["reason"] == "unexpected"


@pytest.mark.parametrize("bad", [{"TTS_RESULT": "weird"}, {"REQUEST_ID": "x"}, {"OUTPUT_FILE_ID": "bad id!"},
                                 {"QC_MANIFEST_FILE_ID": "../etc"}, {"REQUEST_ID": REQ + "\n"}])
def test_invalid_inputs_are_rejected(bad):
    with pytest.raises(ValueError):
        tnotify.build_payload({**E2, **bad})


def test_payload_never_contains_script_or_secrets():
    blob = json.dumps(tnotify.build_payload({**E2, "N8N_TTS_CALLBACK_TOKEN": "tok" * 10}))
    assert "tok" not in blob and "script" not in blob.lower()


def test_main_fails_visibly_without_callback_secrets(capsys):
    assert tnotify.main({**E2}) == 1 and "not configured" in capsys.readouterr().err
    assert tnotify.main({**E2, "N8N_TTS_CALLBACK_URL": "https://n8n.example/hook", "N8N_TTS_CALLBACK_TOKEN": "short"}) == 1


def test_main_posts_payload_once_and_reports_delivery(capsys):
    sent = []
    e = {**E2, "N8N_TTS_CALLBACK_URL": "https://n8n.example/hook", "N8N_TTS_CALLBACK_TOKEN": "t" * 24}
    assert tnotify.main(e, poster=lambda url, tok, payload: sent.append((url, tok, payload))) == 0
    assert len(sent) == 1 and sent[0][2]["conclusion"] == "success" and "Callback delivered" in capsys.readouterr().out


def test_main_returns_1_when_delivery_fails():
    def boom(*a): raise RuntimeError("callback delivery failed (500)")
    e = {**E2, "N8N_TTS_CALLBACK_URL": "https://n8n.example/hook", "N8N_TTS_CALLBACK_TOKEN": "t" * 24}
    assert tnotify.main(e, poster=boom) == 1


class Resp:
    def __init__(self, status): self.status = status
    def __enter__(self): return self
    def __exit__(self, *a): pass


class Opener:
    def __init__(self, seq): self.seq, self.reqs = list(seq), []

    def open(self, req, timeout=0):
        self.reqs.append(req)
        s = self.seq.pop(0)
        if isinstance(s, Exception):
            raise s
        return Resp(s)


def test_shared_post_keeps_the_idempotency_convention_and_retries():
    op = Opener([urllib.error.URLError("net"), 200])
    status = render_notify.post("https://n8n.example/hook", "t" * 24, tnotify.build_payload(E2), opener=op, sleep=lambda s: None)
    assert status == 200 and len(op.reqs) == 2
    keys = {r.get_header("X-cfhq-idempotency-key") for r in op.reqs}
    assert keys == {f"{REQ}:42:1"} and op.reqs[0].get_header("X-cfhq-token") == "t" * 24
    assert json.loads(op.reqs[0].data)["qc_manifest_file_id"] == "qc_file_id_0000"
