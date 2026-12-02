#!/usr/bin/env bashio
# =============================================================================
# One-shot startup: turn add-on options into the environment VoiceBM's own code
# already reads, then seed the data tree and fetch the ONNX models.
#
# The design point worth keeping: options are pushed through ENVIRONMENT
# VARIABLES, not by rewriting config.json on every start. config.json is a live
# file — the dashboard and the Home Assistant number/switch entities write
# thresholds, gallery max and the injection flags into it at runtime (see
# voicebm_config.update_voicebm_config_key). Regenerating it from options each
# boot would silently throw those away. So config.json is seeded once, on first
# run, and after that it belongs to VoiceBM; the options panel owns only the
# infrastructure settings that voicebm_config already env-overrides.
# =============================================================================
set -e

# bashio caches the options and the MQTT service reply under /tmp, which
# survives a plain container restart. Supervisor normally recreates the
# container when options change, so the cache is normally fresh — but a
# stale one would mean an option you just changed appearing not to take
# effect, which is a miserable thing to debug. It costs one API call to
# rule out.
bashio::cache.flush_all

# shellcheck source=/etc/voicebm/env.sh
source /etc/voicebm/env.sh

CONTENV=/var/run/s6/container_environment

# Publish a variable to every service that starts after this one. s6-overlay
# reads this directory when a service runs under `with-contenv`, which is how
# the roles inherit values resolved here (MQTT credentials in particular) without
# each of them having to query the Supervisor API again.
put_env() {
    printf '%s' "${2}" > "${CONTENV}/${1}"
}

# ── MQTT ─────────────────────────────────────────────────────────────────────
# Prefer an explicitly configured broker; otherwise take the one Home Assistant
# already has. Without either, identity would be computed and never published,
# so this is fatal rather than a warning.
if bashio::config.has_value 'mqtt_host'; then
    MQTT_HOST=$(bashio::config 'mqtt_host')
    MQTT_PORT=$(bashio::config 'mqtt_port')
    MQTT_USERNAME=$(bashio::config 'mqtt_user')
    MQTT_PASSWORD=$(bashio::config 'mqtt_password')
    bashio::log.info "Using the broker from the add-on options: ${MQTT_HOST}:${MQTT_PORT}"
elif bashio::services.available 'mqtt'; then
    MQTT_HOST=$(bashio::services 'mqtt' 'host')
    MQTT_PORT=$(bashio::services 'mqtt' 'port')
    MQTT_USERNAME=$(bashio::services 'mqtt' 'username')
    MQTT_PASSWORD=$(bashio::services 'mqtt' 'password')
    bashio::log.info "Using the Home Assistant MQTT service: ${MQTT_HOST}:${MQTT_PORT}"
else
    bashio::exit.nok \
        "No MQTT broker. Install and configure the Mosquitto broker add-on, or set mqtt_host in the options."
fi

put_env MQTT_BROKER "${MQTT_HOST}"
put_env MQTT_PORT   "${MQTT_PORT}"
put_env MQTT_USER   "${MQTT_USERNAME}"
put_env MQTT_PASS   "${MQTT_PASSWORD}"

# ── paths ────────────────────────────────────────────────────────────────────
put_env VOICEBM_BASE      "${VOICEBM_BASE}"
put_env VOICEBM_CONFIG    "${VOICEBM_CONFIG}"
put_env VOICEBM_MODEL_DIR "${VOICEBM_MODEL_DIR}"
put_env PYTHONPATH        "/app:/app/bin"

# ── speaker embedder ─────────────────────────────────────────────────────────
# voicebm_config.get_models_config lets these env vars win over config.json, so
# the options panel stays authoritative for the model even after first run.
SPEAKER_MODEL=$(bashio::config 'speaker_model')
put_env VOICEBM_SPEAKER_MODEL    "${SPEAKER_MODEL}"
put_env VOICEBM_SPEAKER_PROVIDER "cpu"
put_env VOICEBM_SPEAKER_THREADS  "$(bashio::config 'speaker_threads')"

# ── the ASR behind the proxy ─────────────────────────────────────────────────
put_env VB_ASR_HOST       "$(bashio::config 'asr_host')"
put_env VB_ASR_PORT       "$(bashio::config 'asr_port')"
put_env VB_LANGUAGES      "$(bashio::config 'languages')"
put_env VB_BIOPSY_SECONDS "$(bashio::config 'biopsy_seconds')"
put_env VB_LOG_LEVEL      "$(bashio::config 'log_level')"

# The bridge must post to the PROXY, not to the raw ASR: bridge traffic has to
# run the same identity pipeline as native speech, which is what the Transcript
# Preferred switch exists to gate.
put_env WYOMING_HOST "127.0.0.1"
put_env WYOMING_PORT "10300"
put_env PORT         "8005"

# The pending audio_url sensor advertises the WAV at this base. Left blank it
# stays the container-internal default, which is right when nothing outside the
# add-on fetches it: the dashboard serves its own copy over Ingress. Set it
# (and publish port 9090) only for a Home Assistant card that plays the clip.
if bashio::config.has_value 'audio_base_url'; then
    put_env VOICEBM_AUDIO_BASE_URL "$(bashio::config 'audio_base_url')"
fi

# 0 means "do not listen". The analyzer only opens the raw-audio listener when
# this is non-zero, so the feature costs nothing when the port is unpublished.
if bashio::config.true 'enable_mic_feed'; then
    put_env VOICEBM_MIC_PORT "10400"
else
    put_env VOICEBM_MIC_PORT "0"
fi

# ── data tree ────────────────────────────────────────────────────────────────
mkdir -p "${VOICEBM_BASE}"/{bin,meta,out,recordings,embeddings,enroll,pending_active,stt_requests}
mkdir -p "${VOICEBM_MODEL_DIR}"

if ! bashio::fs.file_exists "${VOICEBM_CONFIG}"; then
    bashio::log.info "Seeding ${VOICEBM_CONFIG}"
    cat > "${VOICEBM_CONFIG}" <<JSON
{
  "mqtt": {},
  "models": {
    "speaker_model": "${SPEAKER_MODEL}",
    "speaker_provider": "cpu",
    "speaker_threads": $(bashio::config 'speaker_threads'),
    "vad_model": "silero_vad.onnx",
    "vad_provider": "cpu"
  },
  "thresholds": { "active": 0.50, "passive": 0.22 },
  "voicebm": { "inject_identity": true, "transcript_preferred": true },
  "nodes": {}
}
JSON
fi

# ── models ───────────────────────────────────────────────────────────────────
# Idempotent, and the tree is persistent, so this is a no-op after first boot.
# A failure here is not fatal: the roles that do not embed (proxy, publisher,
# dashboard) still start, and their logs are how you diagnose the download.
if ! /app/fetch_models.sh; then
    bashio::log.warning "Model fetch reported a problem — continuing; check the log above."
fi

bashio::log.info "VoiceBM initialised."
