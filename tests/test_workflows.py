"""Policy tests: the workflows must stay cloud-only, least-privilege and fail-closed."""
import pathlib
import re

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
W = ROOT / ".github" / "workflows"


def load(name):
    d = yaml.safe_load((W / name).read_text())
    d["on"] = d.pop(True, d.get("on"))  # PyYAML parses a bare "on" key as True
    return d


def test_render_only_workflow_dispatch_with_fixed_inputs():
    d = load("render.yml")
    assert set(d["on"]) == {"workflow_dispatch"}
    assert set(d["on"]["workflow_dispatch"]["inputs"]) == {"request_id", "spec_file_id"}
    assert d["permissions"] == {"contents": "read"}
    # per-request group: a global group would let a newer dispatch replace a queued run (a lost job)
    assert d["concurrency"] == {"group": "render-${{ inputs.request_id }}", "cancel-in-progress": False}
    assert d["run-name"] == "render ${{ inputs.request_id }}"


def test_render_job_rejects_reruns_and_uses_hosted_runner_only():
    d = load("render.yml")
    r = d["jobs"]["render"]
    assert "github.run_attempt == 1" in r["if"] and r["runs-on"] == "ubuntu-24.04" and r["timeout-minutes"] <= 15
    n = d["jobs"]["notify"]
    assert n["needs"] == "render" and n["if"] == "always()" and n["runs-on"] == "ubuntu-24.04"
    for j in d["jobs"].values():
        assert not {"container", "services"} & set(j)  # no Docker anywhere


def test_all_actions_pinned_to_full_sha():
    for f in W.glob("*.yml"):
        for use in re.findall(r"uses:\s*(\S+)", f.read_text()):
            assert re.search(r"@[0-9a-f]{40}$", use), f"{f.name}: {use}"


def test_inputs_never_interpolated_into_run_scripts():
    for f in W.glob("*.yml"):
        for job in load(f.name)["jobs"].values():
            for step in job["steps"]:
                assert "${{" not in step.get("run", ""), f"{f.name}: expression inside run:"


def test_ci_has_no_secrets_and_is_read_only():
    text = (W / "ci.yml").read_text()
    assert "secrets." not in text
    assert load("ci.yml")["permissions"] == {"contents": "read"}


def test_no_obsolete_paths_remain():
    text = " ".join(p.read_text() for p in W.glob("*.yml"))
    assert not re.search(r"\bage\b|upload-artifact|docker|self-hosted|runs-on:\s*\S*(large|xl)", text, re.I)
    assert not (ROOT / "scripts" / "render.sh").exists()


def test_renderer_has_no_shell_execution():
    for p in (ROOT / "renderer").glob("*.py"):
        s = p.read_text()
        assert "shell=True" not in s and "os.system" not in s and "eval(" not in s


def test_render_receives_input_folder_secret_and_notify_has_time_to_retry():
    d = load("render.yml")
    text = (W / "render.yml").read_text()
    assert "GDRIVE_INPUT_FOLDER_ID: ${{ secrets.GDRIVE_INPUT_FOLDER_ID }}" in text
    assert d["jobs"]["notify"]["timeout-minutes"] >= 10  # 5 attempts with backoff plus 30 s request timeouts
