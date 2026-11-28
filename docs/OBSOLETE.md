# Obsolete / superseded artifacts

Nothing was deleted from history or from other branches. Status as audited 2026-11-28.

| Artifact | Status | Reason |
|---|---|---|
| `scripts/render.sh` (branch `phase1-render-workflow`) | Removed on `fix/cloud-only-m10-renderer`; still in git history | single image + single MP3 only; no scenes, subtitles, branding, CTA; replaced by `renderer/` |
| `age` encrypted artifact output (`*.mp4.age`, `RENDER_AGE_RECIPIENT`, upload-artifact) | Obsolete | n8n Cloud cannot decrypt age; replaced by verified private-Drive upload |
| Inputs `image_file_id`, `audio_file_id`, `resolution`, `fps`, `duration` | Obsolete | M10 needs a multi-asset spec; public inputs must not carry content |
| Branch `phase1-render-workflow` | Keep until the fix branch is merged, then retire | superseded by `fix/cloud-only-m10-renderer` |
| Any local-worker / Docker / local FFmpeg prototype and "Phase 2" patch files | **Not present in this repo or its branches.** If they exist elsewhere (local disk, Drive, chat attachments) they are out of the architecture and must not be used | cloud-only requirement |
| n8n `M10 Video Renderer (Review Only)` code node | Not changed; to be superseded by the dispatch/callback nodes described in ARCHITECTURE.md | review-only placeholder, `production_allowed=false` |
