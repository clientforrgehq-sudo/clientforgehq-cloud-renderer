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

## Current status

Phase 1 (manual workflow_dispatch FFmpeg render, encrypted 1-day artifact output) is implemented on a review branch and has not been run. Required secrets (MEDIA_BASE_URL, RENDER_ENCRYPTION_KEY) are not configured and n8n is not connected.
