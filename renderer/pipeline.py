"""End-to-end pipeline: private spec -> validated assets -> render -> QC -> private Drive upload.

"drive" is any object with fetch(file_id, kind, base, max_bytes) / upload(path, name, mime, folder_id)
and a "mimes" dict (the real Drive client or a test double). Fail-closed ordering:
  1. spec schema + approval + brand + licence/provenance  (no network beyond the spec itself)
  2. narration validated and measured (decoded)           -> sync check against the timeline
  3. logo validated (required); scene media validated     -> only fetch/probe failures may fall back
  4. render, QC, upload with verification
"""
from __future__ import annotations

import json
import os

from .drive import MAX_SPEC_BYTES
from .errors import RenderError, SpecError
from .media import validate_image, validate_narration, validate_video
from .qc import run_qc
from .render import render_video
from .spec import SYNC_TOL_S, validate_spec


def load_spec(drive, spec_file_id: str, request_id: str) -> dict:
    path = drive.fetch(spec_file_id, "spec", "spec", max_bytes=MAX_SPEC_BYTES)
    try:
        with open(path, "rb") as f:
            raw = json.loads(f.read().decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise SpecError("spec is not valid UTF-8 JSON") from e
    return validate_spec(raw, request_id)


def run_pipeline(drive, spec_file_id: str, request_id: str, job_id: str, workdir: str,
                 output_folder_id: str, outdir: str) -> dict:
    spec = load_spec(drive, spec_file_id, request_id)  # licence/approval/brand failures stop here
    assets = spec["assets"]
    # idempotency: a retried or duplicate dispatch of the same request must not render or upload twice
    existing = drive.find_output(f"{request_id}.mp4", output_folder_id)
    if existing:
      return {"output_file_id": existing, "manifest": None, "reused": True}

    # narration (mp3 or WAV): decoded duration is the clock for the whole timeline
    nar = assets[spec["audio"]["narration_asset"]]
    nar_path = drive.fetch(nar["file_id"], "audio", "narration")
    nar_dur = validate_narration(nar_path, drive.mimes[nar["file_id"]])
    if abs(spec["total_duration_s"] - nar_dur) > SYNC_TOL_S:
        raise RenderError("sync_mismatch", f"timeline {spec['total_duration_s']:.2f}s vs narration {nar_dur:.2f}s")

    # logo is mandatory brand input: no fallback
    logo = assets[spec["branding"]["logo_asset"]]
    logo_path = drive.fetch(logo["file_id"], "image", "logo")
    validate_image(logo_path, drive.mimes[logo["file_id"]])

    # scene media: unavailable/invalid media falls back to a typography scene (recorded in the manifest)
    scene_media, fallback_reasons = {}, {}
    for s in spec["scenes"]:
        if s["type"] != "media":
            continue
        a = assets[s["asset"]]
        try:
            p = drive.fetch(a["file_id"], a["kind"], f"media_{s['id']}")
            if a["kind"] == "image":
                validate_image(p, drive.mimes[a["file_id"]])
            else:
                validate_video(p)
            scene_media[s["id"]] = (p, a["kind"])
        except RenderError as e:
            if e.reason in ("auth_failed", "drive_quota") or not s["fallback_on_error"]:
                raise
            if e.reason not in ("asset_unavailable", "asset_invalid"):
                raise
            fallback_reasons[s["id"]] = e.reason

    os.makedirs(outdir, exist_ok=True)
    out_mp4 = os.path.join(outdir, f"{request_id}.mp4")
    r = render_video(spec, nar_path, nar_dur, logo_path, scene_media, workdir, out_mp4)
    qc = run_qc(out_mp4, r["video"], spec, nar_dur)

    manifest = {
        "job_id": job_id, "request_id": request_id, "schema_version": 1,
        "duration_s": nar_dur, "scenes": len(spec["scenes"]), "fallback_scenes": fallback_reasons,
        "qc": qc,
        "provenance": [{"asset": k, "kind": v["kind"], "license": v["license"], "source": v["source"],
                        "attribution": v["attribution"]} for k, v in sorted(assets.items())],
    }
    man_path = os.path.join(outdir, f"{request_id}.manifest.json")
    with open(man_path, "w") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)

    # upload manifest first, MP4 last: the MP4 appearing in Drive means QC passed and the manifest exists
    if not drive.find_output(f"{request_id}.manifest.json", output_folder_id):
      drive.upload(man_path, f"{request_id}.manifest.json", "application/json", output_folder_id)
    file_id = drive.upload(out_mp4, f"{request_id}.mp4", "video/mp4", output_folder_id)
    return {"output_file_id": file_id, "manifest": manifest}
