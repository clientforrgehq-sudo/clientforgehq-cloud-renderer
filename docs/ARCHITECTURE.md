# Architecture (authoritative)

Cloud-only. No laptop, no Docker, no local FFmpeg, no self-hosted runner, $0 (standard GitHub-hosted Ubuntu, public repo).

```
n8n (copy of Starter, M10)                GitHub Actions (this repo)                 private Google Drive
 Build Render Spec -> upload spec.json ------------------------------------------>  spec + assets (inbox)
 dispatch render.yml {request_id, spec_file_id} --> render job: validate -> fetch -> render -> QC -> upload --> output folder
 Data Table job row  <--- notify job: POST {request_id, run_id, run_attempt, conclusion, reason, output_file_id}
 Render Callback workflow -> verify -> Slack "review ready" (Drive link) / failure
 Watchdog (Wait 20 min) -> GET run -> reconcile if no callback
```

## Single source of truth
| Concern | Where |
|---|---|
| Input contract | `renderer/spec.py` (schema_version 1; unknown keys rejected) |
| Render | `renderer/render.py`, `renderer/timeline.py` |
| QC | `renderer/qc.py` |
| Private I/O | `renderer/drive.py` |
| Orchestration | `renderer/pipeline.py`, `renderer/main.py` |
| Callback | `renderer/notify.py` |
| Triggers | `.github/workflows/render.yml` (dispatch only), `render-cancelled.yml (workflow_run reporter), ci.yml` (tests, no secrets) |

## M10 contract mapping
M10 `Build Render Spec` produces `render_spec` with canvas, encode, audio (narration, loudness -14 LUFS / -1 dBTP), safe_zone, shots,
subtitles (cues, burned_in), branding (values_confirmed), cta and `production_allowed`. The renderer consumes a flattened, validated form:

| M10 field | Renderer behaviour |
|---|---|
| `canvas` 1080x1920/30 (720x1280, 24 also allowed) | validated allowlist; output QC checks exact size/fps |
| `shots` | `scenes[]`: `media` (image/video), `typography`, final `cta`; contiguous, frame-exact |
| typography fallback shots | `typography` scenes, and automatic fallback when scene media is unavailable/invalid (recorded in manifest); licence failures never fall back |
| `audio_actual` voiceover (WAV or mp3) | decoded duration is the clock; timeline must match within 0.5 s (`sync_mismatch`) |
| `subtitles` retimed | `timing_basis` must be `measured_audio` or the render is refused; burned in inside `safe_zone` |
| `branding.values_confirmed`, logo, CTA end-card | must be `true`; logo mandatory; last scene must be the single CTA |
| loudness / true peak | two-pass loudnorm; QC +/-2 LU, TP <= target+0.5 |
| `production_allowed` | `approved_for_render` must be `true`, else `not_approved` |
| asset provenance | every asset needs `license` in {owned, licensed, cc0, cc-by(+attribution), ai-generated-own-account} and a `source`; manifest lists them |

Never forwarded: M10 `job.ffmpeg_args` (the renderer accepts no commands). Spec text never reaches argv; it only enters an ASS file after a forbidden-character check.

## Security and fail-closed behaviour
* Public inputs are opaque IDs only; creative content stays in private Drive. Output is uploaded to a private folder with verified name/parent/size/md5; sharing is never changed. No artifacts, no encryption path.
* Order: schema/approval/brand/licence checks run **before any asset download**; nothing is uploaded unless QC passed; manifest uploads before the MP4.
* Failure detail is a fixed enum (`renderer/errors.py`); callbacks and logs carry no content or file names.
* Reruns rejected (run_attempt == 1 in workflow and code). Concurrency is per request: group render-<request_id>, cancel-in-progress false.

## Duplicate dispatch, queueing and lost-job handling (matches the code)

- Output names are deterministic: <request_id>.mp4 and <request_id>.manifest.json. Before rendering, pipeline.py asks Drive (find_output) whether the MP4 already exists in the output folder; if so it returns it (reused) without rendering or uploading. The spec is still fetched and validated first, so an unapproved spec never reuses an output. The manifest is uploaded only if absent, so a retry after a partial upload adds only the missing MP4. The MP4 is only ever uploaded after QC passed.
- A changed spec for an already-rendered request_id will NOT re-render; use a new request_id.
- Concurrency groups are per request_id: they stop two runs of the SAME request rendering at once and stop different requests replacing each other. They are NOT lossless: GitHub keeps one pending run per group, so a third dispatch of one request_id cancels the pending second run before any job starts. Run 1 and the replacing run still report for that request_id, and a successful run 1 output is reused.
- Runs that end without their notify job (cancelled while queued, cancelled by a person, startup_failure) are reported by .github/workflows/render-cancelled.yml: a workflow_run reporter that posts conclusion cancelled (reason cancelled) or failure for the ORIGINAL run id, with the request_id taken from the run title (render plus request_id) after strict validation. It only takes effect once merged to main (workflow_run runs from the default branch). That GitHub emits workflow_run for a run cancelled while pending is an assumption not yet observed here, so the n8n watchdog stays mandatory.
- Callback delivery: 5 attempts, backoff 2/4/8/16 s (cap 30 s), Retry-After honoured up to 60 s, 4xx other than 429 not retried; the notify job has a 10 minute timeout. If delivery still fails the job fails visibly and the watchdog is the backstop.
- Drive reads are restricted to the input folder (GDRIVE_INPUT_FOLDER_ID, flat, must differ from the output folder): a file whose parents do not include it is refused with asset_forbidden before download. Total download budget per render: 400 MB.
- Media containers: images must be plain jpeg/png (ffprobe format image2/png_pipe/jpeg_pipe); narration must be plain mp3 or wav; a mime/codec mismatch is refused.
- Wrong-typed spec JSON is reported as invalid_spec; ids, colours and scene ids reject a trailing newline.
* Secrets are masked; OAuth refresh token exchanged in-process (never argv); HTTPS only, no redirects.

## n8n integration contract (to build in the M10 *copy*)
1. `Prep Render Request`: `request_id` = 16+ random hex; build the spec JSON from M10 output; upload spec + assets to the Drive inbox.
2. `GitHub Dispatch` (`POST .../actions/workflows/render.yml/dispatches`, `ref: main`, inputs `request_id`, `spec_file_id`; use `return_run_details` if available, else match by run title `render <request_id>`). No auto-retry on 5xx/timeouts (could double-dispatch).
3. Data Table row `claimed -> dispatched -> succeeded|failed|cancelled|timed_out`; terminal states immutable. Data Tables have no compare-and-set, so in-flight protection is best-effort; the hard guarantee is the Actions concurrency group.
4. `Render Callback` webhook: Header Auth `X-CFHQ-Token`; ignore `run_attempt > 1` and unknown/duplicate callbacks; confirm via `GET /actions/runs/{id}`; Slack the Drive link.
5. Watchdog: Wait 20 min, if row non-terminal GET the run and reconcile; alert past 40 min, never auto-cancel.
6. Keep `RENDER_WORKER_CONFIGURED = false` until explicitly approved. No Instagram publishing nodes.

Repository secrets: GDRIVE_CLIENT_ID, GDRIVE_CLIENT_SECRET, GDRIVE_REFRESH_TOKEN (scopes drive.readonly + drive.file; consent screen must be In production or the token expires in 7 days), GDRIVE_OUTPUT_FOLDER_ID, GDRIVE_INPUT_FOLDER_ID, N8N_CALLBACK_URL, N8N_CALLBACK_TOKEN.
Known limit: a run queued behind another can be replaced by a newer one and ends `cancelled` without a callback; the watchdog covers it.

## Terminal-state matrix (every accepted request must end in one of these)

- Render succeeded or failed with a reason: the notify job calls back (success needs a verified output id, otherwise it is downgraded to failure).
- Render job cancelled or timed out after starting: the notify job (if: always()) still calls back with the result.
- Run cancelled while queued, replaced, or startup_failure: render-cancelled.yml calls back (after merge to main).
- Callback undeliverable after 5 attempts, or a reporter unavailable: the notify job fails visibly and the n8n watchdog (GET the run, reconcile) must close the request. The watchdog is not built yet, so until it exists such a request can stay non-terminal.
- Dispatcher rules (n8n, not built): claim the request_id row BEFORE dispatching; dispatch each request_id at most once; never auto-retry a dispatch on 5xx or timeout; the row is terminal only on a verified callback for the tracked run id or by watchdog reconciliation; a cancelled callback for a run id the row does not track is informational.
- A failed or cancelled first run publishes nothing a later run could mistake for a result: the MP4 is uploaded last, after QC and the manifest, so a retry of the same request_id re-renders (nothing to reuse) or only completes the missing upload (covered by tests).
