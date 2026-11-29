"""notify job: POST the TTS outcome to the dedicated n8n TTS callback webhook (same Header Auth and idempotency convention).

Secrets: N8N_TTS_CALLBACK_URL and N8N_TTS_CALLBACK_TOKEN. The render callback secrets (N8N_CALLBACK_*) are never read here: the TTS payload
differs from the render contract, so it must reach its own receiver.

Reuses renderer.notify.post (retries, backoff, no redirects, X-CFHQ-Idempotency-Key = request_id:run_id:run_attempt).
Payload (exactly these fields, always present): request_id, run_id, run_attempt, conclusion, reason, output_file_id,
qc_manifest_file_id. Never the script, the voice settings, secrets or file names.
"""
from __future__ import annotations

import os
import re
import sys

from renderer.notify import post

from .errors import REASONS
from .spec import ID_RE

CONCLUSIONS = {"success", "failure", "cancelled", "skipped"}
FILE_RE = re.compile(r"^[A-Za-z0-9_-]{10,100}\Z")


def build_payload(env) -> dict:
    result = env.get("TTS_RESULT", "")
    if result not in CONCLUSIONS:
        raise ValueError("TTS_RESULT invalid")
    reason = env.get("REASON", "") or {"skipped": "rerun_rejected", "cancelled": "cancelled"}.get(result, "unexpected")
    if reason not in REASONS:
        reason = "unexpected"
    out_id, man_id = env.get("OUTPUT_FILE_ID", ""), env.get("QC_MANIFEST_FILE_ID", "")
    for v in (out_id, man_id):
        if v and not FILE_RE.match(v):
            raise ValueError("file id invalid")
    conclusion = result
    if result == "success" and (not out_id or not man_id or reason != "ok"):
        conclusion, reason = "failure", "unexpected"  # success must carry a verified MP3 and QC manifest
    elif result != "success" and reason == "ok":
        reason = "unexpected"  # "ok" is reserved for a verified success
    request_id = env.get("REQUEST_ID", "")
    if not ID_RE.match(request_id):
        raise ValueError("REQUEST_ID invalid")
    ok = conclusion == "success"
    return {"request_id": request_id, "run_id": int(env["GITHUB_RUN_ID"]),
            "run_attempt": int(env.get("GITHUB_RUN_ATTEMPT", "1")), "conclusion": conclusion, "reason": reason,
            "output_file_id": out_id if ok else "", "qc_manifest_file_id": man_id if ok else ""}


def main(env=os.environ, poster=post) -> int:
    url, token = env.get("N8N_TTS_CALLBACK_URL", ""), env.get("N8N_TTS_CALLBACK_TOKEN", "")
    if not url or len(token) < 20:
        print("ERROR: TTS callback secrets (N8N_TTS_CALLBACK_URL / N8N_TTS_CALLBACK_TOKEN) are not configured; the watchdog is the only backstop",
              file=sys.stderr)
        return 1
    if env.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{token}")
    try:
        poster(url, token, build_payload(env))
    except (ValueError, RuntimeError, KeyError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print("Callback delivered.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
