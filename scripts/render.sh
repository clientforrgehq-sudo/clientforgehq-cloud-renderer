#!/usr/bin/env bash
# Generic render script. Reads ONLY validated env vars; never evals input.
#
# Output is encrypted with age (authenticated encryption, ChaCha20-Poly1305) to a
# PUBLIC recipient key. The runner can encrypt but never decrypt.
#
# Secure decryption handoff (done by the consumer, e.g. n8n, in a later phase):
#   1. Generate a key pair once, offline:  age-keygen -o key.txt
#      Put ONLY the public key (age1...) in the GitHub secret RENDER_AGE_RECIPIENT.
#      Keep key.txt only in the consumer's private credential store; never in this repo.
#   2. Download the run artifact (render-<job_id>) via the GitHub API using a
#      fine-grained token limited to this repo with Actions: read.
#   3. Decrypt:  age -d -i key.txt -o render.mp4 <job_id>.mp4.age
#      age authenticates every chunk; any tampering or wrong key makes it exit
#      non-zero. Discard any output on failure and never use a partial file.
#   4. Delete the plaintext and key material from the consumer after delivery.
#
# Audio duration is measured by DECODING (not container metadata), so encoder
# delay/padding and missing VBR headers do not cause false rejections.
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
[[ "${RENDER_AGE_RECIPIENT:-}" =~ ^age1[a-z0-9]{58}$ ]] || fail "RENDER_AGE_RECIPIENT secret missing or not a valid age public key"
echo "::add-mask::$MEDIA_BASE_URL"

# ---- 3. Unique job ID and private work dir ----
JOB_ID="$(date -u +%Y%m%dT%H%M%SZ)-${GITHUB_RUN_ID:?}-${GITHUB_RUN_ATTEMPT:?}-$REQUEST_ID"
WORK="$(mktemp -d "${RUNNER_TEMP:?}/render.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
OUT="$PWD/out"; mkdir -p "$OUT"
W="${RESOLUTION%x*}"; H="${RESOLUTION#*x}"
echo "job_id=$JOB_ID" >> "${GITHUB_OUTPUT:?}"
echo "Job: $JOB_ID ($RESOLUTION, ${FPS}fps, ${DURATION}s)"

# Tolerances (seconds)
REQ_TOL=0.5     # source voiceover vs requested duration
PAD_TOL=0.10    # AAC/MP3 encoder delay + padding between source and output audio
TAIL_DB=-50     # trailing audio beyond the output end must be quieter than this

# ---- 4. Fetch fixed-name inputs from the private store ----
fetch() {
  curl --fail --silent --show-error --proto '=https' --tlsv1.2 --max-redirs 0 \
    --max-filesize 104857600 --max-time 120 \
    -o "$WORK/$1" "${MEDIA_BASE_URL%/}/$SOURCE_REF/$1" || fail "could not fetch $1"
}
fetch image.jpg
fetch audio.mp3

# ---- 5. Validate media ----
probe() { ffprobe -v error -protocol_whitelist file -select_streams "$1" -show_entries "$2" -of csv=s=x:p=0 "$3"; }
# Exact decoded audio duration in seconds (gapless-aware).
decoded_duration() {
  ffmpeg -nostdin -v error -protocol_whitelist file -i "$1" -vn -f null -progress pipe:1 -nostats - \
    | awk -F= '$1=="out_time_us" && $2 ~ /^[0-9]+$/ {t=$2} END{printf "%.3f", t/1e6}'
}
IMG_CODEC="$(probe v:0 stream=codec_name "$WORK/image.jpg")"
[[ "$IMG_CODEC" == "mjpeg" || "$IMG_CODEC" == "png" ]] || fail "image must be jpeg or png"
IMG_DIM="$(probe v:0 stream=width,height "$WORK/image.jpg")"
IW="${IMG_DIM%x*}"; IH="${IMG_DIM#*x}"
(( IW >= 256 && IW <= 4096 && IH >= 256 && IH <= 4096 )) || fail "image dimensions out of range"
[[ "$(probe a:0 stream=codec_name "$WORK/audio.mp3")" == "mp3" ]] || fail "audio must be mp3"
A_DUR="$(decoded_duration "$WORK/audio.mp3")"

# Voiceover must match the requested duration (no truncation, no silent tail).
awk -v d="$A_DUR" -v m="$DURATION" -v t="$REQ_TOL" 'BEGIN{ x=d-m; if (x<0) x=-x; exit !(d>0 && x<=t) }' \
  || fail "audio duration ($A_DUR s) must match requested duration ($DURATION s) within ${REQ_TOL}s; refusing to truncate or pad"

# ---- 6. Render (fixed argv, no shell interpolation of input) ----
# No -t: output length follows the audio (-shortest ends the looped image with the audio).
ffmpeg -nostdin -hide_banner -loglevel error -protocol_whitelist file \
  -loop 1 -framerate "$FPS" -i "$WORK/image.jpg" -i "$WORK/audio.mp3" \
  -vf "scale=${W}:${H}:force_original_aspect_ratio=increase,crop=${W}:${H},format=yuv420p" \
  -c:v libx264 -preset veryfast -crf 23 -r "$FPS" -c:a aac -b:a 128k \
  -shortest -movflags +faststart "$WORK/render.mp4"

# ---- 7. Validate output: dimensions, and audio fully preserved ----
[[ "$(probe v:0 stream=width,height "$WORK/render.mp4")" == "${W}x${H}" ]] || fail "output dimensions mismatch"
O_DUR="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$WORK/render.mp4")"
OA_DUR="$(decoded_duration "$WORK/render.mp4")"
awk -v o="$O_DUR" -v a="$A_DUR" -v t="$REQ_TOL" 'BEGIN{ x=o-a; if (x<0) x=-x; exit !(x<=t) }' \
  || fail "video length ($O_DUR s) does not match voiceover ($A_DUR s)"
# No silent tail: output audio may not run longer than source by more than padding.
awk -v oa="$OA_DUR" -v a="$A_DUR" -v t="$PAD_TOL" 'BEGIN{ exit !(oa-a<=t) }' \
  || fail "output audio ($OA_DUR s) is longer than voiceover ($A_DUR s): silent tail"
# No truncation: any source audio beyond the output end must be inaudible.
if awk -v oa="$OA_DUR" -v a="$A_DUR" 'BEGIN{ exit !(a-oa>0.01) }'; then
  awk -v oa="$OA_DUR" -v a="$A_DUR" -v t="$PAD_TOL" 'BEGIN{ exit !(a-oa<=t) }' \
    || fail "output audio ($OA_DUR s) is shorter than voiceover ($A_DUR s): truncated"
  # Fail closed: if the discarded audio cannot be measured, the run fails.
  if ! TAIL_OUT="$(ffmpeg -nostdin -hide_banner -loglevel info -protocol_whitelist file -ss "$OA_DUR" -i "$WORK/audio.mp3" -vn -af volumedetect -f null - 2>&1)"; then
    fail "could not analyse discarded voiceover audio"
  fi
  TAIL_MAX="$(printf '%s\n' "$TAIL_OUT" | awk '/max_volume:/{print $5}' | tail -n 1)"
  [[ "$TAIL_MAX" == "-inf" || "$TAIL_MAX" =~ ^-?[0-9]+(\.[0-9]+)?$ ]] \
    || fail "could not measure the voiceover audio discarded at the end of the output"
  if [[ "$TAIL_MAX" != "-inf" ]]; then
    awk -v v="$TAIL_MAX" -v lim="$TAIL_DB" 'BEGIN{ exit !(v<=lim) }' \
      || fail "audible voiceover content (max ${TAIL_MAX} dB) lost at the end of the output"
  fi
fi

# ---- 8. Encrypt (authenticated, age); only ciphertext leaves the runner ----
age -r "$RENDER_AGE_RECIPIENT" -o "$OUT/$JOB_ID.mp4.age" "$WORK/render.mp4"
echo "Encrypted output ready."
