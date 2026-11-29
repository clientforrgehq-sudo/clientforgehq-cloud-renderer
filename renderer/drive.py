"""Private Google Drive client: OAuth refresh-token flow, verified download, verified upload.

Scopes needed by the refresh token: drive.readonly (read inputs) and drive.file (write outputs
into a folder the app created). Nothing here changes sharing, so uploads stay private.
There is no unauthenticated URL fetching and no redirect following.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from .errors import RenderError
from .spec import FILE_ID_RE

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"

MAX_BYTES = 100 * 1024 * 1024
MAX_SPEC_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 400 * 1024 * 1024  # budget for all downloads in one render
MIMES = {
    "image": {"image/jpeg": "jpg", "image/png": "png"},
    "video": {"video/mp4": "mp4"},
    "audio": {"audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/wav": "wav", "audio/x-wav": "wav", "audio/wave": "wav"},
    "spec": {"application/json": "json"},
}
QUOTA_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "storageQuotaExceeded", "quotaExceeded",
                 "dailyLimitExceeded"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # noqa: D401
        return None


def default_transport(method, url, headers, body, stream_to=None, max_bytes=None, timeout=120):
    """Returns (status, headers, body_bytes). HTTPS only, no redirects."""
    if not url.startswith("https://"):
        raise RenderError("not_configured", "refusing non-https URL")
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        resp = opener.open(req, timeout=timeout)
        status = resp.status
    except urllib.error.HTTPError as e:
        resp, status = e, e.code
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RenderError("asset_unavailable", f"network error: {type(e).__name__}") from e
    with resp:
        hdrs = {k.lower(): v for k, v in resp.headers.items()}
        if stream_to and status == 200:
            n = 0
            with open(stream_to, "wb") as f:
                while chunk := resp.read(1024 * 1024):
                    n += len(chunk)
                    if max_bytes is not None and n > max_bytes:
                        raise RenderError("asset_invalid", "download exceeded size limit")
                    f.write(chunk)
            return status, hdrs, b""
        return status, hdrs, resp.read(4 * 1024 * 1024)


def _md5(path):
    h = hashlib.md5()  # noqa: S324 - Drive exposes md5Checksum; used for integrity only
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class Drive:
    def __init__(self, client_id, client_secret, refresh_token, workdir, transport=default_transport, input_folder_id=None):
        self._creds = (client_id, client_secret, refresh_token)
        self._work = workdir
        self._t = transport
        self._token = None
        self.mimes = {}  # file_id -> mime of fetched files
        self._input_folder = input_folder_id  # assets must live directly in this folder
        self._spent, self._budget = 0, MAX_TOTAL_BYTES

    # --- auth -------------------------------------------------------------------------------
    def _access_token(self):
        if self._token:
            return self._token
        cid, sec, rtok = self._creds
        body = urllib.parse.urlencode({"client_id": cid, "client_secret": sec, "refresh_token": rtok,
                                       "grant_type": "refresh_token"}).encode()
        status, _, data = self._t("POST", TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded"}, body)
        if status != 200:
            raise RenderError("auth_failed", f"token endpoint returned {status}")
        tok = json.loads(data or b"{}").get("access_token")
        if not isinstance(tok, str) or len(tok) < 20:
            raise RenderError("auth_failed", "token response invalid")
        self._token = tok
        return tok

    def _auth(self, extra=None):
        h = {"Authorization": f"Bearer {self._access_token()}"}
        h.update(extra or {})
        return h

    def _check(self, status, data, what, default_reason):
        if status in (200, 201):
            return
        if status == 401:
            raise RenderError("auth_failed", f"{what}: 401")
        if status == 429:
            raise RenderError("drive_quota", f"{what}: 429")
        if status == 403:
            try:
                errs = json.loads(data or b"{}").get("error", {}).get("errors", [])
            except ValueError:
                errs = []
            if any(e.get("reason") in QUOTA_REASONS for e in errs):
                raise RenderError("drive_quota", f"{what}: quota")
            raise RenderError("auth_failed" if default_reason == "upload_failed" else default_reason, f"{what}: 403")
        raise RenderError(default_reason, f"{what}: HTTP {status}")

    # --- download ---------------------------------------------------------------------------
    def fetch(self, file_id: str, kind: str, base: str, max_bytes: int = MAX_BYTES) -> str:
        """Download after verifying mime, size, canDownload, not-trashed and md5. Returns local path."""
        allowed = MIMES[kind]
        q = urllib.parse.urlencode({"fields": "mimeType,size,md5Checksum,trashed,parents,capabilities/canDownload",
                                    "supportsAllDrives": "true"})
        status, _, data = self._t("GET", f"{API}/{urllib.parse.quote(file_id)}?{q}", self._auth(), None)
        self._check(status, data, f"metadata({base})", "asset_unavailable")
        meta = json.loads(data)
        # least privilege: the OAuth scope can read the whole Drive, so only the dedicated input folder is allowed
        if not self._input_folder:
            raise RenderError("not_configured", f"{base}: input folder is not configured")
        if self._input_folder not in (meta.get("parents") or []):
            raise RenderError("asset_forbidden", f"{base}: not in the input folder")
        mime = meta.get("mimeType")
        if mime not in allowed:
            raise RenderError("asset_invalid", f"{base}: unsupported Drive mime type")
        if meta.get("trashed"):
            raise RenderError("asset_unavailable", f"{base}: file is in the trash")
        if meta.get("capabilities", {}).get("canDownload") is not True:
            raise RenderError("asset_unavailable", f"{base}: not downloadable")
        size = meta.get("size", "")
        if not (isinstance(size, str) and size.isdigit() and 0 < int(size) <= max_bytes):
            raise RenderError("asset_invalid", f"{base}: size missing or out of range")
        self._spent += int(size)
        if self._spent > self._budget:
            raise RenderError("asset_invalid", "total download budget exceeded")
        path = os.path.join(self._work, f"{base}.{allowed[mime]}")
        q = urllib.parse.urlencode({"alt": "media", "supportsAllDrives": "true"})
        status, _, data = self._t("GET", f"{API}/{urllib.parse.quote(file_id)}?{q}", self._auth(), None,
                                  stream_to=path, max_bytes=max_bytes)
        self._check(status, data, f"download({base})", "asset_unavailable")
        if os.path.getsize(path) != int(size):
            raise RenderError("asset_invalid", f"{base}: downloaded size does not match Drive metadata")
        want = meta.get("md5Checksum")
        if want and _md5(path) != want:
            raise RenderError("asset_invalid", f"{base}: md5 mismatch")
        self.mimes[file_id] = mime
        return path

    # --- upload (private output folder) ------------------------------------------------------
    def upload(self, path: str, name: str, mime: str, folder_id: str) -> str:
        """Multipart upload into folder_id, then verify name/parent/size/md5. Returns the new file ID."""
        boundary = "cfhq" + hashlib.sha256(name.encode()).hexdigest()[:24]
        meta = json.dumps({"name": name, "parents": [folder_id], "mimeType": mime}).encode()
        with open(path, "rb") as f:
            payload = f.read()
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode() + meta +
                f"\r\n--{boundary}\r\nContent-Type: {mime}\r\n\r\n".encode() + payload + f"\r\n--{boundary}--".encode())
        q = urllib.parse.urlencode({"uploadType": "multipart", "supportsAllDrives": "true",
                                    "fields": "id,name,parents,size,md5Checksum"})
        status, _, data = self._t("POST", f"{UPLOAD}?{q}", self._auth(
            {"Content-Type": f"multipart/related; boundary={boundary}"}), body, timeout=300)
        self._check(status, data, "upload", "upload_failed")
        res = json.loads(data)
        if (res.get("name") != name or res.get("parents") != [folder_id]
                or str(res.get("size")) != str(len(payload)) or res.get("md5Checksum") != _md5(path)
                or not res.get("id")):
            raise RenderError("upload_failed", "uploaded file failed verification (name/parent/size/md5)")
        return res["id"]

    def find_output(self, name: str, folder_id: str):
        """Idempotency: ID of a non-trashed file called `name` that this app already wrote into the
        output folder, or None. The name derives from a validated request_id, so the query is injection-safe."""
        if not (re.match(r"^[A-Za-z0-9_.-]{1,100}\Z", name) and FILE_ID_RE.match(folder_id)):
            raise RenderError("not_configured", "invalid output lookup arguments")
        q = f"'{folder_id}' in parents and name = '{name}' and trashed = false"
        params = urllib.parse.urlencode({"q": q, "fields": "files(id,name)", "pageSize": "5",
                                        "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"})
        status, _, data = self._t("GET", f"{API}?{params}", self._auth(), None)
        self._check(status, data, "lookup", "upload_failed")
        hits = [f for f in json.loads(data or b"{}").get("files", []) if f.get("name") == name and f.get("id")]
        return hits[0]["id"] if hits else None
