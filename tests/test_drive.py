import hashlib
import json

import pytest

from renderer import drive as D
from renderer.errors import RenderError


class T:
    """Scripted transport keyed by (method, url-prefix)."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, method, url, headers, body, stream_to=None, max_bytes=None, timeout=120):
        self.calls.append((method, url, headers, body))
        for (m, prefix), resp in self.routes:
            if m == method and url.startswith(prefix):
                status, hdrs, data = resp(url, body, stream_to) if callable(resp) else resp
                return status, hdrs, data
        raise AssertionError(f"unexpected {method} {url}")


def tok():
    return ("POST", D.TOKEN_URL), (200, {}, json.dumps({"access_token": "t" * 40}).encode())


def meta(**kw):
    m = {"mimeType": "image/png", "size": "5", "md5Checksum": hashlib.md5(b"hello").hexdigest(),
         "trashed": False, "capabilities": {"canDownload": True}}
    m.update(kw)
    return (200, {}, json.dumps(m).encode())


def routes_for(meta_resp, content=b"hello", status=200):
    def dl(url, body, stream_to):
        if status == 200:
            open(stream_to, "wb").write(content)
        return status, {}, b""
    return [tok(), (("GET", D.API), lambda url, b, s: dl(url, b, s) if "alt=media" in url else meta_resp)]


def mk(tmp_path, routes):
    t = T(routes)
    return D.Drive("cid-0123456789", "sec-0123456789", "rt-0123456789", str(tmp_path), transport=t), t


def test_fetch_ok_verifies_and_uses_bearer(tmp_path):
    d, t = mk(tmp_path, routes_for(meta()))
    p = d.fetch("file_id_000000", "image", "img")
    assert open(p, "rb").read() == b"hello" and p.endswith("img.png")
    assert all(c[2].get("Authorization", "").startswith("Bearer ") for c in t.calls[1:])
    assert d.mimes["file_id_000000"] == "image/png"


@pytest.mark.parametrize("m,reason", [
    (meta(mimeType="text/html"), "asset_invalid"),
    (meta(trashed=True), "asset_unavailable"),
    (meta(capabilities={"canDownload": False}), "asset_unavailable"),
    (meta(size="0"), "asset_invalid"),
    (meta(size="999999999999"), "asset_invalid"),
])
def test_fetch_rejects_bad_metadata(tmp_path, m, reason):
    d, _ = mk(tmp_path, routes_for(m))
    with pytest.raises(RenderError) as e:
        d.fetch("file_id_000000", "image", "img")
    assert e.value.reason == reason


def test_fetch_detects_size_and_md5_mismatch(tmp_path):
    d, _ = mk(tmp_path, routes_for(meta(size="4")))
    with pytest.raises(RenderError, match="size"):
        d.fetch("file_id_000000", "image", "img")
    d, _ = mk(tmp_path, routes_for(meta(md5Checksum="0" * 32)))
    with pytest.raises(RenderError, match="md5"):
        d.fetch("file_id_000000", "image", "img")


def test_quota_and_auth_classification(tmp_path):
    quota = (403, {}, json.dumps({"error": {"errors": [{"reason": "rateLimitExceeded"}]}}).encode())
    d, _ = mk(tmp_path, [tok(), (("GET", D.API), quota)])
    with pytest.raises(RenderError) as e:
        d.fetch("file_id_000000", "image", "img")
    assert e.value.reason == "drive_quota"
    d, _ = mk(tmp_path, [tok(), (("GET", D.API), (429, {}, b"{}"))])
    with pytest.raises(RenderError) as e:
        d.fetch("file_id_000000", "image", "img")
    assert e.value.reason == "drive_quota"
    d, _ = mk(tmp_path, [tok(), (("GET", D.API), (401, {}, b"{}"))])
    with pytest.raises(RenderError) as e:
        d.fetch("file_id_000000", "image", "img")
    assert e.value.reason == "auth_failed"


def test_token_failure(tmp_path):
    d, _ = mk(tmp_path, [(("POST", D.TOKEN_URL), (400, {}, b"{}"))])
    with pytest.raises(RenderError) as e:
        d.fetch("file_id_000000", "image", "img")
    assert e.value.reason == "auth_failed"


def _upload_routes(**override):
    def up(url, body, _):
        assert b'"parents": ["folder_id_000"]' in body and b"video/mp4" in body
        res = {"id": "new_id_000000", "name": "j.mp4", "parents": ["folder_id_000"], "size": "5",
               "md5Checksum": hashlib.md5(b"hello").hexdigest()}
        res.update(override)
        return 200, {}, json.dumps(res).encode()
    return [tok(), (("POST", D.UPLOAD), up)]


def test_upload_verified(tmp_path):
    f = tmp_path / "j.mp4"; f.write_bytes(b"hello")
    d, t = mk(tmp_path, _upload_routes())
    assert d.upload(str(f), "j.mp4", "video/mp4", "folder_id_000") == "new_id_000000"
    assert "supportsAllDrives=true" in t.calls[-1][1]
    assert not any("permissions" in c[1] for c in t.calls)  # never changes sharing


@pytest.mark.parametrize("bad", [{"name": "other.mp4"}, {"parents": ["elsewhere"]}, {"size": "6"}, {"md5Checksum": "x"}])
def test_upload_verification_failures(tmp_path, bad):
    f = tmp_path / "j.mp4"; f.write_bytes(b"hello")
    d, _ = mk(tmp_path, _upload_routes(**bad))
    with pytest.raises(RenderError) as e:
        d.upload(str(f), "j.mp4", "video/mp4", "folder_id_000")
    assert e.value.reason == "upload_failed"


def test_default_transport_refuses_plain_http():
    with pytest.raises(RenderError):
        D.default_transport("GET", "http://example.com/x", {}, None)
