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

## Required secrets and OAuth scopes

None of these are configured yet. They are set later under repository Settings, Secrets and variables, Actions.

- GDRIVE_CLIENT_ID, GDRIVE_CLIENT_SECRET, GDRIVE_REFRESH_TOKEN: OAuth 2.0 credentials (refresh-token flow) for a Google Cloud OAuth client, used to download the private image and voiceover from Google Drive. Scope: https://www.googleapis.com/auth/drive.readonly (read-only). The workflow never writes to Drive.
- RENDER_AGE_RECIPIENT: age public key used to encrypt the rendered MP4. The matching private key stays with the consumer and is never stored in GitHub or this repository.

Workflow inputs are image_file_id and audio_file_id (Google Drive file IDs). They are visible in the public run page but grant no access without the OAuth credentials. There is no unauthenticated URL fetching. If the OAuth consent screen is in Testing mode, Google expires refresh tokens after 7 days, so set it to In production.

## Current status

Phase 1 and Phase 2A are implemented on a review branch and have not been run: manual workflow_dispatch FFmpeg render, private Google Drive inputs via OAuth, and an age-encrypted 1-day artifact output. No secrets are configured and n8n is not connected.
