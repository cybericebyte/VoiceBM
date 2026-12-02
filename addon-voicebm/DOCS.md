# VoiceBM

VoiceBM answers one question — **who is speaking?** — and answers it locally,
during speech-to-text, before the transcript reaches Home Assistant.

It runs as a **Wyoming proxy**. Home Assistant points its voice pipeline at
VoiceBM instead of at an ASR; VoiceBM takes a short biopsy of the utterance,
embeds it, matches it against your enrolment gallery, publishes the identity
over MQTT, then forwards the audio to the real ASR and returns the transcript.
Home Assistant sees a perfectly normal speech-to-text service and has no idea an
identity stage is in the path.

## Before you install

You need two things.

**1. An MQTT broker.** Install the *Mosquitto broker* add-on and set up the MQTT
integration. VoiceBM finds it automatically — leave the `mqtt_*` options blank.
Identity is published over MQTT, so without a broker VoiceBM computes an answer
and has nowhere to put it, and no entities ever appear.

**2. A speech-to-text service.** Either:

- install the **VoiceBM ASR** add-on from this same repository and leave
  `asr_host` / `asr_port` at their defaults, or
- point `asr_host` / `asr_port` at any other Wyoming ASR you already run.

VoiceBM does not do speech-to-text itself, and that is deliberate: the ASR runs
completely unmodified, so you can upgrade or swap it freely.

## Setting up

1. Install and start this add-on. First start downloads the speaker model (~27MB
   by default) — watch the log.
2. Open **VoiceBM** in the sidebar. That is the dashboard, served through
   Ingress; no extra port and no second login.
3. Go to **Settings → Voice assistants**, open your pipeline, and set
   **Speech-to-text** to the Wyoming service on port **10300** — the VoiceBM
   proxy. Do *not* point it at the ASR add-on directly; that path works and
   silently skips identity resolution entirely.
4. Enrol the people in your household from the dashboard, or say something and
   accept the pending speaker it offers you.

Entities appear under a **Voice Biometrics** device via MQTT discovery: the
active speaker, a per-person presence sensor, the session sensor, and the
switches for injection and gating.

## Options

| Option | What it does |
|---|---|
| `asr_host` | Where the real speech-to-text lives. `172.30.32.1` is the Home Assistant host as seen from inside an add-on, which is where the VoiceBM ASR add-on publishes. |
| `asr_port` | `10301` for the VoiceBM ASR add-on. `10300` for most other Wyoming ASRs running elsewhere on your network. |
| `languages` | Comma-separated languages the proxy reports to Home Assistant. Must include the language your ASR is actually configured for. |
| `speaker_model` | The speaker embedder. **Changing this invalidates your enrolment gallery** — see below. |
| `speaker_threads` | CPU threads for embedding. 4 keeps an utterance well under 20ms on a modern desktop CPU. Lower it on a small machine. |
| `biopsy_seconds` | How much audio is embedded per utterance. Longer is marginally more accurate and marginally slower. |
| `enable_bridge` | An OpenAI-compatible `/v1/audio/transcriptions` endpoint on port 8005, for callers outside Home Assistant. Off by default. |
| `enable_mic_feed` | Accept raw audio on port 10400, for `docker/windows-mic-feed.ps1` or another sender. Off by default. |
| `audio_base_url` | Leave blank. The dashboard serves recordings itself through Ingress; this only changes the URL published in the pending `audio_url` sensor, for a Home Assistant card that plays the clip directly (publish port 9090 as well). |
| `log_level` | `DEBUG` prints the per-utterance match scores, which is what you want when somebody is being mismatched. |
| `mqtt_host`, `mqtt_port`, `mqtt_user`, `mqtt_password` | Only for an external broker. Leave blank to use the Home Assistant one. |

Publish port **8005** or **10400** in the add-on's *Network* panel if you turn
those features on — the option starts the service, the panel exposes it.

### Changing the speaker model

Different models produce unrelated embedding spaces, usually with different
dimensions, so **everyone has to be re-enrolled after a change.** VoiceBM
detects the mismatch and refuses to match rather than inventing identities, so a
forgotten re-enrolment fails loudly instead of quietly degrading.

| Model | Size | Use when |
|---|---|---|
| `wespeaker_en_voxceleb_resnet34_LM.onnx` | 27MB | Default. Best size/accuracy trade-off. |
| `wespeaker_en_voxceleb_resnet293_LM.onnx` | 114MB | Best English accuracy, if you can spare the CPU. |
| `wespeaker_en_voxceleb_CAM++_LM.onnx` | 29MB | Alternative to the default. |
| `3dspeaker_speech_eres2netv2_sv_zh-cn_16k-common.onnx` | 71MB | Mandarin. |
| `nemo_en_titanet_small.onnx` | 40MB | The old VoiceBM 1.x default; kept for existing galleries. |

## Which controls to use

VoiceBM has two control surfaces — Home Assistant and its own dashboard. Drive
settings from **one** of them. From Home Assistant everything works. From the
dashboard, ID injection, enrolment and the Transcript Preferred switch are
reliable; thresholds and gallery limits should be set from Home Assistant.

## Acting on who is speaking

MQTT sensors tell you who spoke. To make Home Assistant *enforce* it — run the
turn as that user, apply their permissions, attribute the action in the
logbook — install the `voicebm` custom integration as well. It wraps your
conversation agent and populates each turn's `Context`. See
`VoiceBM/custom_components/README.md` in the repository; it is a custom
component, so an add-on cannot install it for you.

A note on security: setting `user_id` means the request runs with that user's
permissions, so a wrong identification is not cosmetic. The integration
deliberately requires an explicit person-to-user mapping, a confidence floor
above your matching threshold, and a freshness window.

## Troubleshooting

**No entities in Home Assistant.** The broker is the usual cause. The add-on log
says which broker it resolved and whether it connected; if it exits complaining
about MQTT, install the Mosquitto add-on or fill in the `mqtt_*` options.

**Speech-to-text works but nobody is ever identified.** The pipeline is probably
pointed at the raw ASR rather than at VoiceBM on port 10300. Check that first,
because everything *appears* to be working.

**Every utterance comes back unknown.** Either nobody is enrolled, or the
speaker model was changed without re-enrolling. `log_level: DEBUG` shows the
scores.

**Speech-to-text times out.** The ASR is unreachable, or it is still downloading
its model on first start — which can take several minutes. Check the ASR add-on's
own log.

**The add-on will not build.** The image fetches VoiceBM's source from GitHub at
build time, because an add-on's Docker build context cannot reach outside its
own directory. The build therefore needs internet access.

## Data and backups

Everything stateful — `config.json`, the enrolment gallery, the embeddings, and
the recordings kept so that a re-embed never requires re-enrolling anyone —
lives under the add-on's `/data`, which Home Assistant includes in its backups.
The ONNX models sit next to it and are re-downloaded if lost.

## What this add-on does not include

- **GPU inference.** A Home Assistant add-on cannot be given the NVIDIA
  container runtime. For GPU ASR, run the compose stack in `docker/` and point
  `asr_host` at it.
- **Ambient and Emote.** Both pull PyTorch (~2GB) and neither is needed for
  identity resolution. They remain available in the compose stack.
- **Passive RTSP nodes.** Always-on room listeners are one container each by
  design; run those from the compose stack.
