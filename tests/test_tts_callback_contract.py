"""Contract tests for the TTS callback (Option A: a dedicated n8n TTS webhook, separate from the render callback).

receiver_check() is a reference implementation of what the n8n TTS receiver must enforce (docs/TTS.md, "Callback contract"),
so every payload the worker can build is checked against the same rules the receiver will apply.
"""
import json
import pathlib
import re

import pytest
import yaml

from renderer import notify as render_notify
from renderer.errors import REASONS as RENDER_REASONS
from tts import notify as tnotify
from tts.errors import REASONS
from tts.spec import ID_RE

from .tts_helpers import REQ

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
TOKEN = "t" * 24
URL = "https://n8n.example/webhook/tts-callback"
FIELDS = ["request_id", "run_id", "run_attempt", "conclusion", "reason", "output_file_id", "qc_manifest_file_id"]
CONCLUSIONS = {"success", "failure", "cancelled", "skipped"}
FILE_RE = re.compile(r"^[A-Za-z0-9_-]{10,100}\Z")
E = {"TTS_RESULT": "success", "REASON": "ok", "OUTPUT_FILE_ID": "mp3_file_id_000", "QC_MANIFEST_FILE_ID": "qc_file_id_0000",
     "REQUEST_ID": REQ, "GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "1"}


def headers_for(p):
    return {"X-CFHQ-Token": TOKEN, "X-CFHQ-Idempotency-Key": f"{p['request_id']}:{p['run_id']}:{p['run_attempt']}"}


def receiver_check(payload, headers):
    """HTTP status the TTS receiver must answer for this request (rules 1 and 2 of the callback contract)."""
    if headers.get("X-CFHQ-Token") != TOKEN:
        return 401
    if not isinstance(payload, dict) or set(payload) != set(FIELDS):
        return 400
    p = payload
    if not (isinstance(p["request_id"], str) and ID_RE.match(p["request_id"])):
        return 400
    if any(type(p[k]) is not int or p[k] < 1 for k in ("run_id", "run_attempt")):
        return 400
    if p["conclusion"] not in CONCLUSIONS or p["reason"] not in REASONS:
        return 400
    ids = (p["output_file_id"], p["qc_manifest_file_id"])
    if any(not isinstance(v, str) or (v and not FILE_RE.match(v)) for v in ids):
        return 400
    if p["conclusion"] == "success":
        if not all(ids) or p["reason"] != "ok":
            return 400
    elif any(ids) or p["reason"] == "ok":
        return 400
    if headers.get("X-CFHQ-Idempotency-Key") != f"{p['request_id']}:{p['run_id']}:{p['run_attempt']}":
        return 400
    return 200


def envs():
    yield dict(E)
    for r in REASONS:                                           # every reason, reported as a failure
        yield {**E, "TTS_RESULT": "failure", "REASON": r, "OUTPUT_FILE_ID": "", "QC_MANIFEST_FILE_ID": ""}
    yield {**E, "TTS_RESULT": "failure"}                        # failure that still carries ids: they must be dropped
    yield {**E, "TTS_RESULT": "failure", "REASON": ""}
    yield {**E, "TTS_RESULT": "cancelled", "REASON": ""}
    yield {**E, "TTS_RESULT": "skipped", "REASON": "", "GITHUB_RUN_ATTEMPT": "2"}
    yield {**E, "OUTPUT_FILE_ID": ""}                           # success without a verified MP3 is downgraded
    yield {**E, "QC_MANIFEST_FILE_ID": ""}
    yield {**E, "REASON": "qc_failed"}
    yield {**E, "REASON": "<script>"}


def test_payload_fields_are_exactly_the_documented_seven_in_order():
    assert list(tnotify.build_payload(E)) == FIELDS


@pytest.mark.parametrize("env", list(envs()))
def test_every_payload_the_worker_can_build_satisfies_the_receiver_contract(env):
    p = tnotify.build_payload(env)
    assert receiver_check(p, headers_for(p)) == 200, p


def test_non_success_never_reports_reason_ok():
    p = tnotify.build_payload({**E, "TTS_RESULT": "failure", "REASON": "ok"})
    assert (p["conclusion"], p["reason"]) == ("failure", "unexpected")


def test_receiver_rejects_malformed_requests():
    good = tnotify.build_payload(E)
    h = headers_for(good)
    assert receiver_check(good, h) == 200
    assert receiver_check(good, {**h, "X-CFHQ-Token": "wrong"}) == 401 and receiver_check(good, {}) == 401
    assert receiver_check(good, {**h, "X-CFHQ-Idempotency-Key": "other:1:1"}) == 400
    for bad in ({**good, "source": "notify"}, {**good, "ts": "2026-01-01T00:00:00Z"},
                {k: v for k, v in good.items() if k != "qc_manifest_file_id"},
                {**good, "conclusion": "weird"}, {**good, "reason": "render_error"}, {**good, "reason": "ok", "conclusion": "failure"},
                {**good, "output_file_id": ""}, {**good, "run_attempt": "1"}, {**good, "run_id": 0}, {**good, "request_id": "short"},
                {**good, "output_file_id": "bad id!"}, {**good, "conclusion": "failure", "reason": "qc_failed"}, [], None):
        assert receiver_check(bad, headers_for(good)) == 400, bad


def test_render_and_tts_callbacks_are_distinct_contracts():
    render = render_notify.build_payload({"RENDER_RESULT": "success", "REASON": "ok", "OUTPUT_FILE_ID": "mp4_file_id_000",
                                          "REQUEST_ID": REQ, "GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "1"})
    tts = tnotify.build_payload(E)
    assert set(render) - set(tts) == {"source", "ts"} and set(tts) - set(render) == {"qc_manifest_file_id"}
    assert set(REASONS) - set(RENDER_REASONS)            # TTS-only reasons: a render receiver would answer 400, so it needs its own
    assert receiver_check(render, headers_for(render)) == 400


class Opener:
    def __init__(self):
        self.reqs = []

    def open(self, req, timeout=0):
        self.reqs.append(req)

        class R:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
        return R()


def test_post_sends_the_tts_headers_and_a_body_the_receiver_accepts():
    op = Opener()
    p = tnotify.build_payload(E)
    from renderer.notify import post
    post(URL, TOKEN, p, opener=op)
    r = op.reqs[0]
    assert r.full_url == URL and r.get_method() == "POST" and r.get_header("Content-type") == "application/json"
    sent_headers = {"X-CFHQ-Token": r.get_header("X-cfhq-token"), "X-CFHQ-Idempotency-Key": r.get_header("X-cfhq-idempotency-key")}
    assert receiver_check(json.loads(r.data), sent_headers) == 200


def test_main_uses_only_the_dedicated_tts_callback_secrets():
    sent = []
    both = {**E, "N8N_CALLBACK_URL": "https://n8n.example/webhook/render", "N8N_CALLBACK_TOKEN": "r" * 24,
            "N8N_TTS_CALLBACK_URL": URL, "N8N_TTS_CALLBACK_TOKEN": TOKEN}
    assert tnotify.main(both, poster=lambda url, tok, payload: sent.append((url, tok, payload))) == 0
    assert [(u, t) for u, t, _ in sent] == [(URL, TOKEN)]


def test_main_never_falls_back_to_the_render_callback_secrets(capsys):
    sent = []
    render_only = {**E, "N8N_CALLBACK_URL": "https://n8n.example/webhook/render", "N8N_CALLBACK_TOKEN": "r" * 24}
    assert tnotify.main(render_only, poster=lambda *a: sent.append(a)) == 1 and sent == []
    assert "N8N_TTS_CALLBACK" in capsys.readouterr().err


def test_main_rejects_a_non_https_tts_url_and_short_token():
    assert tnotify.main({**E, "N8N_TTS_CALLBACK_URL": "http://n8n.example/x", "N8N_TTS_CALLBACK_TOKEN": TOKEN}) == 1
    assert tnotify.main({**E, "N8N_TTS_CALLBACK_URL": URL, "N8N_TTS_CALLBACK_TOKEN": "short"}) == 1


def test_tts_workflow_is_wired_to_the_dedicated_secrets_only():
    text = (WORKFLOWS / "tts.yml").read_text()
    doc = yaml.safe_load(text)
    env = [s for s in doc["jobs"]["notify"]["steps"] if "run" in s][0]["env"]
    assert env["N8N_TTS_CALLBACK_URL"] == "${{ secrets.N8N_TTS_CALLBACK_URL }}"
    assert env["N8N_TTS_CALLBACK_TOKEN"] == "${{ secrets.N8N_TTS_CALLBACK_TOKEN }}"
    assert "N8N_CALLBACK_URL" not in text and "N8N_CALLBACK_TOKEN" not in text
    assert doc["run-name"] == "tts ${{ inputs.request_id }}"          # the receiver verifies the run title "tts <request_id>"


def test_render_workflow_still_uses_only_the_render_callback_secrets():
    text = (WORKFLOWS / "render.yml").read_text()
    assert "secrets.N8N_CALLBACK_URL" in text and "secrets.N8N_CALLBACK_TOKEN" in text and "N8N_TTS" not in text
