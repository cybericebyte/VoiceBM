# VoiceBM ASR (Wyoming ONNX)

Speech-to-text for VoiceBM: [lmoe/wyoming-onnx-stt][upstream], run completely
unmodified. Nothing is copied into the upstream image and it is never rebuilt —
this add-on only translates the options below into the `STT_*` environment
variables it already reads.

That is the whole design. VoiceBM sits in *front* of this as a Wyoming proxy
rather than patching its internals, so the ASR can be upgraded, or swapped for
any other Wyoming service, without touching VoiceBM.

[upstream]: https://github.com/lmoe/wyoming-onnx-stt

## Do not point Home Assistant at this

This add-on transcribes. It knows nothing about who is speaking.

Point **Settings → Voice assistants** at the **VoiceBM** add-on on port 10300
instead. A pipeline pointed here works perfectly and silently skips speaker
identification altogether, which is the one failure mode worth spelling out:
nothing appears broken.

To make that mistake harder, this add-on does not advertise itself over
zeroconf, so Home Assistant will not offer it to you as a discovered
speech-to-text option.

## Install

1. Install and start this add-on. **First start downloads the model** — a
   gigabyte or more, several minutes. The log tells you when it is serving.
2. Install the **VoiceBM** add-on and leave its `asr_host` / `asr_port` at their
   defaults (`172.30.32.1` and `10301`).

That is all — the two defaults already point at each other.

## Why port 10301

Port 10300 belongs to the VoiceBM proxy, because 10300 is what Home Assistant
must point at. One of the two services has to move, and moving the raw ASR is
the safe choice: if the ports were the other way round, a mistaken pipeline
would land on a working ASR with no identity.

The port is published on the host only so the VoiceBM add-on can reach it.
Add-ons cannot resolve each other by name — Supervisor prefixes an add-on's
hostname with a per-repository hash — but the host is always reachable at
`172.30.32.1` from inside an add-on. If you would rather not have a raw ASR
listening on your LAN, block 10301 at your firewall; the add-on-to-add-on path
does not go through it.

## Options

| Option | What it does |
|---|---|
| `model` | `nemo-parakeet-tdt-0.6b-v3` is the default: on the Open ASR Leaderboard it beats Whisper large-v3 on English word error rate at roughly a third of the parameters. Use `nemo-canary-1b-v2` for 25 EU languages — it is larger and slower. |
| `languages` | Comma-separated. Must match what the model supports, and the VoiceBM add-on's `languages` option should agree. |
| `default_language` | Used when Home Assistant does not specify one. |
| `quantization` | `int8` (~0.5GB) or `fp16` (~1.2GB). `int8` is the right default here: this runs on the CPU, and the accuracy cost on English commands is negligible. |
| `log_level` | `DEBUG` if you need to see what the ASR is doing per request. |

There is no GPU option. A Home Assistant add-on cannot be handed the NVIDIA
container runtime, so a `cuda` setting could only fail at model load. For GPU
inference, run the compose stack in `docker/` (see
`docker/docker-compose.gpu.yml`) and point the VoiceBM add-on's `asr_host` and
`asr_port` at that machine instead.

## Requirements

**amd64 only.** The upstream image is published for `linux/amd64` alone, so
there is nothing to install on a Raspberry Pi or other ARM host. On ARM, run any
other Wyoming ASR and point the VoiceBM add-on at it — VoiceBM does not care
which ASR is behind the proxy.

The image is large (it is built on a CUDA base upstream, which is not stripped
because the image is used unmodified), and the models are downloaded into the
add-on's `/data`. Budget a few gigabytes of disk.

## Voice activity detection is off, deliberately

VoiceBM already needs the whole utterance in order to embed it, and Home
Assistant has done its own endpointing before the audio ever arrives. A second
VAD here would only re-segment what is already a single utterance, so this
add-on forces `STT_VAD_ENABLED=false`.

## Backups

The models are weights, not state: they are excluded from backups so that a
snapshot does not carry a gigabyte of files a fresh start would simply
re-download.
