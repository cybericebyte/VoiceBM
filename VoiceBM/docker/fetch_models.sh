#!/usr/bin/env bash
# =============================================================================
# Fetch the ONNX models VoiceBM needs into $VOICEBM_MODEL_DIR.
#
# Idempotent: anything already present is left alone, so this is safe to run on
# every container start. Several containers share the models volume and may run
# this concurrently, so each download goes to a temp file and is renamed into
# place — a partially-written model is never visible under its real name.
#
# Speaker model choice (see also voicebm_models.MODEL_NOTES):
#
#   wespeaker_en_voxceleb_resnet34_LM.onnx    27MB   default — best size/accuracy
#   wespeaker_en_voxceleb_resnet293_LM.onnx  114MB   best English accuracy
#   wespeaker_en_voxceleb_CAM++_LM.onnx       29MB
#   3dspeaker_speech_eres2netv2_sv_zh-cn...   71MB   strongest for Mandarin
#   nemo_en_titanet_small.onnx                40MB   VoiceBM's old default
#
# Override with VOICEBM_SPEAKER_MODEL. Changing the speaker model invalidates
# your enrollment gallery — the embedding spaces are unrelated, and the
# dimensions usually differ too. Re-enroll after a switch. (identify_speaker
# detects the dimension mismatch and refuses to match rather than returning
# nonsense, so a forgotten re-enrol fails loudly.)
# =============================================================================
set -uo pipefail

MODEL_DIR="${VOICEBM_MODEL_DIR:-/models}"
SPEAKER_MODEL="${VOICEBM_SPEAKER_MODEL:-wespeaker_en_voxceleb_resnet34_LM.onnx}"

SPEAKER_BASE="https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models"
VAD_URL="https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"

mkdir -p "${MODEL_DIR}"

fetch() {  # fetch <url> <dest>
    local url="$1" dest="$2" tmp
    if [[ -s "${dest}" ]]; then
        echo "[models] have $(basename "${dest}")"
        return 0
    fi
    tmp="${dest}.$$.part"
    echo "[models] downloading $(basename "${dest}")"
    if curl -fsSL --retry 3 --retry-delay 2 -o "${tmp}" "${url}"; then
        mv -f "${tmp}" "${dest}"
        echo "[models] ok $(basename "${dest}") ($(stat -c%s "${dest}") bytes)"
    else
        rm -f "${tmp}"
        echo "[models] FAILED ${url}" >&2
        return 1
    fi
}

rc=0

# The speaker model may be an absolute path (a model you mounted yourself), in
# which case there is nothing to download.
if [[ "${SPEAKER_MODEL}" == /* ]]; then
    echo "[models] speaker model is an explicit path: ${SPEAKER_MODEL}"
    [[ -s "${SPEAKER_MODEL}" ]] || { echo "[models] ...but it does not exist" >&2; rc=1; }
else
    fetch "${SPEAKER_BASE}/${SPEAKER_MODEL}" "${MODEL_DIR}/${SPEAKER_MODEL}" || rc=1
fi

fetch "${VAD_URL}" "${MODEL_DIR}/silero_vad.onnx" || rc=1

exit "${rc}"
