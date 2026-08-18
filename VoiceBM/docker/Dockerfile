# =============================================================================
# VoiceBM — container image
#
# Two build targets from one file:
#   cpu   (default) — plain python base, sherpa-onnx CPU wheel. ~400MB.
#   cuda            — NVIDIA CUDA 12 runtime base, sherpa-onnx CUDA wheel.
#
# Build:
#   docker build -t voicebm:cpu  --target cpu  -f docker/Dockerfile .
#   docker build -t voicebm:cuda --target cuda -f docker/Dockerfile .
#
# The CUDA image only matters if you set models.speaker_provider=cuda. On a
# Ryzen 5700 the resident CPU embedder is already ~15ms/utterance, so the GPU is
# usually better spent on ASR (see docker-compose.yml, the `asr` service).
# =============================================================================

# --- shared application layer ------------------------------------------------
FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    VOICEBM_BASE=/data \
    VOICEBM_MODEL_DIR=/models \
    VOICEBM_CONFIG=/data/config.json

# ffmpeg for the RTSP passive nodes; curl for the model fetch and healthchecks.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Optional add-on deps (Ambient / Emote). Empty by default — they pull ~2GB of
# torch, which would treble the image for two features that are not required for
# identity resolution. See docker/requirements-addons.txt.
ARG EXTRA_REQUIREMENTS=""

COPY docker/requirements*.txt /app/
RUN pip install --no-cache-dir -r /app/requirements.txt \
 && if [ -n "$EXTRA_REQUIREMENTS" ]; then \
        pip install --no-cache-dir -r "/app/$(basename "$EXTRA_REQUIREMENTS")"; \
    fi

COPY bin/          /app/bin/
COPY templates/    /app/templates/
COPY docker/entrypoint.sh /app/entrypoint.sh
COPY docker/fetch_models.sh /app/fetch_models.sh
RUN chmod +x /app/entrypoint.sh /app/fetch_models.sh

# Every service does sys.path.insert(VOICEBM_BASE) and imports voicebm_config
# from there, matching the host layout where those two live at the install root.
RUN ln -s /app/bin/voicebm_config.py    /app/voicebm_config.py \
 && ln -s /app/bin/voicebm_models.py    /app/voicebm_models.py \
 && ln -s /app/bin/voicebm_dashboard.py /app/voicebm_dashboard.py

ENV PYTHONPATH=/app:/app/bin

# Run unprivileged. /data and /models are volumes; the compose file creates them
# owned by this uid.
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin voicebm \
 && mkdir -p /data /models && chown -R voicebm:voicebm /data /models /app
USER voicebm

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["analyzer"]


# --- CPU target --------------------------------------------------------------
FROM base AS cpu
RUN pip install --no-cache-dir sherpa-onnx==1.13.3


# --- CUDA target -------------------------------------------------------------
# Same application layer, CUDA-enabled runtime underneath. Rebuilt from the
# NVIDIA base rather than layered on top of `base`, because the Python
# interpreter has to come from an image that carries the CUDA runtime libs.
FROM nvidia/cuda:12.6.2-cudnn-runtime-ubuntu24.04 AS cuda

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_BREAK_SYSTEM_PACKAGES=1 \
    VOICEBM_BASE=/data \
    VOICEBM_MODEL_DIR=/models \
    VOICEBM_CONFIG=/data/config.json \
    PYTHONPATH=/app:/app/bin

RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-pip ffmpeg curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && ln -sf /usr/bin/python3 /usr/local/bin/python

WORKDIR /app

# Optional add-on deps (Ambient / Emote). Empty by default — they pull ~2GB of
# torch, which would treble the image for two features that are not required for
# identity resolution. See docker/requirements-addons.txt.
ARG EXTRA_REQUIREMENTS=""

COPY docker/requirements*.txt /app/
RUN pip install --no-cache-dir -r /app/requirements.txt \
 && if [ -n "$EXTRA_REQUIREMENTS" ]; then \
        pip install --no-cache-dir -r "/app/$(basename "$EXTRA_REQUIREMENTS")"; \
    fi

# CUDA build of sherpa-onnx is not on PyPI — it ships from the project's own
# wheel index. Falls back to the CPU wheel so a CUDA-wheel outage produces a
# slower container rather than a failed build.
RUN pip install --no-cache-dir "sherpa-onnx==1.13.3+cuda" \
        -f https://k2-fsa.github.io/sherpa/onnx/cuda.html \
    || pip install --no-cache-dir sherpa-onnx==1.13.3

COPY bin/          /app/bin/
COPY templates/    /app/templates/
COPY docker/entrypoint.sh /app/entrypoint.sh
COPY docker/fetch_models.sh /app/fetch_models.sh
RUN chmod +x /app/entrypoint.sh /app/fetch_models.sh

RUN ln -s /app/bin/voicebm_config.py    /app/voicebm_config.py \
 && ln -s /app/bin/voicebm_models.py    /app/voicebm_models.py \
 && ln -s /app/bin/voicebm_dashboard.py /app/voicebm_dashboard.py

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin voicebm \
 && mkdir -p /data /models && chown -R voicebm:voicebm /data /models /app
USER voicebm

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["analyzer"]
