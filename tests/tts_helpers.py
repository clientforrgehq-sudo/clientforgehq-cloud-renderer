"""Shared doubles for the TTS tests: synthetic PCM, a fake engine and a fake engine factory (no model, no network)."""
import array
import json
import math
import os

from renderer.errors import RenderError
from tts.errors import TtsError

REQ = "cfhq-tts-test-0000000001"          # 24 chars
SPEC_ID = "spec_file_id_0000"
OUT_FOLDER = "output_folder_0000"
SCRIPT = "ClientForgeHQ helps local businesses get found on Google. Book your free digital audit today."
SR = 24000


def tone(seconds, amp=0.5, sr=SR):
    n = int(seconds * sr)
    a = array.array("h", (int(32767 * amp * math.sin(2 * math.pi * 180 * i / sr) * (0.6 + 0.4 * math.sin(2 * math.pi * 3 * i / sr)))
                          for i in range(n)))
    return a.tobytes()


def silence(seconds, sr=SR):
    return bytes(int(seconds * sr) * 2)


class FakeEngine:
    def __init__(self, pcm=None, error=None, sr=SR):
        self.pcm = tone(5.0) if pcm is None else pcm
        self.error, self.sr, self.calls = error, sr, []

    def synthesize(self, text, voice, speed, lang):
        self.calls.append((voice, speed, lang))   # never record the text
        if self.error:
            raise self.error
        return self.pcm, self.sr


def factory_for(engine=None, error=None):
    state = {"calls": 0}

    def factory(model_dir):
        state["calls"] += 1
        if error:
            raise error
        return engine or FakeEngine(), {"model_download_s": 0.0, "model_load_s": 0.0}
    factory.state = state
    return factory


def good_spec(**over):
    s = {"schema_version": 1, "request_id": REQ, "approved_for_tts": True, "voice_profile": "warm_professional",
         "output_format": "mp3", "script": SCRIPT}
    s.update(over)
    return s


def make_drive(tmp_path, spec_obj, cls=None, spec_mime="application/json"):
    from tests.conftest import FakeDrive
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    sp = tmp_path / "spec.json"
    sp.write_text(spec_obj if isinstance(spec_obj, str) else json.dumps(spec_obj))
    return (cls or FakeDrive)(str(work), {SPEC_ID: (str(sp), spec_mime)}), str(work)


def run(tmp_path, spec_obj=None, engine=None, factory=None, drive_cls=None, request_id=REQ):
    from tts import pipeline
    drive, work = make_drive(tmp_path, good_spec() if spec_obj is None else spec_obj, drive_cls)
    f = factory or factory_for(engine)
    out = os.path.join(work, "out")
    res = pipeline.run_pipeline(drive, SPEC_ID, request_id, "job-1", work, OUT_FOLDER, out, str(tmp_path / "model"),
                                engine_factory=f)
    return res, drive, f


def reason_of(fn, *a, **k):
    try:
        fn(*a, **k)
    except TtsError as e:
        return e.reason
    raise AssertionError("expected TtsError")
