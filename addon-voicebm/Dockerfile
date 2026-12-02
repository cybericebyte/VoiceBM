# =============================================================================
# VoiceBM add-on image.
#
# Deliberately NOT a copy of docker/Dockerfile. Two things differ and both are
# forced by the add-on model:
#
#   * The base is the Home Assistant base image, which brings s6-overlay v3 and
#     bashio. Add-ons are one container, so the seven VoiceBM roles run as s6
#     services here instead of seven compose services.
#   * The build context is this directory only — there is no way to COPY the
#     source from ../VoiceBM — so the source arrives as a GitHub tarball pinned
#     by VOICEBM_REF (see build.yaml). That keeps bin/ in exactly one place in
#     the repository rather than duplicating it under the add-on.
# =============================================================================
ARG BUILD_FROM
FROM ${BUILD_FROM}

ARG VOICEBM_REF=main
ARG VOICEBM_REPO=https://github.com/mikey0000/VoiceBM

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_BREAK_SYSTEM_PACKAGES=1 \
    PIP_DEFAULT_TIMEOUT=60 \
    PIP_RETRIES=5 \
    PYTHONPATH=/app:/app/bin \
    S6_SERVICES_GRACETIME=15000

# ffmpeg for the passive RTSP nodes; curl for the model fetch; libsndfile for
# soundfile, which the STT bridge uses.
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-pip python3-venv ffmpeg curl ca-certificates libsndfile1 \
    && ln -sf /usr/bin/python3 /usr/local/bin/python \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Source first, then dependencies from the requirements file it ships, so the
# add-on can never drift from the pinned revision's dependency set.
RUN set -eu; \
    curl -fsSL "${VOICEBM_REPO}/archive/${VOICEBM_REF}.tar.gz" -o /tmp/voicebm.tar.gz; \
    mkdir -p /tmp/voicebm; \
    tar -xzf /tmp/voicebm.tar.gz -C /tmp/voicebm --strip-components=1; \
    src=/tmp/voicebm/VoiceBM; \
    test -f "$src/bin/voicebm_wyoming_proxy.py" || { echo "unexpected tarball layout" >&2; exit 1; }; \
    cp -a "$src/bin" /app/bin; \
    cp -a "$src/templates" /app/templates; \
    cp "$src/docker/fetch_models.sh" /app/fetch_models.sh; \
    chmod +x /app/fetch_models.sh; \
    pip install --no-cache-dir -r "$src/docker/requirements.txt"; \
    pip install --no-cache-dir sherpa-onnx==1.13.3; \
    rm -rf /tmp/voicebm /tmp/voicebm.tar.gz

# Every service does sys.path.insert(VOICEBM_BASE) and imports voicebm_config
# from there, matching the host layout where those live at the install root.
RUN ln -s /app/bin/voicebm_config.py    /app/voicebm_config.py \
 && ln -s /app/bin/voicebm_models.py    /app/voicebm_models.py \
 && ln -s /app/bin/voicebm_dashboard.py /app/voicebm_dashboard.py

COPY rootfs /
RUN chmod +x /etc/voicebm/*.sh \
 && find /etc/s6-overlay/s6-rc.d -type f -name run -exec chmod +x {} + \
 && find /etc/s6-overlay/s6-rc.d -type f -name finish -exec chmod +x {} +

LABEL io.hass.name="VoiceBM" \
      io.hass.description="Local voice biometrics: who is speaking, resolved during speech-to-text" \
      io.hass.type="addon" \
      org.opencontainers.image.source="${VOICEBM_REPO}"
