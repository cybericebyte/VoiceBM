# VoiceBM in Docker

One image, several roles, one process per container — the same split the systemd
units use, so behaviour is identical either way.

## Quick start

```bash
cd docker
cp .env.example .env         # set MQTT_PASS at minimum
docker compose up -d
```

That brings up the broker, the ASR container, the Wyoming proxy, and the VoiceBM
roles. Models download into shared volumes on first start (~27MB speaker + ~640KB
VAD for VoiceBM; ~2GB for Parakeet). **First start takes a few minutes** while
the ASR model downloads — `docker compose logs -f asr` until you see
`Server ready`.

## How it fits together

```
Home Assistant
      │  Wyoming (tcp/10300)
      ▼
  proxy ──────────────► analyzer      identity, over MQTT
  (VoiceBM)  MQTT       (VoiceBM)     biopsy fires at 2s, while you are
      │                                still speaking
      │  Wyoming (internal)
      ▼
   asr        lmoe/wyoming-onnx-stt, completely unmodified
```

**Home Assistant points at `proxy`, not at `asr`.** The proxy runs the identity
pipeline, forwards the audio to the ASR unchanged, applies the gate (blocklist,
ID injection, transcript-preferred) and returns the result. To Home Assistant it
looks like an ordinary Wyoming ASR service.

The ASR container is deliberately **not published to the host** — reaching it
directly would bypass identity resolution entirely.

### Why a proxy instead of patching the ASR container

VoiceBM used to `docker cp` a custom `handler.py` into the ASR container. That
bound it to one project's internals — module path, handler class name, and
constructor signature — and breaks on any other ASR. `lmoe/wyoming-onnx-stt`
exposes `wyoming_onnx_stt.OnnxEventHandler(wyoming_info, default_language,
model, model_lock, reader, writer)`, which shares no shape with the handler
VoiceBM shipped; dropping the old one in crashes it at startup.

Speaking Wyoming on both sides removes the coupling. The ASR container runs
stock, upgrades for free, and can be swapped for any other Wyoming ASR without
touching VoiceBM. `templates/active/handler.py.template` is kept only for
existing installs that already patched an ASR container.

## Hooking it into Home Assistant

1. **MQTT** — Settings → Devices & Services → Add → MQTT. Point it at the
   broker (`<host>:1883`) with the `MQTT_USER`/`MQTT_PASS` from `.env`. The
   **Voice Biometrics** device appears on its own; discovery is retained.

2. **Speech-to-text** — Add the Wyoming integration:
   Settings → Devices & Services → Add → **Wyoming Protocol**, host `<host>`,
   port **10300**. It registers as `voicebm`.

3. **Assist pipeline** — Settings → Voice assistants → your pipeline →
   set **Speech-to-text** to `voicebm`.

Verify before wiring HA:

```bash
docker compose exec proxy python -c "
import asyncio
from wyoming.client import AsyncTcpClient
from wyoming.info import Describe, Info
async def m():
    async with AsyncTcpClient('proxy',10300) as c:
        await c.write_event(Describe().event())
        print(Info.from_event(await c.read_event()).asr[0].name)
asyncio.run(m())"
```

Transcripts also land on MQTT for automations:

- `voicebm/transcript/preferred` — gate-enforced (blocked speakers produce `""`)
- `voicebm/transcript/debug` — always the raw identity-tagged text
- `voicebm/active_speaker` / `voicebm/active_speaker_id`

## With the GPU

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d
```

This moves **ASR** onto the card and leaves everything else on the CPU. That is
the right split for a 6GB card:

| Component | Where | Why |
|---|---|---|
| ASR (Parakeet TDT 0.6B v3) | **GPU**, ~1.2GB fp16 | The only component whose cost actually scales with utterance length |
| Speaker embedding | CPU, ~15ms/utterance | Resident, already far below the latency budget; moving it would save single-digit ms while taking VRAM from ASR |
| VAD | CPU, ~2MB model | Trivial either way |

That leaves ~4.5GB free. Enough for a 3–4B LLM at Q4 alongside; **not** enough
for a 7–8B at Q4 (~5GB) plus ASR.

Requires the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/).
Check it works first:

```bash
docker run --rm --gpus all nvidia/cuda:12.6.2-base-ubuntu24.04 nvidia-smi
```

To put the *speaker embedder* on the GPU too (only worth it with one of the
large resnet2xx models), build the CUDA image and uncomment the `analyzer`
block in `docker-compose.gpu.yml`:

```bash
VOICEBM_TARGET=cuda VOICEBM_TAG=cuda docker compose build
```

## Roles

Each container runs one role via the entrypoint argument:

| Role | What it owns |
|---|---|
| `proxy` | The Wyoming endpoint HA connects to; biopsy, gate, ASR forwarding |
| `analyzer` | Embedding, the gallery, enrollment, thresholds |
| `publisher` | The ID Injection and Transcript Preferred switches |
| `enrollment` | Per-person entity discovery, blocklist, delete/merge |
| `dashboard` | Flask UI on :5000 |
| `bridge` | OpenAI-compatible STT endpoint on :8005 |
| `audio` | WAV HTTP server on :9090 |
| `node <id>` | One passive RTSP source |
| `retention` | Recording cleanup |
| `shell` | Debugging |

`analyzer` and `publisher` run the same module with `VOICEBM_ROLE` set. Each
responsibility is owned by exactly one role — see `tests/test_gallery.py`, which
fails the build if that ever stops being true.

## Passive nodes

Add an RTSP source to `config.json` (in the `voicebm-data` volume):

```json
{ "nodes": { "living": { "rtsp_url": "rtsp://…", "recorder_enabled": true } } }
```

then copy the `node-living` block in `docker-compose.yml` per node and:

```bash
docker compose --profile passive up -d
```

## Choosing an ASR model

`ASR_MODEL` in `.env` — anything [onnx-asr](https://github.com/istupakov/onnx-asr)
supports:

| Model | Notes |
|---|---|
| `nemo-parakeet-tdt-0.6b-v3` | **Default.** English. Beats Whisper large-v3 on the Open ASR Leaderboard (6.32% vs 7.44% avg WER) at ~⅓ the parameters |
| `nemo-canary-1b-v2` | 25 EU languages, larger (~2.2GB fp16) |
| `nemo-parakeet-tdt-0.6b-v2` | Older Parakeet |

Set `ASR_LANGUAGES` to match — with Canary, e.g. `ASR_LANGUAGES=en,de,fr,es`.

Three upstream settings are deliberately overridden in `docker-compose.yml`:

- **`STT_VAD_ENABLED=false`** — Home Assistant has already done its own
  endpointing before the audio reaches us, and VoiceBM needs the whole utterance
  for embedding. A second VAD here would only re-segment one utterance.
- **`STT_ZEROCONF=""`** — otherwise the raw ASR advertises itself to Home
  Assistant, which would offer it as a pipeline option that silently skips
  identity resolution.
- **`STT_QUANTIZATION=int8`** — Parakeet 0.6B at fp32 is ~2.2GB resident, which
  was ~88% of the whole stack's memory; int8 costs a negligible amount of
  accuracy on English commands. Upstream validates the value as a strict
  `Literal["int8","fp16"]`, so an empty value is a startup crash and compose
  cannot conditionally omit the key — hence a real default rather than none.
  Override with `ASR_QUANTIZATION`; the GPU overlay defaults to `fp16` and
  reads its own `ASR_QUANTIZATION_GPU`, so the two do not fight.

> The upstream image is built on a CUDA base and is **~11GB pulled**. That is
> unavoidable without rebuilding it yourself; it is unrelated to VoiceBM's own
> ~1GB image.

## Configuration

`config.json` lives in the `voicebm-data` volume and survives image rebuilds.
The entrypoint seeds a minimal one on first boot. Env vars override the file, so
most things can be set from `.env` alone:

| Variable | Effect |
|---|---|
| `MQTT_BROKER` / `MQTT_PORT` / `MQTT_USER` / `MQTT_PASS` | Broker connection |
| `VOICEBM_SPEAKER_MODEL` | Which speaker embedding model |
| `VOICEBM_SPEAKER_PROVIDER` | `cpu` or `cuda` |
| `VOICEBM_SPEAKER_THREADS` | ONNX threads (4 is right for a Ryzen 5700) |
| `VOICEBM_WORKERS` | Analyzer worker-pool size (default 2) |
| `VOICEBM_BASE` | Install root inside the container (`/data`) |
| `VB_BIOPSY_SECONDS` | When the early identity request fires (default 2.0) |
| `VB_BIOPSY_LEAD_SKIP_MS` | Lead-in stripped before the biopsy (default 500) |
| `VB_ANALYSIS_TIMEOUT` | How long the gate waits for a verdict (default 20s) |

### Changing the speaker model invalidates your gallery

Different models produce unrelated embedding spaces, usually with different
dimensions. Everyone must be re-enrolled after a switch. VoiceBM detects the
dimension change and refuses to match rather than emitting nonsense identities,
so a forgotten re-enrol fails loudly rather than silently misidentifying people.

## Add-ons (Ambient / Emote)

Not in the default image: both need PyTorch, which is ~2GB — more than double
the whole base image — and neither is required for identity resolution.

```bash
docker build -t voicebm:addons --target cpu \
  --build-arg EXTRA_REQUIREMENTS=docker/requirements-addons.txt \
  -f docker/Dockerfile ..
```

## Troubleshooting

```bash
docker compose ps
docker compose logs -f analyzer

# Is each service alive as far as Home Assistant is concerned?
docker compose exec mosquitto \
  mosquitto_sub -h localhost -u "$MQTT_USER" -P "$MQTT_PASS" -t 'voicebm/status/#' -v

# What has been advertised to HA?
docker compose exec mosquitto \
  mosquitto_sub -h localhost -u "$MQTT_USER" -P "$MQTT_PASS" -t 'homeassistant/+/+/config' -v
```

Each service publishes `online` to `voicebm/status/<role>` and registers
`offline` as its MQTT Last Will, so a crashed service shows as `offline` within
the keepalive window and its HA entities go Unavailable.
