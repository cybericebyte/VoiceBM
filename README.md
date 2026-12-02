# VoiceBM

**Local, open-source voice biometrics.**

VoiceBM resolves speaker identity from live audio — entirely on-premises, with
no cloud dependency — and publishes the result over MQTT. Home Assistant is the
reference integration and MQTT discovery is built in, but the output is plain
MQTT: anything that can read a topic can consume it. It runs alongside the
Wyoming ONNX ASR pipeline and uses Sherpa-ONNX for speaker embedding.

> **⚠️ Running Home Assistant and the VoiceBM dashboard together? Read this first.**
> VoiceBM has two control surfaces: Home Assistant and its own built-in dashboard.
> Drive settings from **one** of them, not both:
> - **Home Assistant only** → use the Home Assistant controls.
> - **Dashboard only** → use the dashboard controls.
> - **Both running at once** → from Home Assistant, everything works. From the
>   dashboard, only **ID Injection**, **enrollment**, and the **Transcript
>   Preferred** switch are guaranteed; thresholds, gallery max, and other settings
>   may not sync — set those from Home Assistant. See
>   [Which controls to use](#which-controls-to-use) for the full explanation.

---

## What it does

VoiceBM answers one question: **who is speaking?**

It's a set of independent primitives that publish over MQTT. Each has one job;
how its output is consumed — automations, an LLM pipeline, access-control logic —
is the integrator's decision. Home Assistant is the reference integration (MQTT
discovery is built in), but anything that reads MQTT can consume VoiceBM.

## Components

VoiceBM is modular — run only the parts you want. Each is independent, and the
two add-ons sit on the core side they extend.

**VoiceBM 2.0** — the engine: identity resolution, enrollment, and the MQTT contract.

- **Active 2.0** — request-driven, per utterance. Resolves speaker identity
  against the enrollment gallery before STT runs; publishes identity, confidence,
  and decision; gates transcript output (`voicebm/transcript/preferred` = allowed
  speakers only, `voicebm/transcript/debug` = everything); keeps a pending buffer
  of recent utterances for enrollment review. Includes the **STT Bridge**, an
  OpenAI-compatible endpoint that lets OpenWebUI (or any client speaking the
  OpenAI transcription API) drive the identity pipeline — so VoiceBM works with
  platforms beyond Home Assistant.
- **Passive 2.0** — continuous, per node. Records audio from an RTSP audio source,
  filters non-speech with VAD, and embeds/scores against the gallery in the
  background to build and review your roster over time.
- **Global 2.0** — the system-wide control layer: the global "Voice Biometrics"
  device, identity injection control, blocklist, and settings that aren't tied to
  a single node or person.

**Optional add-ons** — each extends the side it rides on:

- **Emote 1.0 beta** — speech emotion recognition on the **active** side.
  Estimates emotional tone per utterance and publishes it alongside the identity.
  CPU-only.
- **Ambient 1.0 beta** — audio event detection on the **passive** side. Recognizes
  environmental sounds (glass, a dog, a vehicle, and so on) on a continuous
  background listener. CPU-only.

Everything is optional. The two editions track their own release path
(pre-alpha → beta → 1.0), separate from the 2.0 core.

---

## Requirements

> **Installing the Home Assistant add-on?** The list below is for the Docker and
> systemd installs. The add-ons bundle Python, the dependencies, FFmpeg and the
> models; all you need is the Mosquitto broker add-on — see
> [Home Assistant add-on](#home-assistant-add-on).

**Compute baseline is CPU — no GPU or CUDA required.** VoiceBM is an orchestrator: it coordinates swappable components, none of which it depends on. Identity, VAD, and the passive path all run on ONNX Runtime (sherpa-onnx); the active path uses the ONNX ASR container. GPU acceleration is optional and opt-in.

- Linux host with systemd (ARM64 or x86_64) — **or** Docker, see below
- A Python environment for the dependencies — conda, a venv, or an interpreter you already manage
- `paho-mqtt`, `numpy` and `sherpa-onnx` available to that interpreter
- A [sherpa-onnx speaker embedding model](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models) — the installer fetches `wespeaker_en_voxceleb_resnet34_LM.onnx` by default
- [Wyoming ONNX ASR](https://github.com/rhasspy/wyoming-onnx-asr) running in Docker
- MQTT broker (Mosquitto or compatible)
- Home Assistant with MQTT integration enabled
- FFmpeg (passive pipeline)

### Choosing a speaker model

Set `models.speaker_model` in `config.json`. All of these are ONNX and drop-in:

| Model | Size | Notes |
|---|---|---|
| `wespeaker_en_voxceleb_resnet34_LM.onnx` | 27MB | **Default** — best accuracy/size tradeoff |
| `wespeaker_en_voxceleb_resnet293_LM.onnx` | 114MB | Best English accuracy |
| `wespeaker_en_voxceleb_CAM++_LM.onnx` | 29MB | |
| `3dspeaker_speech_eres2netv2_sv_zh-cn_16k-common.onnx` | 71MB | Strongest for Mandarin |
| `nemo_en_titanet_small.onnx` | 40MB | VoiceBM's pre-2.1 default |

> **Changing the speaker model invalidates your enrollment gallery.** Different
> models produce unrelated embedding spaces, usually of different dimensions —
> everyone has to be re-enrolled. VoiceBM detects the dimension change and
> refuses to match rather than emitting nonsense identities, so a forgotten
> re-enrol fails loudly instead of silently misidentifying people.

The GPU is optional. If you have one, the component worth putting on it is **ASR**, not the embedder — with the model resident, embedding costs ~15ms per utterance on a Ryzen 5700, so the GPU buys nothing there. See [docker/README.md](docker/README.md) for the VRAM budget.

---

## Installation

Three ways in, in order of how little you have to know:

| | Best for | What you get |
|---|---|---|
| **Home Assistant add-on** | Home Assistant OS / Supervised | Two add-ons, options in the UI, dashboard in the sidebar |
| **Docker Compose** | Anything running Docker | The full stack, including GPU ASR and passive nodes |
| **systemd** | A dedicated Linux host | One process per role, no containers |

### Home Assistant add-on

If Home Assistant is your Home Assistant OS or Supervised install, add this
repository to the add-on store and install VoiceBM from there.

**Before you start:** install the **Mosquitto broker** add-on and set up the
**MQTT** integration. VoiceBM publishes identity over MQTT and refuses to start
without a broker. (To use an external broker instead, fill in the VoiceBM
add-on's `mqtt_*` options.)

| Add-on | Architectures | Notes |
|---|---|---|
| **VoiceBM** | amd64, aarch64 | Identity proxy, enrollment, dashboard |
| **VoiceBM ASR (Wyoming ONNX)** | amd64 only | Optional — any Wyoming ASR can sit behind VoiceBM |

1. **Settings → Add-ons → Add-on store → ⋮ → Repositories**, and add:
   `https://github.com/mikey0000/VoiceBM`
2. Install **VoiceBM ASR (Wyoming ONNX)** and start it. First start downloads
   the ASR model (a gigabyte or more), which takes several minutes. On ARM, or
   if you already run a Wyoming ASR, skip this and set the VoiceBM add-on's
   `asr_host` / `asr_port` to that service instead.
3. Install **VoiceBM** and start it. It takes the broker credentials from Home
   Assistant on its own, and the two add-ons' defaults already point at each
   other. First start downloads the speaker model (~27MB).
4. **Settings → Devices & services → Add integration → Wyoming Protocol**, with
   your Home Assistant host's address and port **10300**. Neither add-on
   advertises itself, so this is added by hand.
5. **Settings → Voice assistants** → your pipeline → **Speech-to-text** → the
   Wyoming service you just added. Port 10300 is VoiceBM's proxy — *not* the ASR
   add-on on 10301, which works but silently skips identity resolution.
6. Open **VoiceBM** in the sidebar and enroll your household — or say something
   and accept the pending speaker it offers.

The dashboard appears in the sidebar (served through Ingress, so no extra port
and no second login), and the **Voice Biometrics** device appears over MQTT
discovery.

Everything else is set in the add-on's **Configuration** tab rather than in
`.env` or `config.json` — speaker model, ASR address, languages, log level.
Optional features are off until you enable them *and* publish their port in the
add-on's **Network** panel:

| Feature | Option | Port |
|---|---|---|
| [STT Bridge](#stt-bridge) (OpenAI-compatible endpoint) | `enable_bridge` | 8005 |
| Raw microphone feed | `enable_mic_feed` | 10400 |
| Pending-clip playback from a Home Assistant card | `audio_base_url` | 9090 |

Enrollments, the gallery and `config.json` live in the add-on's `/data` and are
included in Home Assistant backups; the ASR models are excluded and re-download.

Two things the add-on cannot do: GPU inference (Home Assistant add-ons cannot be
given the NVIDIA container runtime) and the ASR on ARM (upstream publishes
`linux/amd64` only). Use Compose for either. Ambient, Emote and the passive
RTSP nodes also stay Compose-only.

Details in [addon-voicebm/DOCS.md](addon-voicebm/DOCS.md) and
[addon-voicebm-asr/DOCS.md](addon-voicebm-asr/DOCS.md).

The **integration** in `VoiceBM/custom_components/voicebm` is separate and still
installed by hand — an add-on runs in its own container and cannot drop a custom
component into your configuration directory. You only need it if you want Home
Assistant to *act* as the person speaking rather than merely know who they are;
see [VoiceBM/custom_components/README.md](VoiceBM/custom_components/README.md).

### Docker

```bash
cd docker
cp .env.example .env     # set MQTT_PASS
docker compose up -d
```

GPU-accelerated ASR:

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d
```

This brings up a complete stack: broker, ASR ([lmoe/wyoming-onnx-stt](https://github.com/lmoe/wyoming-onnx-stt)
running Parakeet TDT 0.6B v3, unmodified), and VoiceBM.

Then in Home Assistant:

1. **MQTT** integration → point at the broker → the **Voice Biometrics** device appears
2. **Wyoming Protocol** integration → `<host>:10300` → registers as `voicebm`
3. Voice assistants → your pipeline → **Speech-to-text: `voicebm`**

Home Assistant connects to VoiceBM's **Wyoming proxy**, which resolves identity
(starting while you are still speaking), forwards the audio to the ASR
unmodified, applies the transcript gate, and returns the result. HA sees an
ordinary ASR service. Any Wyoming ASR can sit behind it.

Full details in [docker/README.md](docker/README.md).

### Host install (systemd)

```bash
tar -xzf VoiceBM_v2.0_Complete.tar.gz
cd VoiceBM_v2.0_Complete
./setup_voicebm.sh
```

`setup_voicebm.sh` is the install path. It walks you through component selection,
sets up the Python environment of your choice (conda, a venv, or an interpreter
you manage), installs the dependencies and the speaker model, takes your node
details, **writes `config.json` for you**, and then offers to run the deploy.
You never hand-write configuration — the wizard builds it from your answers.
It only uses `sudo` for the final systemd step.

### After the wizard

If you declined the deploy step at the end of the wizard, run it any time:

```bash
sudo ./scripts/deploy_global_services.sh
```

Add a passive node service for each node you defined (nodes are RTSP **audio**
sources — a Pi or anything serving an RTSP audio stream, not a camera):

```bash
sudo ./scripts/replicate_node.sh living
sudo ./scripts/replicate_node.sh bedroom
```

Each node runs one `node_agent.py` process: RTSP → VAD → embedding, all in
memory. Segments are bounded by actual speech rather than a fixed timer, and
audio is only written to disk once it has been embedded — so an empty room
costs nothing.

Verify:

```bash
sudo systemctl status voicebm-stt.service
sudo journalctl -u voicebm-stt.service -n 50 --no-pager
```

Check Home Assistant for the **Voice Biometrics** device under Settings →
Devices & Services → MQTT.

---

## STT Bridge & Dashboard

These two pieces let you use VoiceBM from outside Home Assistant. If you only
ever drive VoiceBM through an HA voice satellite, you don't need either — but
together they're what makes VoiceBM platform-agnostic.

### STT Bridge

The bridge is an OpenAI-compatible speech-to-text endpoint. It accepts the same
`/v1/audio/transcriptions` request OpenWebUI and other OpenAI-style clients
already speak, runs the audio through the full VoiceBM active pipeline (identity
resolution, injection, the transcript gate), and returns the transcript. The
result: any platform that can point its STT at an OpenAI endpoint gets
identity-tagged transcripts from VoiceBM, with no Home Assistant in the path.

It installs as `voicebm-stt-bridge.service` and listens on port **8005**. In the
Home Assistant add-on it is off by default: turn on `enable_bridge` and publish
port 8005 in the add-on's Network panel.

To connect a client (e.g. OpenWebUI), set its STT endpoint to:

```
http://<voicebm-host>:8005/v1
```

and use model name `whisper-1` (the value is ignored — the bridge always routes
to your ASR container).

**Transcript Preferred switch.** Because bridge traffic runs the same pipeline
as native HA speech, a switch (in Home Assistant and on the dashboard) controls
whether bridge-driven utterances reach `voicebm/transcript/preferred`. Turn it
**off** to keep an OpenWebUI session from leaking into the topic Home Assistant
consumes; native satellite speech is never affected. The state lives in
`config.json` (`voicebm.transcript_preferred`) and stays in sync across the
dashboard and HA.

### Dashboard

The Flask dashboard (port **5000**) is VoiceBM's own control surface — most
useful when you're running the bridge, or on a setup without Home Assistant. It
mirrors the controls HA would otherwise give you:

- **Pending Voices** — review unmatched speakers from the active pipeline and
  enroll or reject them in one click.
- **Enrolled Identities** — rename, merge, delete, and per-person blocklist.
- **Switches** — ID Injection and Transcript Preferred, both writing to
  `config.json` and echoing to MQTT so HA stays in sync.

It installs as `voicebm-dashboard.service`. Open:

```
http://<voicebm-host>:5000
```

With the Home Assistant add-on there is no port to open — the dashboard is the
**VoiceBM** entry in the sidebar.

The dashboard reads and writes the same `config.json` everything else uses, so a
change made here shows up in Home Assistant and vice versa. (Pending Voices and
similar live panels refresh on page load; a manual refresh shows the latest.)

#### Which controls to use

Threshold and similar settings can be driven from either Home Assistant or the
dashboard, but not reliably from both at once:

- **Home Assistant only** — use the Home Assistant controls. All of them work.
- **Dashboard only** — use the dashboard controls. All of them work.
- **Both at once** — from Home Assistant, all controls work normally. From the
  dashboard, only the ID Injection toggle, enrollment, and the Transcript
  Preferred switch are guaranteed. The rest (thresholds, gallery max, etc.) may
  or may not sync — leave those to Home Assistant.

---

## Upgrading from v1.0.x

```bash
cd scripts
sudo ./upgrade_v1_to_v2.sh
```

The upgrade script backs up all affected files before making any changes and
prints rollback instructions on completion. See `CHANGELOG_ACTIVE_2_0.md` for
the full list of breaking changes and migration steps.

---

## Architecture overview

```
             ACTIVE                                          PASSIVE
    (request-driven, per utterance)                   (continuous, per node)

    Voice satellite / assist audio                    RTSP audio node
            │                                               │
            ▼                                               ▼
    voicebm_wyoming_proxy.py                          node_agent.py
      biopsy at 2s, gate                                ├─ ffmpeg -> PCM stream
        │  ▲          └──> Wyoming ASR (stock)          ├─ VAD: speech-bounded
        ▼  │                                            │        segments
    voicebm_stt_service.py                              └─ Sherpa embed
       Sherpa embed (resident)                                (resident)
            │                                               │
            └──────────►  ┌───────────────┐  ◄─────────────┘
              match /     │    GALLERY     │    match /
              enroll      │   enrolled     │    enroll/cluster
                          │  voiceprints   │
                          │   (Sherpa)     │
                          └───────────────┘
              -- both sides contribute to it · both match off it --
            │                                                   │
            ▼                                                   ▼
    handler.py gates, publishes:                       publish_identity_node.py
      transcript/preferred (gate-enforced)             voicebm/{node}/identity ·
      transcript/debug     (raw)                         person_id · score · accepted
      current_speaker                                         │
            │                                                 ▼
            ▼                                          Home Assistant (roster review)
    Home Assistant / LLM
```

The two sides are independent but not isolated: both embed with Sherpa, both
write to the same gallery, and both match against it. That shared gallery is the
bridge — strip either side and the other still stands.

Identity primitives published per utterance:
- `voicebm/active/identity` — speaker ID, display name, confidence, decision
- `{person_id}/voice` — binary sensor (ON during utterance)
- `voicebm/current_speaker` — display name of current enrollment-grade sample
- `voicebm/pending_active` — buffer of recent unidentified utterances for review

---

## Home Assistant

Discovery is automatic. Every service publishes retained
`homeassistant/<component>/<id>/config` payloads on connect, so with the MQTT
integration configured against the same broker the **Voice Biometrics** device
appears on its own. Per-person entities appear as people are enrolled.

Three things make that robust:

- **Availability.** Each service publishes `online` to `voicebm/status/<role>`
  and registers `offline` as its MQTT Last Will. Every discovery payload points
  at it, so if a service dies its entities go *Unavailable* rather than sitting
  on a stale retained value indefinitely.
- **Birth message.** Services subscribe to `homeassistant/status` and republish
  discovery and state when HA announces a restart.
- **`off_delay` on the voice sensors.** The active path only ever publishes ON —
  it has no way to know when someone stopped talking. HA clears the sensor
  itself after 5s of no further ON.

If entities do not appear, check the broker is the one HA uses, that discovery
is enabled with the default `homeassistant` prefix, and:

```bash
mosquitto_sub -h <broker> -u <user> -P <pass> -t 'voicebm/status/#' -v
```

---

## Enrollment

Speakers are enrolled through the pending active buffer. When an unknown speaker
is detected, the utterance is held in `voicebm/pending_active`. The Home
Assistant **Voice Biometrics** device exposes controls to listen to the sample,
assign a name, and enroll it into the gallery. Enrolled speakers are immediately
active — no restart required.

---

## Troubleshooting

**Home Assistant add-on:** the add-on's **Log** tab replaces `journalctl`. The
common cases — no entities, nobody identified, STT timing out — are covered in
[addon-voicebm/DOCS.md](addon-voicebm/DOCS.md#troubleshooting).

**Services not starting:**
```bash
sudo journalctl -u voicebm-stt.service -n 50 --no-pager
sudo journalctl -u voicebm-enrollment-watcher.service -n 50 --no-pager
```

**Identity always resolving to `user`:**  
Check that the enrollment gallery exists and that the active threshold slider in
Home Assistant is set appropriately for your environment.

**Docker container not updating:**  
`handler.py` is deployed via `docker cp` — the container (`your-asr-container`)
is never rebuilt. If the deploy script completed without error, check the
container logs: `docker logs your-asr-container`.

---

## License

MIT License — see `LICENSE` for details.

---

**Author:** David M. Dryver Sr.  
**Repository:** https://github.com/cybericebyte/VoiceBM  
**Version:** 2.1
