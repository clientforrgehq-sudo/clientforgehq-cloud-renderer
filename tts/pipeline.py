"""End-to-end TTS pipeline: private spec -> validated script -> Kokoro -> normalize -> QC -> private Drive upload.

"drive" is any object with fetch / upload / find_output (the shared renderer Drive client or a test double).
Fail-closed ordering:
  1. spec schema + approval + voice profile + script rules       (before any model download or synthesis)
  2. idempotency check (existing verified output is reused)
  3. model load, synthesis, normalization, measured QC of the FINAL mp3
  4. manifest upload first, MP3 last: the MP3 appearing in Drive means QC passed and the manifest exists
The script is never logged, never written to the manifest and never part of an error message.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import datetime, timezone

from renderer.drive import MAX_SPEC_BYTES
from renderer.errors import RenderError

from . import audio, engine as eng, profiles
from .errors import SpecError, TtsError, from_render
from .spec import validate_spec


def load_spec(drive, spec_file_id: str, request_id: str) -> dict:
    try:
        path = drive.fetch(spec_file_id, "spec", "spec", max_bytes=MAX_SPEC_BYTES)
    except RenderError as e:
        raise from_render(e) from e
    try:
        with open(path, "rb") as f:
            raw = json.loads(f.read().decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise SpecError("spec is not valid UTF-8 JSON") from e
    return validate_spec(raw, request_id)


def mp3_name(request_id: str) -> str:
    return f"{request_id}.mp3"


def qc_name(request_id: str) -> str:
    return f"{request_id}.tts-qc.json"


def _upload(drive, path, name, mime, folder):
    try:
        return drive.upload(path, name, mime, folder)
    except RenderError as e:
        raise from_render(e) from e


def _find(drive, name, folder):
    try:
        return drive.find_output(name, folder)
    except RenderError as e:
        raise from_render(e) from e


def run_pipeline(drive, spec_file_id: str, request_id: str, job_id: str, workdir: str, output_folder_id: str,
                 outdir: str, model_dir: str, engine_factory=eng.load_engine, clock=time.monotonic) -> dict:
    t_start = clock()
    spec = load_spec(drive, spec_file_id, request_id)
    # idempotency: a duplicate dispatch of the same request must not synthesize or upload twice
    existing = _find(drive, mp3_name(request_id), output_folder_id)
    if existing:
        man = _find(drive, qc_name(request_id), output_folder_id)
        if not man:
            raise TtsError("upload_failed", "existing output has no QC manifest")
        return {"output_file_id": existing, "qc_manifest_file_id": man, "reused": True}

    profile = profiles.get(spec["voice_profile"])
    engine, load_t = engine_factory(model_dir)
    t0 = clock()
    pcm, sr = engine.synthesize(spec["script"], profile.voice, profile.speed, profiles.LANG)
    gen_s = round(clock() - t0, 3)

    os.makedirs(outdir, exist_ok=True)
    wav = os.path.join(workdir, "raw.wav")
    out_mp3 = os.path.join(outdir, mp3_name(request_id))
    t1 = clock()
    audio.write_wav(pcm, sr, wav)
    audio.normalize_to_mp3(wav, out_mp3)
    if not os.path.isfile(out_mp3) or os.path.getsize(out_mp3) == 0:
        raise TtsError("audio_empty", "encoder produced an empty file")
    block = audio.run_qc(out_mp3)  # raises TtsError(qc_failed / audio_*) on any failed gate
    proc_s = round(clock() - t1, 3)

    manifest = {
        "worker": "tts", "schema_version": 1, "request_id": request_id, "job_id": job_id,
        "engine": {"name": eng.ENGINE_NAME, "version": eng.ENGINE_VERSION, "model": eng.MODEL_VERSION,
                   "model_sha256": eng.MODEL_FILES["kokoro-v1.0.onnx"][0], "runtime": "onnxruntime-cpu"},
        "voice_profile": spec["voice_profile"], "voice": profile.voice, "speed": profile.speed, "language": profiles.LANG,
        "script_sha256": hashlib.sha256(spec["script"].encode("utf-8")).hexdigest(),
        "script_chars": len(spec["script"]), "script_words": len(spec["script"].split()),
        "timings_s": {**load_t, "generation_s": gen_s, "processing_s": proc_s, "total_s": round(clock() - t_start, 3)},
        "synthesis_sample_rate": sr, "audio": {**block, "format": "mp3", "bitrate": audio.BITRATE},
        "qc_result": "pass", "failure_reason": None,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    man_path = os.path.join(outdir, qc_name(request_id))
    with open(man_path, "w") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)

    # manifest first, MP3 last (uploaded only after QC passed). The manifest is uploaded only if absent.
    man_id = _find(drive, qc_name(request_id), output_folder_id) or _upload(
        drive, man_path, qc_name(request_id), "application/json", output_folder_id)
    mp3_id = _upload(drive, out_mp3, mp3_name(request_id), "audio/mpeg", output_folder_id)
    return {"output_file_id": mp3_id, "qc_manifest_file_id": man_id, "manifest": manifest}
