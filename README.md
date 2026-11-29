# clientforgehq-cloud-renderer

Generic, cloud-based Reel-rendering worker for the ClientForgeHQ content pipeline.

## Purpose

This repository will hold the generic FFmpeg rendering code and GitHub Actions workflow configuration used to render short-form video (Reels) in the cloud. It contains tooling only, no content.

## Intended architecture

n8n Cloud -> GitHub Actions temporary Ubuntu runner -> FFmpeg -> output delivery -> Slack

n8n Cloud triggers a controlled workflow run. A temporary GitHub-hosted Ubuntu runner executes FFmpeg. The rendered MP4 is delivered to an output location, and a link or file is posted to Slack for human review.

## No laptop or permanent server required

Rendering runs entirely on temporary GitHub-hosted runners. No local machine, local Docker installation, or always-on server is needed.

## Cost target: $0

Only standard GitHub-hosted Ubuntu runners are used (free for public repositories). Paid runners, larger runners, paid services and billing upgrades are strictly prohibited.

## Security principles

No secrets, API keys, tokens or credentials are ever committed to this repository. Any secrets needed later live only in GitHub Actions secrets or the orchestrator.

Triggers are controlled: workflows will not run on pull requests from untrusted sources and will not accept arbitrary shell commands as inputs.

Runners are temporary and discarded after each run.

Private content (scripts, prompts, audio, video, personal data, real render manifests) is kept out of this public repository.

## Architecture, secrets and status

See `docs/ARCHITECTURE.md` (authoritative) and `docs/OBSOLETE.md`.

Secrets (none configured yet): `GDRIVE_CLIENT_ID`, `GDRIVE_CLIENT_SECRET`, `GDRIVE_REFRESH_TOKEN` (scopes drive.readonly + drive.file), `GDRIVE_OUTPUT_FOLDER_ID`, `GDRIVE_INPUT_FOLDER_ID` (the one flat folder the renderer may read from; must differ from the output folder; files elsewhere in Drive are refused), `N8N_CALLBACK_URL`, `N8N_CALLBACK_TOKEN`.

## Current status

Spec-driven multi-scene renderer, private-Drive delivery and authenticated callback are implemented on branch `fix/cloud-only-m10-renderer`, covered by automated tests (`pytest`, run by `ci.yml`). Not merged to `main`, no secrets configured, n8n not connected, no render has run against real Drive.

### Reliability notes

- Concurrency is per `request_id`, so different requests never replace each other. It is not lossless: a third dispatch of the same `request_id` cancels the pending second run before any job starts. Such cancelled-while-queued runs (and startup failures) are reported by `render-cancelled.yml` (a `workflow_run` reporter that works only from `main`), and the n8n watchdog must reconcile anything still non-terminal; the dispatcher must dispatch each `request_id` at most once. A duplicate dispatch of an already-rendered `request_id` reuses the first output (`<request_id>.mp4`); a changed spec needs a new `request_id`.
The callback is retried 5 times with capped backoff (honours Retry-After). Its payload is request_id, run_id, run_attempt, conclusion, reason, source (notify = in-run job, reporter = render-cancelled.yml), output_file_id, ts; the X-CFHQ-Idempotency-Key is request_id:run_id:run_attempt (source is not part of it, so both reporters of one run collapse). The receiver must never let a stale, duplicate, out-of-order or untracked-run callback change a terminal state: see the callback contract in docs/ARCHITECTURE.md. If delivery still fails the notify job fails visibly.
- Drive reads are limited to the input folder (`asset_forbidden` otherwise) and to a 400 MB total download budget per render.

## Cloud TTS worker

A separate `tts.yml` workflow produces approved voiceovers with Kokoro on a hosted runner. See [docs/TTS.md](docs/TTS.md).
