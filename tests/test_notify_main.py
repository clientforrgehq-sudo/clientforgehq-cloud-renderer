import urllib.error

import pytest

from renderer import notify
from renderer.main import main

ENV = {"RENDER_RESULT": "success", "REASON": "ok", "OUTPUT_FILE_ID": "out_file_id_000", "REQUEST_ID": "0123456789abcdef0123",
       "GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "1"}


def test_payload_success_and_failure():
    p = notify.build_payload(ENV)
    assert p["conclusion"] == "success" and p["run_id"] == 42 and p["output_file_id"] == "out_file_id_000"
    f = notify.build_payload({**ENV, "RENDER_RESULT": "failure", "REASON": "qc_failed", "OUTPUT_FILE_ID": ""})
    assert f["conclusion"] == "failure" and f["reason"] == "qc_failed" and f["output_file_id"] == ""


def test_success_without_verified_output_is_downgraded():
    p = notify.build_payload({**ENV, "OUTPUT_FILE_ID": ""})
    assert p["conclusion"] == "failure"
    p = notify.build_payload({**ENV, "REASON": "qc_failed"})
    assert p["conclusion"] == "failure" and p["output_file_id"] == ""


def test_skipped_rerun_and_unknown_reason():
    p = notify.build_payload({**ENV, "RENDER_RESULT": "skipped", "REASON": "", "OUTPUT_FILE_ID": "", "GITHUB_RUN_ATTEMPT": "2"})
    assert p["reason"] == "rerun_rejected" and p["run_attempt"] == 2
    assert notify.build_payload({**ENV, "RENDER_RESULT": "failure", "REASON": "<script>"})["reason"] == "unexpected"
    with pytest.raises(ValueError):
        notify.build_payload({**ENV, "RENDER_RESULT": "weird"})


class Resp:
    def __init__(s, status): s.status = status
    def __enter__(s): return s
    def __exit__(s, *a): pass


class Opener:
    def __init__(s, seq): s.seq, s.reqs = list(seq), []
    def open(s, req, timeout=0):
        s.reqs.append(req)
        x = s.seq.pop(0)
        if isinstance(x, Exception):
            raise x
        return Resp(x)


def http(code): return urllib.error.HTTPError("u", code, "m", {}, None)


def test_post_retries_5xx_then_succeeds_and_sends_token_header():
    o = Opener([http(502), urllib.error.URLError("x"), 200])
    assert notify.post("https://n8n.example/webhook/x", "t" * 24, {"a": 1}, opener=o, sleep=lambda s: None) == 200
    assert len(o.reqs) == 3 and o.reqs[0].get_header("X-cfhq-token") == "t" * 24


def test_post_does_not_retry_auth_errors_and_refuses_http():
    o = Opener([http(401), 200])
    with pytest.raises(RuntimeError):
        notify.post("https://n8n.example/w", "t" * 24, {}, opener=o, sleep=lambda s: None)
    assert len(o.reqs) == 1
    with pytest.raises(ValueError):
        notify.post("http://n8n.example/w", "t" * 24, {})


def test_notify_main_fails_closed_without_secrets(capsys):
    assert notify.main({**ENV}) == 1


def test_render_main_rejects_rerun_and_reports_reason(tmp_path, monkeypatch):
    out = tmp_path / "gh_out"; monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    assert main({"GITHUB_RUN_ATTEMPT": "2"}) == 1
    assert "reason=rerun_rejected" in out.read_text()


def test_render_main_fails_closed_on_missing_config(tmp_path, monkeypatch):
    out = tmp_path / "gh_out"; monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    base = {"GITHUB_RUN_ATTEMPT": "1", "REQUEST_ID": "0123456789abcdef0123", "SPEC_FILE_ID": "spec_file_id_00"}
    assert main(base) == 1 and "reason=not_configured" in out.read_text()
    assert main({**base, "REQUEST_ID": "short"}) == 1 and "reason=invalid_spec" in out.read_text()


def _http(code, headers=None):
    return urllib.error.HTTPError("u", code, "m", headers or {}, None)


def test_post_makes_five_attempts_with_capped_backoff():
    sleeps = []
    o = Opener([_http(503)] * 5)
    with pytest.raises(RuntimeError):
        notify.post("https://n8n.example/w", "t" * 24, {}, opener=o, sleep=sleeps.append)
    assert len(o.reqs) == 5 and sleeps == [2.0, 4.0, 8.0, 16.0]


def test_post_honours_retry_after_on_429():
    sleeps = []
    o = Opener([_http(429, {"Retry-After": "7"}), 200])
    assert notify.post("https://n8n.example/w", "t" * 24, {}, opener=o, sleep=sleeps.append) == 200
    assert sleeps == [7.0]


def test_idempotency_key_is_stable_across_retries():
    o = Opener([_http(502), _http(502), 200])
    notify.post("https://n8n.example/w", "t" * 24, notify.build_payload(ENV), opener=o, sleep=lambda s: None)
    keys = [r.get_header("X-cfhq-idempotency-key") for r in o.reqs]
    assert len(keys) == 3 and len(set(keys)) == 1
    assert keys[0] == f"{ENV['REQUEST_ID']}:42:1"


def test_delay_bounds():
    assert notify._delay(0) == 2.0 and notify._delay(3) == 16.0 and notify._delay(10) == 30.0
    assert notify._delay(0, "1") == 2.0  # never shorter than the base backoff
    assert notify._delay(0, "999") == 60.0  # Retry-After is capped
    assert notify._delay(0, "soon") == 2.0 and notify._delay(0, None) == 2.0


def test_payload_rejects_trailing_newline_ids():
    with pytest.raises(ValueError):
        notify.build_payload({**ENV, "OUTPUT_FILE_ID": "out_file_id_000\n"})
    with pytest.raises(ValueError):
        notify.build_payload({**ENV, "REQUEST_ID": ENV["REQUEST_ID"] + "\n"})


GOOD = {"GITHUB_RUN_ATTEMPT": "1", "REQUEST_ID": "0123456789abcdef0123", "SPEC_FILE_ID": "spec_file_id_00",
        "GDRIVE_CLIENT_ID": "cid-0123456789", "GDRIVE_CLIENT_SECRET": "sec-0123456789",
        "GDRIVE_REFRESH_TOKEN": "rt-0123456789", "GDRIVE_OUTPUT_FOLDER_ID": "output_folder_00"}


def _no_network(monkeypatch):
    import renderer.main as M
    def boom(*a, **k):
        raise AssertionError("must fail before touching Drive")
    monkeypatch.setattr(M, "Drive", boom)


def test_render_main_requires_input_folder(tmp_path, monkeypatch, capsys):
    out = tmp_path / "gh_out"; monkeypatch.setenv("GITHUB_OUTPUT", str(out)); _no_network(monkeypatch)
    assert main(dict(GOOD)) == 1
    assert "reason=not_configured" in out.read_text()
    assert "GDRIVE_INPUT_FOLDER_ID" in capsys.readouterr().err


def test_render_main_rejects_input_folder_equal_to_output(tmp_path, monkeypatch, capsys):
    out = tmp_path / "gh_out"; monkeypatch.setenv("GITHUB_OUTPUT", str(out)); _no_network(monkeypatch)
    assert main({**GOOD, "GDRIVE_INPUT_FOLDER_ID": GOOD["GDRIVE_OUTPUT_FOLDER_ID"]}) == 1
    assert "reason=not_configured" in out.read_text()
    assert "must differ" in capsys.readouterr().err


def test_render_main_rejects_trailing_newline_request_id(tmp_path, monkeypatch):
    out = tmp_path / "gh_out"; monkeypatch.setenv("GITHUB_OUTPUT", str(out)); _no_network(monkeypatch)
    assert main({**GOOD, "REQUEST_ID": GOOD["REQUEST_ID"] + "\n", "GDRIVE_INPUT_FOLDER_ID": "input_folder_000"}) == 1
    assert "reason=invalid_spec" in out.read_text()
