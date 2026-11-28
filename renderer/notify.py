"""notify job: POST the outcome to the n8n callback webhook (Header Auth).

The receiver is idempotent (terminal states are never overwritten), so retrying delivery is safe.
The payload holds only IDs and an enum reason - never content, secrets or file names.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from .errors import REASONS
from .spec import ID_RE

CONCLUSIONS = {"success", "failure", "cancelled", "skipped"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def build_payload(env) -> dict:
    result = env.get("RENDER_RESULT", "")
    if result not in CONCLUSIONS:
        raise ValueError("RENDER_RESULT invalid")
    reason = env.get("REASON", "") or ("rerun_rejected" if result == "skipped" else "unexpected")
    if reason not in REASONS:
        reason = "unexpected"
    out_id = env.get("OUTPUT_FILE_ID", "")
    if out_id and not re.match(r"^[A-Za-z0-9_-]{10,100}$", out_id):
        raise ValueError("OUTPUT_FILE_ID invalid")
    conclusion = result
    if result == "success" and (not out_id or reason != "ok"):
        conclusion, reason = "failure", "unexpected"  # success must carry a verified output
    request_id = env.get("REQUEST_ID", "")
    if not ID_RE.match(request_id):
        raise ValueError("REQUEST_ID invalid")
    return {"request_id": request_id, "run_id": int(env["GITHUB_RUN_ID"]),
            "run_attempt": int(env.get("GITHUB_RUN_ATTEMPT", "1")), "conclusion": conclusion,
            "reason": reason, "output_file_id": out_id if conclusion == "success" else "",
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def post(url: str, token: str, payload: dict, attempts: int = 3, opener=None, sleep=time.sleep) -> int:
    if not url.startswith("https://"):
        raise ValueError("callback URL must be https")
    opener = opener or urllib.request.build_opener(_NoRedirect)
    body = json.dumps(payload).encode()
    last = None
    for i in range(attempts):
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json", "X-CFHQ-Token": token})
        try:
            with opener.open(req, timeout=30) as r:
                if 200 <= r.status < 300:
                    return r.status
                last = r.status
        except urllib.error.HTTPError as e:
            last = e.code
            if 400 <= e.code < 500 and e.code != 429:
                break  # auth/schema problems will not fix themselves
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = type(e).__name__
        if i < attempts - 1:
            sleep(2 ** (i + 1))
    raise RuntimeError(f"callback delivery failed ({last})")


def main(env=os.environ) -> int:
    url, token = env.get("N8N_CALLBACK_URL", ""), env.get("N8N_CALLBACK_TOKEN", "")
    if not url or len(token) < 20:
        print("ERROR: callback secrets are not configured; the watchdog is the only backstop", file=sys.stderr)
        return 1
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{token}")
    try:
        post(url, token, build_payload(env))
    except (ValueError, RuntimeError, KeyError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print("Callback delivered.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
