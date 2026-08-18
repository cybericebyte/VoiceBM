#!/usr/bin/env bash
# =============================================================================
# VoiceBM container entrypoint.
#
# One image, many roles. The compose file runs several containers off the same
# image with a different argument each, so each role is its own process with its
# own restart policy and its own log stream — the systemd unit model, expressed
# in Docker.
#
#   proxy        Wyoming endpoint Home Assistant points at  (identity + gate)
#   analyzer     embedding + gallery + enrollment commands  (voicebm-stt)
#   publisher    global switches + identity topics          (voicebm-global-publisher)
#   enrollment   enrollment watcher
#   dashboard    Flask UI on :5000
#   bridge       OpenAI-compatible STT endpoint on :8005
#   audio        WAV HTTP server on :9090
#   node <id>    passive RTSP node agent
#   vad          legacy file-based VAD filter (only if you still write segments)
#   shell        drop into bash for debugging
# =============================================================================
set -euo pipefail

ROLE="${1:-analyzer}"
shift || true

PY=python

# Config bootstrap. The image ships no config.json — it belongs to the volume,
# so settings survive an image rebuild. Seed a minimal one on first boot; the
# MQTT block is env-driven anyway (see voicebm_config.get_mqtt_config).
if [[ ! -f "${VOICEBM_CONFIG}" ]]; then
    echo "[entrypoint] seeding ${VOICEBM_CONFIG}"
    mkdir -p "$(dirname "${VOICEBM_CONFIG}")"
    cat > "${VOICEBM_CONFIG}" <<JSON
{
  "mqtt": {},
  "models": {
    "speaker_model": "${VOICEBM_SPEAKER_MODEL:-wespeaker_en_voxceleb_resnet34_LM.onnx}",
    "speaker_provider": "${VOICEBM_SPEAKER_PROVIDER:-cpu}",
    "speaker_threads": ${VOICEBM_SPEAKER_THREADS:-4},
    "vad_model": "silero_vad.onnx",
    "vad_provider": "cpu"
  },
  "thresholds": { "active": 0.50, "passive": 0.22 },
  "voicebm": { "inject_identity": true, "transcript_preferred": true },
  "nodes": {}
}
JSON
fi

mkdir -p "${VOICEBM_BASE}"/{bin,meta,out,recordings,embeddings,enroll,pending_active,stt_requests}

# Models live on their own volume so they are downloaded once and shared by
# every role's container.
if [[ "${VOICEBM_FETCH_MODELS:-1}" == "1" ]]; then
    /app/fetch_models.sh || echo "[entrypoint] model fetch reported a problem — continuing"
fi

wait_for_broker() {
    local host="${MQTT_BROKER:-mosquitto}" port="${MQTT_PORT:-1883}"
    echo "[entrypoint] waiting for MQTT at ${host}:${port}"
    for _ in $(seq 1 60); do
        if "$PY" -c "
import socket,sys
s=socket.socket(); s.settimeout(2)
sys.exit(0 if s.connect_ex(('${host}', ${port}))==0 else 1)
" 2>/dev/null; then
            echo "[entrypoint] broker is up"
            return 0
        fi
        sleep 2
    done
    echo "[entrypoint] broker still unreachable — starting anyway, paho will retry"
}

echo "[entrypoint] role=${ROLE}"

case "${ROLE}" in
    proxy)
        wait_for_broker
        exec "$PY" /app/bin/voicebm_wyoming_proxy.py "$@"
        ;;
    analyzer)
        wait_for_broker
        exec "$PY" /app/bin/voicebm_stt_service.py "$@"
        ;;
    publisher)
        wait_for_broker
        exec "$PY" /app/bin/voicebm_global_publisher.py "$@"
        ;;
    enrollment)
        wait_for_broker
        exec "$PY" /app/bin/enrollment_watcher.py "$@"
        ;;
    dashboard)
        exec "$PY" /app/bin/voicebm_dashboard.py "$@"
        ;;
    bridge)
        exec "$PY" /app/bin/voicebm_stt_bridge.py "$@"
        ;;
    audio)
        exec "$PY" /app/bin/audio_server.py "$@"
        ;;
    node)
        NODE_ID="${1:-${VOICEBM_NODE_ID:-}}"
        if [[ -z "${NODE_ID}" ]]; then
            echo "[entrypoint] role 'node' needs a node id (arg or VOICEBM_NODE_ID)" >&2
            exit 2
        fi
        wait_for_broker
        exec "$PY" /app/bin/node_agent.py "${NODE_ID}"
        ;;
    vad)
        wait_for_broker
        exec "$PY" /app/bin/vad_filter.py "$@"
        ;;
    retention)
        exec "$PY" /app/bin/retention.py "$@"
        ;;
    shell)
        exec /bin/bash "$@"
        ;;
    *)
        echo "[entrypoint] unknown role: ${ROLE}" >&2
        echo "  proxy analyzer publisher enrollment dashboard bridge audio node vad retention shell" >&2
        exit 2
        ;;
esac
