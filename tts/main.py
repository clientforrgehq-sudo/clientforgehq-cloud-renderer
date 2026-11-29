"""Entry point for the "tts" job. Reads only validated environment variables.

Writes "reason", "output_file_id" and "qc_manifest_file_id" to GITHUB_OUTPUT before exiting so the notify job can report a
precise, non-sensitive outcome even when this step fails. Success is reported only after the MP3 and manifest are uploaded
and verified (name, parent folder, size, md5) by the shared Drive client.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone

from renderer.drive import Drive
from renderer.spec import FILE_ID_RE

from . import pipeline
from .errors import TtsError
from .spec import ID_RE

SECRET_RE = re.compile(r"^[\x21-\x7e]{10,2048}\Z")


def _emit(env, key: str, value: str):
    path = env.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as f:
            f.write(f"{key}={value}\n")


def _mask(env, v: str):
    if env.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{v}")


def _summary(env, lines: list[str]):
    path = env.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write("\n".join(lines) + "\n")


def main(env=os.environ, drive_cls=Drive, run=pipeline.run_pipeline) -> int:
    reason, file_id, man_id = "unexpected", "", ""
    t0 = time.monotonic()
    try:
        if int(env.get("GITHUB_RUN_ATTEMPT", "1")) != 1:
            raise TtsError("rerun_rejected", "workflow reruns are not supported")
        request_id, spec_file_id = env.get("REQUEST_ID", ""), env.get("SPEC_FILE_ID", "")
        if not ID_RE.match(request_id):
            raise TtsError("invalid_spec", "request_id must match [A-Za-z0-9_-]{16,64}")
        if not FILE_ID_RE.match(spec_file_id):
            raise TtsError("not_configured", "invalid spec_file_id")
        secrets = {k: env.get(k, "") for k in ("GDRIVE_CLIENT_ID", "GDRIVE_CLIENT_SECRET", "GDRIVE_REFRESH_TOKEN")}
        folder, inbox = env.get("GDRIVE_OUTPUT_FOLDER_ID", ""), env.get("GDRIVE_INPUT_FOLDER_ID", "")
        for k, v in secrets.items():
            if not SECRET_RE.match(v):
                raise TtsError("not_configured", f"{k} missing or malformed")
        if not FILE_ID_RE.match(folder):
            raise TtsError("not_configured", "GDRIVE_OUTPUT_FOLDER_ID missing or malformed")
        if not FILE_ID_RE.match(inbox):
            raise TtsError("not_configured", "GDRIVE_INPUT_FOLDER_ID missing or malformed")
        if inbox == folder:
            raise TtsError("not_configured", "input and output folders must differ")
        for k in ("GDRIVE_CLIENT_SECRET", "GDRIVE_REFRESH_TOKEN"):
            _mask(env, secrets[k])
        run_id = env.get("GITHUB_RUN_ID", "0")
        job_id = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{run_id}-1-{request_id}"
        work = tempfile.mkdtemp(prefix="tts.", dir=env.get("RUNNER_TEMP") or None)
        os.chmod(work, 0o700)
        model_dir = env.get("TTS_MODEL_DIR") or os.path.join(env.get("RUNNER_TEMP") or tempfile.gettempdir(), "kokoro-model")
        try:
            drive = drive_cls(secrets["GDRIVE_CLIENT_ID"], secrets["GDRIVE_CLIENT_SECRET"], secrets["GDRIVE_REFRESH_TOKEN"],
                              work, input_folder_id=inbox)
            res = run(drive, spec_file_id, request_id, job_id, work, folder, os.path.join(work, "out"), model_dir)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if not res.get("output_file_id") or not res.get("qc_manifest_file_id"):
            raise TtsError("upload_failed", "no verified output ids")
        reason, file_id, man_id = "ok", res["output_file_id"], res["qc_manifest_file_id"]
        m = res.get("manifest") or {}
        t = m.get("timings_s", {})
        a = m.get("audio", {})
        print(f"TTS ok: {job_id} reused={bool(res.get('reused'))} duration_s={a.get('duration_s')} timings={t}")
        _summary(env, ["### TTS worker", f"- voice profile: `{m.get('voice_profile')}` (`{m.get('voice')}`)",
                  f"- audio: {a.get('duration_s')} s, {a.get('sample_rate')} Hz, {a.get('channels')} ch, "
                  f"{a.get('integrated_lufs')} LUFS, {a.get('true_peak_dbtp')} dBTP",
                  f"- timings (s): {t}", f"- python total: {round(time.monotonic() - t0, 1)} s"])
        return 0
    except TtsError as e:
        reason = e.reason
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001 - never leak details; fixed reason only
        print(f"ERROR: unexpected {type(e).__name__}", file=sys.stderr)
        return 1
    finally:
        _emit(env, "reason", reason)
        _emit(env, "output_file_id", file_id)
        _emit(env, "qc_manifest_file_id", man_id)


if __name__ == "__main__":
    sys.exit(main())
