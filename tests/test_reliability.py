"""Failure and cancellation scenarios: no accepted request may be silently lost or left half-published."""
import pytest

from renderer import notify
from renderer.errors import REASONS, RenderError
from renderer.pipeline import run_pipeline
from tests.conftest import REQ
from tests.test_pipeline import FID, FOLDER, JOB, make_drive
from tests.test_workflows import W, load

MANIFEST, MP4 = f"{REQ}.manifest.json", f"{REQ}.mp4"


def _run(drive, work, tmp_path, tag, job=JOB):
    return run_pipeline(drive, FID["spec"], REQ, job, work, FOLDER, str(tmp_path / tag))


def test_run_cancelled_during_mp4_upload_is_completed_by_a_retry_without_duplicates(tmp_path, files, spec):
    drive, work = make_drive(tmp_path, files, spec)
    real = drive.upload

    def dies_on_mp4(path, name, mime, folder_id):
        if name.endswith(".mp4"):
            raise RenderError("upload_failed", "simulated cancellation during the MP4 upload")
        return real(path, name, mime, folder_id)

    drive.upload = dies_on_mp4
    with pytest.raises(RenderError) as e:
        _run(drive, work, tmp_path, "out1")
    assert e.value.reason == "upload_failed"
    assert MP4 not in drive.uploads and MANIFEST in drive.uploads  # no half-published video

    drive.upload = real
    res = _run(drive, work, tmp_path, "out2", JOB + "-retry")
    assert res["output_file_id"] and "reused" not in res
    assert drive.upload_log == [MANIFEST, MP4]  # the manifest was never uploaded twice


def test_failed_manifest_upload_means_no_video_is_ever_published(tmp_path, files, spec):
    drive, work = make_drive(tmp_path, files, spec)
    real = drive.upload

    def dies_on_manifest(path, name, mime, folder_id):
        if name.endswith(".manifest.json"):
            raise RenderError("upload_failed", "simulated failure")
        return real(path, name, mime, folder_id)

    drive.upload = dies_on_manifest
    with pytest.raises(RenderError):
        _run(drive, work, tmp_path, "out1")
    assert drive.uploads == {}  # the MP4 is only uploaded after the manifest

    drive.upload = real
    assert _run(drive, work, tmp_path, "out2", JOB + "-retry")["output_file_id"]


def test_first_run_failure_publishes_nothing_and_does_not_block_a_retry(tmp_path, files, spec):
    drive, work = make_drive(tmp_path, files, spec)
    real = drive.fetch

    def asset_gone(*a, **k):
        file_id = a[0] if a else k.get("file_id")
        if file_id != FID["spec"]:
            raise RenderError("asset_unavailable", "simulated missing asset")
        return real(*a, **k)

    drive.fetch = asset_gone
    with pytest.raises(RenderError) as e:
        _run(drive, work, tmp_path, "out1")
    assert e.value.reason == "asset_unavailable"
    assert drive.uploads == {} and drive.upload_log == []  # nothing a later run could mistake for a result

    drive.fetch = real
    res = _run(drive, work, tmp_path, "out2", JOB + "-retry")
    assert res["output_file_id"] and "reused" not in res  # a failed first run is re-rendered, not "reused"


def test_second_run_after_first_run_success_reuses_instead_of_re_rendering(tmp_path, files, spec):
    drive, work = make_drive(tmp_path, files, spec)
    first = _run(drive, work, tmp_path, "out1")
    second = _run(drive, work, tmp_path, "out2", JOB + "-dup")
    assert second["output_file_id"] == first["output_file_id"] and second["reused"] is True


# --- runs that end before their notify job can run (cancelled while queued, startup failure) -------------------

TITLE = f"render {REQ}"


def test_run_title_is_validated_before_use():
    assert notify.request_id_from_title(TITLE) == REQ
    for bad in ["", "render short", "render " + REQ + "\n", "render " + REQ + " x", "other " + REQ, "render " + "a" * 65,
                "render " + REQ + "; rm -rf /"]:
        with pytest.raises(ValueError):
            notify.request_id_from_title(bad)


def test_cancelled_queued_run_is_reported_as_cancelled_for_the_original_run():
    p = notify.build_payload({"RENDER_RESULT": "cancelled", "RUN_TITLE": TITLE, "TARGET_RUN_ID": "777",
                              "TARGET_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "5", "GITHUB_RUN_ATTEMPT": "1"})
    assert p["conclusion"] == "cancelled" and p["reason"] == "cancelled" and p["reason"] in REASONS
    assert p["request_id"] == REQ and p["run_id"] == 777 and p["output_file_id"] == ""


def test_startup_failure_is_reported_as_a_failure():
    p = notify.build_payload({"RENDER_RESULT": "failure", "RUN_TITLE": TITLE, "TARGET_RUN_ID": "9"})
    assert p["conclusion"] == "failure" and p["reason"] == "unexpected" and p["run_id"] == 9


def test_reporter_main_posts_once_with_a_stable_idempotency_inputs(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "post", lambda url, token, payload, **k: sent.append(payload) or 200)
    env = {"RENDER_RESULT": "cancelled", "RUN_TITLE": TITLE, "TARGET_RUN_ID": "777", "TARGET_RUN_ATTEMPT": "1",
           "N8N_CALLBACK_URL": "https://n8n.example/webhook/x", "N8N_CALLBACK_TOKEN": "t" * 24}
    assert notify.main(env) == 0 and notify.main(env) == 0
    assert [(p["request_id"], p["run_id"], p["run_attempt"]) for p in sent] == [(REQ, 777, 1)] * 2


def test_reporter_main_fails_closed_on_an_untrusted_title(monkeypatch):
    monkeypatch.setattr(notify, "post", lambda *a, **k: pytest.fail("must not post"))
    env = {"RENDER_RESULT": "cancelled", "RUN_TITLE": "render x'; curl evil", "TARGET_RUN_ID": "1",
           "N8N_CALLBACK_URL": "https://n8n.example/webhook/x", "N8N_CALLBACK_TOKEN": "t" * 24}
    assert notify.main(env) == 1


def test_every_workflow_conclusion_maps_to_a_terminal_callback():
    for result in ("success", "failure", "cancelled", "skipped"):
        p = notify.build_payload({"RENDER_RESULT": result, "REQUEST_ID": REQ, "GITHUB_RUN_ID": "1",
                                  "REASON": "ok" if result == "success" else "", "OUTPUT_FILE_ID": "out_file_id_000" if result == "success" else ""})
        assert p["conclusion"] in {"success", "failure", "cancelled", "skipped"} and p["reason"] in REASONS


def test_cancel_reporter_workflow_policy():
    d = load("render-cancelled.yml")
    assert load("render.yml")["name"] == "render"
    assert set(d["on"]) == {"workflow_run"}
    assert d["on"]["workflow_run"]["workflows"] == ["render"] and d["on"]["workflow_run"]["types"] == ["completed"]
    assert d["permissions"] == {"contents": "read"}
    job = d["jobs"]["report"]
    assert "'cancelled'" in job["if"] and "startup_failure" in job["if"] and "workflow_dispatch" in job["if"]
    step = [s for s in job["steps"] if "run" in s][0]
    assert step["run"] == "python3 -m renderer.notify"
    assert {"RUN_TITLE", "TARGET_RUN_ID", "N8N_CALLBACK_URL", "N8N_CALLBACK_TOKEN"} <= set(step["env"])
    assert "REQUEST_ID" not in step["env"]  # always derived and validated in code, never taken raw from the title


def test_render_yml_does_not_claim_lossless_queueing():
    text = (W / "render.yml").read_text().lower()
    assert "never drop" not in text and "does not make queueing lossless" in text and "render-cancelled.yml" in text


def test_callback_source_distinguishes_the_reporter_from_the_in_run_notify_job():
    base = {"RENDER_RESULT": "cancelled", "RUN_TITLE": TITLE, "TARGET_RUN_ID": "777", "TARGET_RUN_ATTEMPT": "1"}
    assert notify.build_payload(base)["source"] == "notify"
    assert notify.build_payload({**base, "CALLBACK_SOURCE": "reporter"})["source"] == "reporter"
    with pytest.raises(ValueError):
        notify.build_payload({**base, "CALLBACK_SOURCE": "anything-else"})


def test_reporter_workflow_declares_its_source_and_render_yml_does_not():
    step = [s for s in load("render-cancelled.yml")["jobs"]["report"]["steps"] if "run" in s][0]
    assert step["env"]["CALLBACK_SOURCE"] == "reporter"
    assert "CALLBACK_SOURCE" not in (W / "render.yml").read_text()



# --- callback contract: source is carried everywhere and never changes the idempotency key ---------------------

PAYLOAD_KEYS = {"request_id", "run_id", "run_attempt", "conclusion", "reason", "source", "output_file_id", "ts"}


def test_every_payload_carries_source_and_the_full_key_set():
    ok = {"RENDER_RESULT": "success", "REQUEST_ID": REQ, "GITHUB_RUN_ID": "1", "REASON": "ok", "OUTPUT_FILE_ID": "out_file_id_000"}
    reporter = {"RENDER_RESULT": "cancelled", "RUN_TITLE": TITLE, "TARGET_RUN_ID": "777", "CALLBACK_SOURCE": "reporter"}
    for env, source in ((ok, "notify"), (reporter, "reporter")):
        p = notify.build_payload(env)
        assert set(p) == PAYLOAD_KEYS and p["source"] == source


class _Resp:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_idempotency_key_ignores_source_so_notify_and_reporter_callbacks_collapse():
    seen = []

    class Opener:
        def open(self, req, timeout=None):
            seen.append((dict((k.lower(), v) for k, v in req.header_items()), req.data))
            return _Resp()

    base = {"request_id": REQ, "run_id": 777, "run_attempt": 1, "conclusion": "cancelled", "reason": "cancelled", "output_file_id": ""}
    for source in ("notify", "reporter"):
        notify.post("https://n8n.example/webhook/x", "t" * 24, {**base, "source": source}, opener=Opener())
    keys = {h["x-cfhq-idempotency-key"] for h, _ in seen}
    assert keys == {f"{REQ}:777:1"}
    assert [b"\"source\": \"notify\"" in b for _, b in seen] == [True, False]
    assert [b"\"source\": \"reporter\"" in b for _, b in seen] == [False, True]


def test_docs_describe_the_callback_contract_including_source():
    arch = (W.parents[1] / "docs" / "ARCHITECTURE.md").read_text()
    readme = (W.parents[1] / "README.md").read_text()
    assert "source" in readme and "request_id:run_id:run_attempt" in readme
    for needle in ("Callback contract", "source is NOT part of the key", "never overwrite", "ts is informational",
                   "untracked run", "duplicate", "run_attempt is not 1", "dispatched only when the row is still claimed"):
        assert needle in arch, needle
    assert "source, output_file_id" in arch  # the diagram payload lists source too
