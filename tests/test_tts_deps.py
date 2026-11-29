"""Dependency-install checks for the hash-locked TTS requirements.

Offline tests always run. The two install tests talk to PyPI and run only when RUN_TTS_DEPS_INSTALL=1 (the secretless
tts-deps CI job sets it); they use pip's --dry-run, so nothing is installed and no model or Drive access is involved.
"""
import os
import pathlib
import re
import subprocess
import sys

import pytest
import yaml

from tts import engine

ROOT = pathlib.Path(__file__).resolve().parent.parent
LOCK = ROOT / "requirements-tts.txt"
FLAGS = "--require-hashes --no-deps --only-binary=:all: -r requirements-tts.txt"
INSTALL = f"pip install --quiet {FLAGS}"
PIN_RE = re.compile(r"^([A-Za-z0-9_.-]+)==([^\s\\]+)( \\)?$")
HASH_RE = re.compile(r"^    --hash=sha256:([0-9a-f]{64})( \\)?$")
NEEDS_NETWORK = pytest.mark.skipif(os.environ.get("RUN_TTS_DEPS_INSTALL") != "1", reason="set RUN_TTS_DEPS_INSTALL=1 (needs PyPI)")


def parse_lock():
    pins = {}
    cur = None
    for raw in LOCK.read_text().splitlines():
        if not raw.strip() or raw.startswith("#"):
            continue
        m, h = PIN_RE.match(raw), HASH_RE.match(raw)
        if m:
            cur = m.group(1).lower().replace("_", "-")
            assert cur not in pins, f"duplicate pin {cur}"
            pins[cur] = {"version": m.group(2), "hashes": []}
        elif h and cur:
            pins[cur]["hashes"].append(h.group(1))
        else:
            raise AssertionError(f"unexpected line in lock file: {raw!r}")   # no options, URLs, VCS or editable installs allowed
    return pins


def test_lock_is_strictly_pinned_and_every_requirement_is_hashed():
    pins = parse_lock()
    assert len(pins) >= 10
    for name, p in pins.items():
        assert p["hashes"], f"{name} has no hashes"


def test_lock_covers_the_runtime_set_and_matches_the_engine_pin():
    pins = parse_lock()
    assert {"kokoro-onnx", "onnxruntime", "numpy", "phonemizer", "espeakng-loader"} <= set(pins)
    assert pins["kokoro-onnx"]["version"] == engine.ENGINE_VERSION


def workflow_runs(path, job=None):
    doc = yaml.safe_load((ROOT / ".github/workflows" / path).read_text())
    jobs = [doc["jobs"][job]] if job else doc["jobs"].values()
    return [s["run"] for j in jobs for s in j["steps"] if "run" in s]


def test_tts_workflow_installs_only_with_the_hardened_flags():
    installs = [r for r in workflow_runs("tts.yml") if "pip install" in r]
    assert len(installs) == 1 and INSTALL in installs[0]
    for bad in ("--index-url", "--extra-index-url", "--trusted-host", "--find-links", "--no-binary", "-e "):
        assert bad not in installs[0]


def test_ci_has_a_secretless_tts_deps_job_that_uses_the_same_install_command():
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    doc = yaml.safe_load(text)
    job = doc["jobs"]["tts-deps"]
    runs = " ; ".join(workflow_runs("ci.yml", "tts-deps"))
    assert INSTALL in runs and "pip check" in runs and "import numpy, onnxruntime, phonemizer, espeakng_loader, kokoro_onnx" in runs
    assert "RUN_TTS_DEPS_INSTALL=1" in runs and "tests/test_tts_deps.py" in runs
    assert "secrets." not in text and doc["permissions"] == {"contents": "read"}
    assert "env" not in job and all("env" not in s for s in job["steps"])
    assert "kokoro-v1.0.onnx" not in text and "tts.main" not in text            # no model download, no Drive, no synthesis
    assert job["runs-on"] == "ubuntu-24.04" and job["timeout-minutes"] <= 20


def pip_dry_run(req_file):
    return subprocess.run([sys.executable, "-m", "pip", "install", "--dry-run", "--disable-pip-version-check", "--no-input",
                           "--ignore-installed", "--require-hashes", "--no-deps", "--only-binary=:all:", "-r", str(req_file)],
                          capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)


@NEEDS_NETWORK
def test_dry_run_install_of_the_lock_resolves_and_verifies_every_hash():
    p = pip_dry_run(LOCK)
    assert p.returncode == 0, p.stdout[-800:] + p.stderr[-800:]


@NEEDS_NETWORK
def test_dry_run_rejects_a_tampered_hash(tmp_path):
    bad = tmp_path / "bad.txt"
    bad.write_text("attrs==26.1.0 \\\n    --hash=sha256:" + "0" * 64 + "\n")
    p = pip_dry_run(bad)
    assert p.returncode != 0 and "do not match the hashes" in (p.stdout + p.stderr).lower()
