import hashlib
import io
import sys
import types
import urllib.request

import pytest

from tts import engine
from tts.errors import TtsError


class Resp(io.BytesIO):
    status = 200

    def __enter__(self): return self
    def __exit__(self, *a): return False


class Opener:
    def __init__(self, bodies, status=200, boom=None):
        self.bodies, self.status, self.boom, self.urls = bodies, status, boom, []

    def open(self, req, timeout=0):
        self.urls.append(req.full_url)
        if self.boom:
            raise self.boom
        r = Resp(self.bodies[req.full_url.rsplit("/", 1)[1]])
        r.status = self.status
        return r


def table(**files):
    return {n: (hashlib.sha256(b).hexdigest(), len(b)) for n, b in files.items()}


def test_pinned_constants_are_https_github_and_sha256():
    assert engine.RELEASE.startswith("https://github.com/") and "model-files-v1.0" in engine.RELEASE
    assert engine.ENGINE_VERSION == "0.6.1"
    for sha, size in engine.MODEL_FILES.values():
        assert len(sha) == 64 and int(sha, 16) >= 0 and size > 1_000_000


def test_ensure_model_downloads_verifies_and_is_cached(tmp_path):
    bodies = {"a.bin": b"model-bytes" * 10, "b.bin": b"voices" * 10}
    files = table(**bodies)
    # patch names the function expects
    files = {"kokoro-v1.0.onnx": files["a.bin"], "voices-v1.0.bin": files["b.bin"]}
    op = Opener({"kokoro-v1.0.onnx": bodies["a.bin"], "voices-v1.0.bin": bodies["b.bin"]})
    m, v, secs = engine.ensure_model(str(tmp_path), opener=op, files=files)
    assert open(m, "rb").read() == bodies["a.bin"] and open(v, "rb").read() == bodies["b.bin"] and secs >= 0
    assert len(op.urls) == 2 and all(u.startswith(engine.RELEASE) for u in op.urls)
    op2 = Opener({})
    engine.ensure_model(str(tmp_path), opener=op2, files=files)
    assert op2.urls == []  # verified cache hit: nothing downloaded


def test_sha_mismatch_is_rejected_and_not_kept(tmp_path):
    files = {"kokoro-v1.0.onnx": (hashlib.sha256(b"good").hexdigest(), 4), "voices-v1.0.bin": ("0" * 64, 1)}
    op = Opener({"kokoro-v1.0.onnx": b"evil", "voices-v1.0.bin": b"x"})
    with pytest.raises(TtsError) as e:
        engine.ensure_model(str(tmp_path), opener=op, files=files)
    assert e.value.reason == "model_load_failed"
    assert not (tmp_path / "kokoro-v1.0.onnx").exists()


def test_oversized_download_is_rejected(tmp_path):
    files = {"kokoro-v1.0.onnx": (hashlib.sha256(b"ok").hexdigest(), 2)}
    with pytest.raises(TtsError) as e:
        engine.ensure_model(str(tmp_path), opener=Opener({"kokoro-v1.0.onnx": b"x" * 5000}), files=files)
    assert e.value.reason == "model_load_failed"


def test_network_error_and_http_error_map_to_model_load_failed(tmp_path):
    files = {"kokoro-v1.0.onnx": (hashlib.sha256(b"ok").hexdigest(), 2)}
    with pytest.raises(TtsError) as e:
        engine.ensure_model(str(tmp_path), opener=Opener({}, boom=OSError("down")), files=files)
    assert e.value.reason == "model_load_failed"
    with pytest.raises(TtsError) as e:
        engine.ensure_model(str(tmp_path / "2"), opener=Opener({"kokoro-v1.0.onnx": b"ok"}, status=404), files=files)
    assert e.value.reason == "model_load_failed"


def test_redirects_only_to_github_hosts_over_https():
    h = engine._SafeRedirect()
    req = urllib.request.Request(engine.RELEASE + "voices-v1.0.bin")
    ok = h.redirect_request(req, None, 302, "Found", {}, "https://objects.githubusercontent.com/x/y")
    assert ok is not None and ok.full_url.startswith("https://objects.githubusercontent.com/")
    for bad in ("https://evil.example.com/x", "http://objects.githubusercontent.com/x", "file:///etc/passwd",
                "https://github.com.evil.example/x"):
        with pytest.raises(TtsError):
            h.redirect_request(req, None, 302, "Found", {}, bad)


def test_download_refuses_non_allowlisted_urls(tmp_path):
    for url in ("http://github.com/x", "https://example.com/x", "ftp://github.com/x"):
        with pytest.raises(TtsError):
            engine._download(url, str(tmp_path / "x"), 10)


# ---- Kokoro adapter with a stubbed kokoro_onnx module ----------------------------------------------------------
def stub_module(monkeypatch, cls):
    m = types.ModuleType("kokoro_onnx"); m.Kokoro = cls
    monkeypatch.setitem(sys.modules, "kokoro_onnx", m)


def test_missing_runtime_is_model_load_failed(monkeypatch):
    monkeypatch.setitem(sys.modules, "kokoro_onnx", None)  # makes `import kokoro_onnx` raise ImportError
    with pytest.raises(TtsError) as e:
        engine.KokoroEngine("m", "v")
    assert e.value.reason == "model_load_failed"


def test_model_that_fails_to_load(monkeypatch):
    class K:
        def __init__(self, *a): raise RuntimeError("corrupt model")
    stub_module(monkeypatch, K)
    with pytest.raises(TtsError) as e:
        engine.KokoroEngine("m", "v")
    assert e.value.reason == "model_load_failed" and "corrupt" not in str(e.value)


def test_unknown_voice_is_voice_unsupported(monkeypatch):
    class K:
        def __init__(self, *a): pass
        def get_voices(self): return ["af_heart"]
    stub_module(monkeypatch, K)
    e = engine.KokoroEngine("m", "v")
    assert e.has_voice("af_heart") and not e.has_voice("zz_x")
    with pytest.raises(TtsError) as ex:
        e.synthesize("hello world", "zz_x", 1.0, "en-us")
    assert ex.value.reason == "voice_unsupported"


def test_synthesize_converts_float_samples_to_pcm16(monkeypatch):
    np = pytest.importorskip("numpy")

    class K:
        def __init__(self, *a): pass
        def get_voices(self): return ["af_heart"]
        def create(self, text, voice, speed, lang): return np.array([0.0, 0.5, -0.5, 2.0, -2.0], dtype="float32"), 24000
    stub_module(monkeypatch, K)
    pcm, sr = engine.KokoroEngine("m", "v").synthesize("hello there", "af_heart", 1.0, "en-us")
    assert sr == 24000 and np.frombuffer(pcm, "<i2").tolist() == [0, 16383, -16383, 32767, -32767]  # clipped, no wraparound


def test_synthesis_exception_is_synthesis_failed(monkeypatch):
    pytest.importorskip("numpy")

    class K:
        def __init__(self, *a): pass
        def get_voices(self): return ["af_heart"]
        def create(self, *a, **k): raise RuntimeError("secret script text leaked")
    stub_module(monkeypatch, K)
    with pytest.raises(TtsError) as ex:
        engine.KokoroEngine("m", "v").synthesize("x y z", "af_heart", 1.0, "en-us")
    assert ex.value.reason == "synthesis_failed" and "secret" not in str(ex.value)
