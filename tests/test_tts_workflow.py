import pathlib
import re

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
WF = ROOT / ".github/workflows/tts.yml"
DOC = yaml.safe_load(WF.read_text())
TRIG = DOC.get("on", DOC.get(True))


def steps():
    for j in DOC["jobs"].values():
        yield from j.get("steps", [])


def test_only_workflow_dispatch_with_opaque_ids():
    assert set(TRIG) == {"workflow_dispatch"}
    assert set(TRIG["workflow_dispatch"]["inputs"]) == {"request_id", "spec_file_id"}
    for v in TRIG["workflow_dispatch"]["inputs"].values():
        assert v["required"] is True and v.get("type", "string") == "string"


def test_permissions_read_only_everywhere():
    assert DOC["permissions"] == {"contents": "read"}
    for j in DOC["jobs"].values():
        assert j.get("permissions", {"contents": "read"}) == {"contents": "read"}


def test_actions_pinned_to_full_commit_sha():
    uses = [s["uses"] for s in steps() if "uses" in s]
    assert uses
    for u in uses:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", u), u


def test_no_expression_interpolation_in_run_blocks():
    for s in steps():
        assert "${{" not in s.get("run", ""), s.get("name")


def test_hosted_standard_runners_only():
    for j in DOC["jobs"].values():
        assert j["runs-on"] == "ubuntu-24.04" and "timeout-minutes" in j


def test_concurrency_per_request_without_cancelling():
    assert DOC["concurrency"]["cancel-in-progress"] is False and "request_id" in DOC["concurrency"]["group"]


def test_rerun_rejected_and_notify_always_runs():
    assert "run_attempt == 1" in DOC["jobs"]["tts"]["if"]
    n = DOC["jobs"]["notify"]
    assert n["needs"] == "tts" and "always()" in n["if"]


def test_dependencies_installed_with_hashes_only():
    runs = " ".join(s.get("run", "") for s in steps())
    assert "--require-hashes" in runs and "requirements-tts.txt" in runs
    lock = (ROOT / "requirements-tts.txt").read_text()
    pins = [l for l in lock.splitlines() if re.match(r"^[A-Za-z0-9_.-]+==", l)]
    assert len(pins) >= 10 and lock.count("--hash=sha256:") >= len(pins)


def test_render_workflow_untouched_by_name():
    assert (ROOT / ".github/workflows/render.yml").exists() or any(ROOT.joinpath(".github/workflows").glob("*render*"))


def test_secrets_only_passed_via_env():
    for s in steps():
        if "run" in s:
            assert "secrets." not in s["run"]


def test_no_dangerous_calls_in_tts_package():
    for p in (ROOT / "tts").glob("*.py"):
        t = p.read_text()
        for bad in ("shell=True", "os.system", "eval(", "exec(", "pickle", "subprocess.getoutput"):
            assert bad not in t, (p.name, bad)


def test_no_network_fetch_modules_beyond_model_download():
    for p in (ROOT / "tts").glob("*.py"):
        if p.name in ("engine.py",):
            continue
        t = p.read_text()
        assert "urllib.request" not in t and "requests" not in t and "http.client" not in t, p.name
