# Moving VoiceBM to another machine

The gallery is the only irreplaceable thing here — voiceprints and the
recordings behind them, accumulated over real use. Everything else is
re-downloadable or regenerated. A full export is a couple of megabytes.

## Export from the current host

```bash
cd VoiceBM/scripts
./voicebm-migrate.sh backup voicebm-backup.tar.gz
```

Prints a manifest and writes the archive:

```
speaker_model=wespeaker_en_voxceleb_resnet34_LM.onnx
embedding_dim=256
people=2
samples=26
```

Safe to run while the stack is up. Copy the archive to the target host.

## Import on the new host

```bash
git clone <your repo> && cd VoiceBM/docker
cp .env.example .env          # set MQTT_PASS, MQTT_BROKER
cd ../scripts
./voicebm-migrate.sh restore voicebm-backup.tar.gz
cd ../docker && docker compose up -d
```

Models download automatically on first start (~26MB speaker + VAD, plus the
ASR model). Confirm the gallery loaded:

```bash
docker compose logs analyzer | grep "enrolled speakers"
```

## What moves, and what does not

| | |
|---|---|
| `enroll/` | **the gallery** — voiceprints and their recordings |
| `config.json` | thresholds, auto-enroll, training mode, model selection |
| `out/thresholds.json` | per-person threshold overrides |
| `meta/` | dashboard state, enrolled-device tracking |
| ~~`models/`~~ | re-downloaded on first start |
| ~~`stt_requests/`~~ | in-flight audio, seconds old |
| ~~`pending_active/`~~ | unreviewed clips, expire in an hour |
| ~~`recordings/`~~ | passive captures, not part of identity |

## The one thing that can go wrong

**Embeddings only mean something to the model that produced them.** Restore a
gallery onto a host running a different speaker model and you do not get an
error — you get confident nonsense, because the numbers still compare, they
just no longer describe voices.

The archive records the model, and `restore` refuses on a mismatch:

```
OK  archive model : wespeaker_en_voxceleb_resnet34_LM.onnx
!!  target model  : nemo_en_titanet_small.onnx
XX  speaker model mismatch. [...] identification would be confidently
    wrong rather than obviously broken.
```

The volume is left untouched when it refuses. Either match the model on the
target (recommended) or pass `--force` if you genuinely intend to re-enrol
everyone from scratch.

`restore` also copies any existing gallery to `/data/.pre-restore-<timestamp>`
before overwriting.

## Inspect an archive without restoring

```bash
./voicebm-migrate.sh inspect voicebm-backup.tar.gz
```

## Also worth moving

Not in the archive, because they are yours rather than VoiceBM's:

- `docker/.env` — broker address and credentials (gitignored; recreate on the target)
- Home Assistant automations and the conversation-agent prompt (`docs/ha-*`)
- If HA's broker moves too, update `MQTT_BROKER` on the target

## Routine backups

The same command works as a backup, not just a migration:

```bash
./voicebm-migrate.sh backup "backups/voicebm-$(date +%F).tar.gz"
```

Worth doing before changing the speaker model or bulk-editing enrollments.

## Environment

| Variable | Purpose |
|---|---|
| `VOICEBM_DATA_VOLUME` | volume name (default `docker_voicebm-data`) |
| `VOICEBM_SPEAKER_MODEL` | expected model on restore, for the mismatch check |
