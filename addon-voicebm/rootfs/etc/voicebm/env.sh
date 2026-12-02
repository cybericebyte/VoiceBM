#!/usr/bin/env bash
# =============================================================================
# Paths shared by every VoiceBM role in this container.
#
# VOICEBM_BASE is /data/voicebm rather than /data because an add-on's /data is
# also where Supervisor keeps options.json. Nesting keeps VoiceBM's own tree
# (gallery, meta, enrolment recordings, config.json) clearly separate from
# Supervisor's file while still living on the volume Supervisor backs up.
# =============================================================================
export VOICEBM_BASE=/data/voicebm
export VOICEBM_CONFIG=/data/voicebm/config.json
export VOICEBM_MODEL_DIR=/data/models
export PYTHONPATH=/app:/app/bin
