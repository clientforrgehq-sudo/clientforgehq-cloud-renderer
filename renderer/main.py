"""Entry point for the "render" job. Reads only validated environment variables.

Writes "output_file_id" and "reason" to GITHUB_OUTPUT before exiting so the "notify" job can report
a precise, non-sensitive outcome even when this step fails.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone

from .drive import Drive
from .errors import RenderError
from .pipeline import run_pipeline
from .spec import FILE_ID_RE, ID_RE

SECRET_RE = re.compile(r"^[\x21-\x7e]{10,2048}\Z")


def _emit(key: str, value: str):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as f:
            f.write(f"{key}={value}\n")


def _mask(v: str):
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{v}")


def main(env=os.environ) -> int:
    reason, file_id = "unexpected", ""
    try:
        if int(env.get("GITHUB_RUN_ATTEMPT", "1")) != 1:
            raise RenderError("rerun_rejected", "workflow reruns are not supported")
        request_id, spec_file_id = env.get("REQUEST_ID", ""), env.get("SPEC_FILE_ID", "")
        if not ID_RE.match(request_id) or len(request_id) < 16:
            raise RenderError("invalid_spec", "request_id must match [A-Za-z0-9_-]{16,64}")
        if not FILE_ID_RE.match(spec_file_id):
            raise RenderError("not_configured", "invalid spec_file_id")
        secrets = {k: env.get(k, "") for k in ("GDRIVE_CLIENT_ID", "GDRIVE_CLIENT_SECRET", "GDRIVE_REFRESH_TOKEN")}
        folder = env.get("GDRIVE_OUTPUT_FOLDER_ID", "")
        inbox = env.get("GDRIVE_INPUT_FOLDER_ID", "")
        for k, v in secrets.items():
            if not SECRET_RE.match(v):
                raise RenderError("not_configured", f"{k} missing or malformed")
        if not FILE_ID_RE.match(folder):
            raise RenderError("not_configured", "GDRIVE_OUTPUT_FOLDER_ID missing or malformed")
        if not FILE_ID_RE.match(inbox):
            raise RenderError("not_configured", "GDRIVE_INPUT_FOLDER_ID missing or malformed")
        if inbox == folder:
            raise RenderError("not_configured", "input and output folders must differ")
        for k in ("GDRIVE_CLIENT_SECRET", "GDRIVE_REFRESH_TOKEN"):
            _mask(secrets[k])
        run_id = env.get("GITHUB_RUN_ID", "0")
        job_id = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{run_id}-1-{request_id}"
        work = tempfile.mkdtemp(prefix="render.", dir=env.get("RUNNER_TEMP") or None)
        os.chmod(work, 0o700)
        try:
            drive = Drive(secrets["GDRIVE_CLIENT_ID"], secrets["GDRIVE_CLIENT_SECRET"],
                          secrets["GDRIVE_REFRESH_TOKEN"], work, input_folder_id=inbox)
            res = run_pipeline(drive, spec_file_id, request_id, job_id, work, folder, os.path.join(work, "out"))
        finally:
            shutil.rmtree(work, ignore_errors=True)
        reason, file_id = "ok", res["output_file_id"]
        print(f"Render ok: {job_id}")
        return 0
    except RenderError as e:
        reason = e.reason
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001 - never leak details; fixed reason only
        print(f"ERROR: unexpected {type(e).__name__}", file=sys.stderr)
        return 1
    finally:
        _emit("reason", reason)
        _emit("output_file_id", file_id)


if __name__ == "__main__":
    sys.exit(main())
