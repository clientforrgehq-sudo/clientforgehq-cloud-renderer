#!/usr/bin/env bash
# Generic render script. Reads ONLY validated env vars; never evals input.
# Decrypt later with:
#   openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -in X.mp4.enc -out X.mp4 -pass env:RENDER_ENCRYPTION_KEY
set -euo pipefail
umask 077

fail() { echo "ERROR: $*" >&2; exit 1; }

# ---- 1. Validate inputs (strict allowlists) ----
[[ "${REQUEST_ID:-}" =~ ^[A-Za-z0-9_-]{1,64}$ ]] || fail "invalid request_id"
[[ "${SOURCE_REF:-}" =~ ^[A-Za-z0-9_-]{1,64}$ ]] || fail "invalid source_ref"
case "${RESOLUTION:-}" in 1080x1920|720x1280) ;; *) fail "unsupported resolution" ;; esac
case "${FPS:-}" in 24|30) ;; *) fail "unsupported fps" ;; esac
[[ "${DURATION:-}" =~ ^[1-9][0-9]?$ ]] && (( DURATION <= 60 )) || fail "duration must be 1-60"

# ---- 2. Require secrets (never printed); fail closed if absent ----
[[ -n "${MEDIA_BASE_URL:-}" ]] || fail "MEDIA_BASE_URL secret not configured"
[[ "$MEDIA_BASE_URL" == https://* ]] || fail "MEDIA_BASE_URL must be https"
[[ -n "${RENDER_ENCRYPTION_KEY:-}" ]] || fail "RENDER_ENCRYPTION_KEY secret not configured"
echo "::add-mask::$MEDIA_BASE_URL"

# ---- 3. Unique job ID and private work dir ----
JOB_ID="$(date -u +%Y%m%dT%H%M%SZ)-${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}-$REQUEST_ID"
WORK="$(mktemp -d "${RUNNER_TEMP:?}/render.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
OUT="$PWD/out"; mkdir -p "$OUT"
W="${RESOLUTION%x*}"; H="${RESOLUTION#*x}"
echo "job_id=$JOB_ID" >> "${GITHUB_OUTPUT:?}"
echo "Job: $JOB_ID ($RESOLUTION, ${FPS}fps, ${DURATION}s)"

# ---- 4. Fetch fixed-name inputs from the private store ----
fetch() {
  curl --fail --silent --show-error --proto '=https' --tlsv1.2 --max-redirs 0 \
    --max-filesize 104857600 --max-time 120 \
    -o "$WORK/$1" "${MEDIA_BASE_URL%/}/$SOURCE_REF/$1" || fail "could not fetch $1"
}
fetch image.jpg
fetch audio.mp3

# ---- 5. Validate media with ffprobe ----
probe() { ffprobe -v error -protocol_whitelist file -select_streams "$1" -show_entries "$2" -of csv=s=x:p=0 "$3"; }
IMG_CODEC="$(probe v:0 stream=codec_name "$WORK/image.jpg")"
[[ "$IMG_CODEC" == "mjpeg" || "$IMG_CODEC" == "png" ]] || fail "image must be jpeg or png"
IMG_DIM="$(probe v:0 stream=width,height "$WORK/image.jpg")"
IW="${IMG_DIM%x*}"; IH="${IMG_DIM#*x}"
(( IW >= 256 && IW <= 4096 && IH >= 256 && IH <= 4096 )) || fail "image dimensions out of range"
[[ "$(probe a:0 stream=codec_name "$WORK/audio.mp3")" == "mp3" ]] || fail "audio must be mp3"
A_DUR="$(probe a:0 stream=duration "$WORK/audio.mp3" || true)"
[[ -n "$A_DUR" && "$A_DUR" != "N/A" ]] || A_DUR="$(ffprobe -v error -protocol_whitelist file -show_entries format=duration -of csv=p=0 "$WORK/audio.mp3")"
awk -v d="$A_DUR" 'BEGIN{exit !(d>0 && d<=300)}' || fail "audio duration out of range"

# ---- 6. Render (fixed argv, no shell interpolation of input) ----
ffmpeg -nostdin -hide_banner -loglevel error -protocol_whitelist file \
  -loop 1 -framerate "$FPS" -i "$WORK/image.jpg" -i "$WORK/audio.mp3" \
  -t "$DURATION" \
  -vf "scale=${W}:${H}:force_original_aspect_ratio=increase,crop=${W}:${H},format=yuv420p" \
  -c:v libx264 -preset veryfast -crf 23 -r "$FPS" -c:a aac -b:a 128k \
  -movflags +faststart "$WORK/render.mp4"

# ---- 7. Validate output ----
[[ "$(probe v:0 stream=width,height "$WORK/render.mp4")" == "${W}x${H}" ]] || fail "output dimensions mismatch"
O_DUR="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$WORK/render.mp4")"
awk -v d="$O_DUR" -v m="$DURATION" 'BEGIN{exit !(d>0 && d<=m+1)}' || fail "output duration out of range"

# ---- 8. Encrypt; only ciphertext leaves the runner ----
openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt \
  -in "$WORK/render.mp4" -out "$OUT/$JOB_ID.mp4.enc" -pass env:RENDER_ENCRYPTION_KEY
echo "Encrypted output ready."
