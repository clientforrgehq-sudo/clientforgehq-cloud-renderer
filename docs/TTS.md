# Cloud TTS worker (Phase I)

n8n -> GitHub Actions `workflow_dispatch` (`tts.yml`) -> temporary `ubuntu-24.04` runner -> Kokoro TTS (CPU) -> audio QC ->
private Google Drive -> callback to n8n. No VPS, no laptop, no paid API, no GPU. The render workflow (`render.yml`) and
`renderer/` code are not modified; the worker reuses `renderer.drive.Drive`, `renderer.notify.post` and the ID regexes.

## Dispatch contract

Inputs (opaque IDs only; no script, prompt or audio ever appears in inputs or logs):

| input | rule |
|---|---|
| `request_id` | `^[A-Za-z0-9_-]{16,64}$`; must equal `request_id` inside the spec |
| `spec_file_id` | Drive file ID of a JSON spec inside the private **input** folder (the shared client refuses any other folder) |

Spec (`schema_version` 1, exactly these keys, unknown keys rejected):

```json
{"schema_version": 1, "request_id": "...", "approved_for_tts": true,
 "voice_profile": "warm_professional", "output_format": "mp3", "script": "..."}
```

Validation order: shape, schema version, request-id match, `approved_for_tts is True`, profile allow-list, format allow-list
(`mp3` only), script (5-1200 chars, <=220 words, no placeholders/URLs/markup characters). Errors never echo script text.
Raw Kokoro voice IDs, speeds or any model parameter cannot be supplied; the profile name maps to a fixed voice and speed.
The worker never rewrites the script.

## Voice profiles (fixed mapping)

| profile | voice | speed |
|---|---|---|
| `warm_professional` (default) | `af_heart` | 1.0 |
| `conversational` | `af_bella` | 1.0 |
| `confident_marketing` | `am_michael` | 1.0 |
| `natural_american` | `af_nicole` | 1.1 |

**Status: provisional.** The mapping was chosen from measured pace/peak data and a lexical-fidelity check across 14 voices, but
the assistant that built this cannot listen to audio. A human listening pass on the four sample MP3s is required before the
mapping is treated as approved; changing it is a one-line edit in `tts/profiles.py` (the profile *names* stay stable).

## Engine

`kokoro-onnx==0.6.1` + `onnxruntime` (CPU) + `numpy`; no torch. Dependencies are hash-locked in `requirements-tts.txt` and
installed with `pip --require-hashes`. Model files come from the pinned `thewh1teagle/kokoro-onnx` release `model-files-v1.0`
and are verified by SHA-256 and size before use (HTTPS, GitHub hosts only, redirects re-checked):

- `kokoro-v1.0.onnx` 325,532,387 B, `7d5df8ec...a6c5`
- `voices-v1.0.bin` 28,214,398 B, `bca610b8...f7d`

Licensing: Kokoro-82M weights are Apache-2.0 (commercial use permitted); kokoro-onnx is MIT. `phonemizer` and `espeak-ng`
are GPL components used as library/tool dependencies on the ephemeral runner; the generated audio is not a derivative work of
them, but this should be confirmed with counsel if the pipeline is ever distributed as a product.

## Audio chain and QC

Kokoro PCM16 24 kHz -> WAV -> gentle leveler -> two-pass linear loudnorm -> **mono 48 kHz MP3, 128 kbps**. No music.

QC gates (measured on the final MP3, any failure fails the run and nothing is uploaded): integrated loudness -16 LUFS +/-1.0,
true peak <= -1.5 dBTP, duration 1-60 s, valid MP3 / sample rate / channels, non-empty and not silent, leading silence <= 1.2 s,
trailing <= 2.0 s, inner pauses <= 2.0 s (-45 dB, 0.35 s).

## Outputs and verification

Uploaded to the private **output** folder with the shared verified-upload path (name, parent, size, md5 checked):

1. `<request_id>.tts-qc.json` - machine-readable QC manifest (request ID, engine/version, profile and voice, timings, duration,
   sample rate, channels, LUFS, true peak, silence data, `qc_result`, `failure_reason`, script SHA-256 and counts - never the script).
2. `<request_id>.mp3` - uploaded **last**, so its existence implies QC passed and the manifest exists.

Re-dispatching the same `request_id` reuses a verified existing pair without synthesizing again. Success is only reported when
both files are uploaded and verified.

## Callback

Same transport and idempotency key (`request_id:run_id:run_attempt`) as the render callback via `renderer.notify.post`.
Payload is exactly: `request_id, run_id, run_attempt, conclusion, reason, output_file_id, qc_manifest_file_id`.

Differences from the render payload (receiver compatibility must be confirmed before activating any n8n flow): no `source`/`ts`
fields, an extra `qc_manifest_file_id`, and a TTS-specific `reason` set (see `tts/errors.py`). A `success` without both IDs and
reason `ok` is downgraded to `failure/unexpected`. Missing callback secrets fail the notify job visibly.

## Security properties

`contents: read` only; actions pinned to SHAs; no `${{ }}` in `run:`; secrets only via `env`; per-request concurrency; reruns
rejected; no shell strings (ffmpeg via argv lists); the only network fetch is the SHA-pinned model download; Drive access is
limited by the existing input/output folder rules.

## Cost and performance

Standard GitHub-hosted runner minutes only (free quota; 1 minute billed granularity). Measured in the build sandbox (CPU,
fp32 ONNX): model load ~0.9 s, real-time factor ~0.65 (12.5 s of audio in ~8 s), post-processing ~0.8 s, model download 4.7 s.
Runner cold-start, dependency install, RAM/CPU and total minutes per voiceover are **recorded from the controlled GitHub Actions
run** (see the PR); expected ~2-3 billed minutes per short voiceover.

## Limitations

- Voice mapping is provisional until audited by ear.
- No separate reporter for runs cancelled while queued (the n8n watchdog is the backstop).
- Callback schema differs from render (above); n8n receiver is untested here.
- English (`en-us`) only.
- GPL phonemizer/espeak-ng note above.
