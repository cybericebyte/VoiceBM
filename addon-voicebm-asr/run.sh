#!/usr/bin/env bash
# =============================================================================
# Home Assistant options -> upstream STT_* environment, then hand over.
#
# No bashio in this image (it is upstream's, not a Home Assistant base), so the
# options are read with jq and the logging is plain echo.
# =============================================================================
set -euo pipefail

OPTIONS=/data/options.json

opt() {  # opt <key> <default>
    local value=""
    if [[ -f "${OPTIONS}" ]]; then
        value="$(jq -r --arg k "$1" '.[$k] // empty' "${OPTIONS}")"
    fi
    printf '%s' "${value:-$2}"
}

export STT_URI="tcp://0.0.0.0:10300"
export STT_MODEL="$(opt model nemo-parakeet-tdt-0.6b-v3)"
export STT_LANGUAGES="$(opt languages en)"
export STT_DEFAULT_LANGUAGE="$(opt default_language en)"
# CPU, not configurable: a Home Assistant add-on cannot be handed the NVIDIA
# container runtime, so a cuda setting here would only fail at model load. GPU
# inference lives in the compose stack (docker/docker-compose.gpu.yml).
export STT_DEVICE="cpu"
export STT_QUANTIZATION="$(opt quantization int8)"
export STT_LOG_LEVEL="$(opt log_level INFO)"
export STT_DATA_DIR="${STT_DATA_DIR:-/data}"

# VoiceBM already needs the whole utterance to embed it, and Home Assistant has
# done its own endpointing before the audio arrives — a second VAD here would
# only re-segment what is already one utterance.
export STT_VAD_ENABLED="false"

# Zeroconf MUST stay off. With it on, this advertises itself to Home Assistant,
# which then offers the raw ASR as a pipeline option — and a pipeline pointed
# here quietly skips identity resolution altogether. Home Assistant should only
# ever discover the VoiceBM proxy.
export STT_ZEROCONF=""

echo "[voicebm-asr] model=${STT_MODEL} device=${STT_DEVICE} quantization=${STT_QUANTIZATION}"
echo "[voicebm-asr] listening on ${STT_URI} (published to the host on 10301)"
echo "[voicebm-asr] first start downloads the model — this can take several minutes"

exec python -m wyoming_onnx_stt "$@"
