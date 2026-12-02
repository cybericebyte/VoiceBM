# Changelog

## 1.0.0

First release. Wraps upstream `lmo3/wyoming-onnx-stt` unchanged, with a shim
that maps the add-on options onto its `STT_*` environment variables.

- Publishes on host port 10301, leaving 10300 to the VoiceBM proxy — which is
  the endpoint Home Assistant should actually use.
- Zeroconf is disabled, so Home Assistant does not offer the raw ASR as a
  discovered speech-to-text option and nobody accidentally bypasses identity.
- Models are cached in the add-on's persistent storage and excluded from
  backups.
