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


TITLE_RE = re.compile(r"^render ([A-Za-z0-9_-]{16,64})\Z")


def request_id_from_title(title: str) -> str:
    """render-cancelled.yml reports runs that never reached their notify job. The only thing known about such a run
    is its title ("render <request_id>"); it is accepted only if it matches exactly, then re-validated as an id."""
    m = TITLE_RE.match(title or "")
    if not m:
        raise ValueError("run title is not a render run")
    return m.group(1)


def build_payload(env) -> dict:
    result = env.get("RENDER_RESULT", "")
    if result not in CONCLUSIONS:
        raise ValueError("RENDER_RESULT invalid")
    reason = env.get("REASON", "") or {"skipped": "rerun_rejected", "cancelled": "cancelled"}.get(result, "unexpected")
    if reason not in REASONS:
        reason = "unexpected"
    out_id = env.get("OUTPUT_FILE_ID", "")
    if out_id and not re.match(r"^[A-Za-z0-9_-]{10,100}\Z", out_id):
        raise ValueError("OUTPUT_FILE_ID invalid")
    conclusion = result
    if result == "success" and (not out_id or reason != "ok"):
        conclusion, reason = "failure", "unexpected"  # success must carry a verified output
    request_id = env.get("REQUEST_ID", "") or request_id_from_title(env.get("RUN_TITLE", ""))
    source = env.get("CALLBACK_SOURCE", "notify")  # "reporter" = render-cancelled.yml
    if source not in ("notify", "reporter"):
        raise ValueError("CALLBACK_SOURCE invalid")
    if not ID_RE.match(request_id):
        raise ValueError("REQUEST_ID invalid")
    return {"request_id": request_id, "run_id": int(env.get("TARGET_RUN_ID") or env["GITHUB_RUN_ID"]),
            "run_attempt": int(env.get("TARGET_RUN_ATTEMPT") or env.get("GITHUB_RUN_ATTEMPT", "1")), "conclusion": conclusion,
            "reason": reason, "source": source, "output_file_id": out_id if conclusion == "success" else "",
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def _delay(i: int, retry_after=None) -> float:
    """Exponential backoff 2, 4, 8, 16 s (capped at 30 s); a numeric Retry-After is honoured up to 60 s."""
    base = min(30, 2 ** (i + 1))
    try:
        return float(min(60, max(base, int(retry_after)))) if retry_after is not None else float(base)
    except (TypeError, ValueError):
        return float(base)


def post(url: str, token: str, payload: dict, attempts: int = 5, opener=None, sleep=time.sleep) -> int:
    if not url.startswith("https://"):
        raise ValueError("callback URL must be https")
    opener = opener or urllib.request.build_opener(_NoRedirect)
    body = json.dumps(payload).encode()
    key = ":".join(str(payload.get(k, "")) for k in ("request_id", "run_id", "run_attempt"))  # stable across retries
    last = None
    for i in range(attempts):
        retry_after = None
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json", "X-CFHQ-Token": token,
"X-CFHQ-Idempotency-Key": key})
        try:
            with opener.open(req, timeout=30) as r:
                if 200 <= r.status < 300:
                    return r.status
                last = r.status
        except urllib.error.HTTPError as e:
            last = e.code
            retry_after = (getattr(e, "headers", None) or {}).get("Retry-After")
            if 400 <= e.code < 500 and e.code != 429:
                break  # auth/schema problems will not fix themselves
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = type(e).__name__
        if i < attempts - 1:
            sleep(_delay(i, retry_after))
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
