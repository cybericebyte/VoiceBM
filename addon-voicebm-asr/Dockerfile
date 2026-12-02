# =============================================================================
# The upstream ASR, unchanged, with a Home Assistant options shim.
#
# Everything upstream needs comes from STT_* environment variables, so the only
# addition is a script that reads /data/options.json and exports them before
# handing over to upstream's own entrypoint (python -m wyoming_onnx_stt). No
# upstream file is touched.
#
# Pinned by tag rather than digest so a `docker pull` picks up upstream fixes on
# rebuild; pin the digest here if you want the image frozen.
# =============================================================================
ARG BUILD_FROM
FROM lmo3/wyoming-onnx-stt:latest

COPY run.sh /voicebm-asr-run.sh
RUN chmod +x /voicebm-asr-run.sh

# The upstream image has no s6-overlay and no bashio; jq is the one thing the
# shim needs that it may not ship.
USER root
RUN (command -v jq >/dev/null 2>&1) || \
    (apt-get update && apt-get install -y --no-install-recommends jq \
     && rm -rf /var/lib/apt/lists/*)

ENTRYPOINT []
CMD ["/voicebm-asr-run.sh"]

LABEL io.hass.name="VoiceBM ASR (Wyoming ONNX)" \
      io.hass.description="Upstream wyoming-onnx-stt with a Home Assistant options shim" \
      io.hass.type="addon"
