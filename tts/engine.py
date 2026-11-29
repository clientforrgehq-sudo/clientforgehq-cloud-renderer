"""Kokoro TTS engine (kokoro-onnx, CPU, ONNX Runtime) and verified model download.

Pinned: kokoro-onnx 0.6.1 (MIT), Kokoro-82M v1.0 model (Apache-2.0) as published in the kokoro-onnx GitHub release
"model-files-v1.0". The model and voices files are fetched from the two constant URLs below (never from the spec), over
HTTPS, with redirects allowed only to GitHub's release-asset hosts, and are accepted only if their SHA-256 matches the pin.
The Kokoro/numpy imports are lazy so everything else in the package (spec, QC, Drive, callback) runs without them.
"""
from __future__ import annotations

import hashlib
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from .errors import TtsError

ENGINE_NAME = "kokoro-onnx"
ENGINE_VERSION = "0.6.1"
MODEL_VERSION = "Kokoro-82M v1.0 (fp32 ONNX)"
RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
MODEL_FILES = {
    "kokoro-v1.0.onnx": ("7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5", 325_532_387),
    "voices-v1.0.bin": ("bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d", 28_214_398),
}
ALLOWED_HOSTS = {"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
MAX_REDIRECTS = 5


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects only over HTTPS to the GitHub release hosts (assets are served from a CDN host)."""
    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urllib.parse.urlparse(newurl)
        if u.scheme != "https" or u.hostname not in ALLOWED_HOSTS:
            raise TtsError("model_load_failed", "redirect to a disallowed host")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _download(url: str, dest: str, max_bytes: int, opener=None):
    u = urllib.parse.urlparse(url)
    if u.scheme != "https" or u.hostname not in ALLOWED_HOSTS:
        raise TtsError("model_load_failed", "model URL is not an allowed https host")
    opener = opener or urllib.request.build_opener(_SafeRedirect)
    try:
        with opener.open(urllib.request.Request(url, headers={"User-Agent": "cfhq-tts-worker"}), timeout=120) as r:
            if r.status != 200:
                raise TtsError("model_load_failed", f"model download HTTP {r.status}")
            n = 0
            with open(dest, "wb") as f:
                while chunk := r.read(1024 * 1024):
                    n += len(chunk)
                    if n > max_bytes:
                        raise TtsError("model_load_failed", "model download exceeded the expected size")
                    f.write(chunk)
    except TtsError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise TtsError("model_load_failed", f"model download failed: {type(e).__name__}") from e


def ensure_model(model_dir: str, opener=None, files=None) -> tuple[str, str, float]:
    """Download (if absent) and verify the pinned model files. Returns (model_path, voices_path, download_seconds)."""
    files = files or MODEL_FILES
    os.makedirs(model_dir, exist_ok=True)
    t0, paths = time.monotonic(), {}
    for name, (sha, size) in files.items():
        dest = os.path.join(model_dir, name)
        if not (os.path.isfile(dest) and os.path.getsize(dest) == size and _sha256(dest) == sha):
            tmp = dest + ".part"
            _download(RELEASE + name, tmp, int(size * 1.01) + 1024, opener)
            if os.path.getsize(tmp) != size or _sha256(tmp) != sha:
                os.remove(tmp)
                raise TtsError("model_load_failed", f"{name}: size/sha256 does not match the pin")
            os.replace(tmp, dest)
        paths[name] = dest
    return paths["kokoro-v1.0.onnx"], paths["voices-v1.0.bin"], round(time.monotonic() - t0, 3)


class KokoroEngine:
    """synthesize(text, voice, speed) -> (pcm16 mono little-endian bytes, sample_rate)."""

    def __init__(self, model_path: str, voices_path: str):
        try:
            from kokoro_onnx import Kokoro  # lazy: heavy, needs onnxruntime
            self._k = Kokoro(model_path, voices_path)
            self._voices = set(self._k.get_voices())
        except TtsError:
            raise
        except Exception as e:  # noqa: BLE001 - any load failure is one fixed reason
            raise TtsError("model_load_failed", f"model failed to load: {type(e).__name__}") from e

    def has_voice(self, voice: str) -> bool:
        return voice in self._voices

    def synthesize(self, text: str, voice: str, speed: float, lang: str):
        if voice not in self._voices:
            raise TtsError("voice_unsupported", "voice is not present in the loaded voices file")
        try:
            import numpy as np
            samples, sr = self._k.create(text, voice=voice, speed=speed, lang=lang)
            x = np.clip(np.asarray(samples, dtype="float32").reshape(-1), -1.0, 1.0)
            return (x * 32767.0).astype("<i2").tobytes(), int(sr)
        except TtsError:
            raise
        except Exception as e:  # noqa: BLE001
            raise TtsError("synthesis_failed", f"synthesis failed: {type(e).__name__}") from e


def load_engine(model_dir: str):
    """Default engine factory: verified model download + load. Returns (engine, timings)."""
    model, voices, dl = ensure_model(model_dir)
    t = time.monotonic()
    eng = KokoroEngine(model, voices)
    return eng, {"model_download_s": dl, "model_load_s": round(time.monotonic() - t, 3)}
