# FILE: voicebm_config.py.template
# TYPE: script
################################################################################

#!/usr/bin/env python3
"""
VoiceBM Configuration Module
Centralized configuration loading from config.json
"""

import json
import os
import tempfile
import stat
from pathlib import Path

# ── install root ────────────────────────────────────────────────────────────
# Every path in VoiceBM hangs off this. The shipped default is the generic
# /home/user/voicebm that deploy_global_services.sh sed-rewrites, but VOICEBM_BASE
# overrides it at runtime — which is how the Docker image points everything at
# /data without rewriting a single source file.
BASE_DIR = Path(os.environ.get("VOICEBM_BASE", "/home/user/voicebm"))
CONFIG_FILE = Path(os.environ.get("VOICEBM_CONFIG", BASE_DIR / "config.json"))
MODEL_DIR = Path(os.environ.get("VOICEBM_MODEL_DIR", BASE_DIR / "models"))


def resolve_path(value, default=None):
    """Resolve a config path value.

    Absolute paths pass through. Bare names and relative paths resolve against
    MODEL_DIR, so config.json can just say "wespeaker_en_voxceleb_resnet34_LM.onnx"
    and work identically on a host install and inside the container.
    """
    if not value:
        value = default
    if not value:
        return None
    p = Path(value)
    return str(p if p.is_absolute() else MODEL_DIR / p)


def _read_config():
    """Whole config.json, or {} if unreadable."""
    try:
        with open(CONFIG_FILE, "r") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"Warning: failed to read {CONFIG_FILE}: {e}")
        return {}


# ── model selection ─────────────────────────────────────────────────────────
# Defaults are deliberately NOT TitaNet-small. resnet34_LM is a third of the
# size, materially more accurate, and — now that the model stays resident — the
# per-utterance cost difference is single-digit milliseconds either way.
DEFAULT_MODELS = {
    "speaker_model":    "wespeaker_en_voxceleb_resnet34_LM.onnx",
    "speaker_provider": "cpu",
    "speaker_threads":  4,
    "vad_model":        "silero_vad.onnx",
    "vad_provider":     "cpu",
    "vad_threshold":    0.5,
    "vad_min_silence_s": 0.35,
    "vad_min_speech_s":  0.25,
    # Level-normalize audio before embedding. The speaker model is not
    # amplitude invariant: the same voice recorded 20dB quieter scores 0.52
    # instead of 0.83 against its own gallery, i.e. below any sensible
    # threshold. Normalizing removes the dependence entirely.
    #
    # Changing this invalidates existing embeddings, because the gallery and
    # the probe must be prepared the same way. Run bin/voicebm_reembed.py after
    # flipping it -- the enrollment recordings are kept precisely so this is
    # possible without asking anyone to re-enrol.
    #
    # The recipe is stamped next to the gallery and checked on load, so the
    # analyzer prints exactly that instruction instead of quietly matching
    # worse. See voicebm_models.check_embedding_recipe.
    "normalize_audio":   True,
    "target_dbfs":       -30.0,
}


def get_models_config():
    """config.json -> models, with defaults filled in.

    Env overrides win over the file so a container can be re-pointed at a
    different model or onto the GPU without editing config.json:
      VOICEBM_SPEAKER_MODEL, VOICEBM_SPEAKER_PROVIDER, VOICEBM_SPEAKER_THREADS,
      VOICEBM_VAD_MODEL, VOICEBM_VAD_PROVIDER
    """
    cfg = dict(DEFAULT_MODELS)
    cfg.update(_read_config().get("models", {}) or {})

    for env_key, cfg_key in (
        ("VOICEBM_SPEAKER_MODEL",    "speaker_model"),
        ("VOICEBM_SPEAKER_PROVIDER", "speaker_provider"),
        ("VOICEBM_SPEAKER_THREADS",  "speaker_threads"),
        ("VOICEBM_VAD_MODEL",        "vad_model"),
        ("VOICEBM_VAD_PROVIDER",     "vad_provider"),
    ):
        if os.environ.get(env_key):
            cfg[cfg_key] = os.environ[env_key]

    return cfg


def get_mqtt_config():
    """
    Load MQTT configuration from config.json.

    Env vars (MQTT_BROKER / MQTT_PORT / MQTT_USER / MQTT_PASS) override the
    file. In Docker the broker lives in a sibling container, so the address has
    to come from the environment rather than a baked-in config.json.

    Returns:
        dict: MQTT configuration with keys: broker, port, user, password
    """
    mc = {
        'broker': 'localhost',
        'port': 1883,
        'user': 'mqtt-user',
        'password': '',
    }
    mc.update(_read_config().get('mqtt', {}) or {})

    if os.environ.get('MQTT_BROKER'):
        mc['broker'] = os.environ['MQTT_BROKER']
    if os.environ.get('MQTT_PORT'):
        mc['port'] = int(os.environ['MQTT_PORT'])
    if os.environ.get('MQTT_USER'):
        mc['user'] = os.environ['MQTT_USER']
    if os.environ.get('MQTT_PASS'):
        mc['password'] = os.environ['MQTT_PASS']

    mc['port'] = int(mc.get('port', 1883))
    return mc


# ── availability / Home Assistant liveness ──────────────────────────────────
# Every VoiceBM service publishes "online" here on connect and registers "offline"
# as its MQTT Last Will. Discovery payloads point at it, so when a service dies
# (or the host drops off) its Home Assistant entities go Unavailable instead of
# sitting on a stale retained value forever.

def availability_topic(service):
    return f"voicebm/status/{service}"


def attach_availability(client, service):
    """Register the LWT for `service`. MUST be called BEFORE client.connect() —
    the will is sent as part of the CONNECT packet, so setting it afterwards is
    silently useless."""
    client.will_set(availability_topic(service), "offline", qos=1, retain=True)


def publish_online(client, service):
    """Announce this service as available. Call from on_connect."""
    client.publish(availability_topic(service), "online", qos=1, retain=True)


def availability_block(service):
    """The discovery-payload fragment that binds an entity to `service`'s
    liveness. Merge into every discovery config dict."""
    return {
        "availability_topic": availability_topic(service),
        "payload_available": "online",
        "payload_not_available": "offline",
    }


def discovery_defaults(service):
    """Everything every VoiceBM discovery payload should carry.

    Availability, plus has_entity_name.

    has_entity_name tells Home Assistant the `name` field is the entity's name
    *within* its device, so HA composes "<device> <entity>" — "Voice Biometrics
    Active Speaker", "Michael Voice". Without it, `name` is treated as the whole
    entity name, which is actively wrong for the per-person entities: every
    enrolled person publishes an entity literally named "Voice", so they all
    slugify to binary_sensor.voice and HA disambiguates with _2/_3 suffixes
    assigned in whatever order discovery happened to arrive. Two people meant
    two indistinguishable, order-dependent entity IDs.

    NOTE: entity_id is assigned once, at first registration, and is sticky.
    Adding this renames existing entities in the UI but does NOT renumber their
    entity_ids — delete the device in Home Assistant and let discovery recreate
    it to pick up the new IDs.
    """
    block = availability_block(service)
    block["has_entity_name"] = True
    return block


def get_audio_server_config():
    """
    Load audio server configuration from config.json
    
    Returns:
        dict: Audio server configuration with keys: host, port, base_url
    """
    try:
        with open(CONFIG_FILE, 'r') as f:
            config = json.load(f)
            return config['audio_server']
    except:
        return {
            'host': 'localhost',
            'port': 9090,
            'base_url': 'http://localhost:9090'
        }


def get_hosts_config():
    """
    Load host addresses from config.json
    
    Returns:
        dict: Host configuration with keys like home_assistant, orin_agx
    """
    try:
        with open(CONFIG_FILE, 'r') as f:
            config = json.load(f)
            return config.get('hosts', {})
    except:
        return {}


def get_paths_config():
    """
    Load path configuration from config.json
    
    Returns:
        dict: Path configuration
    """
    try:
        with open(CONFIG_FILE, 'r') as f:
            config = json.load(f)
            return config.get('paths', {})
    except:
        return {
            'voicebm_base': '/home/user/voicebm',
            'enroll_dir': '/home/user/voicebm/enroll',
            'recordings_dir': '/home/user/voicebm/recordings',
            'embeddings_dir': '/home/user/voicebm/embeddings',
            'meta_dir': '/home/user/voicebm/meta',
            'out_dir': '/home/user/voicebm/out',
            'pending_active_dir': '/home/user/voicebm/pending_active',
            'sherpa_bin': '/home/user/.local/bin/sherpa_embed.py',
            'sherpa_model': '/home/user/sherpa_models/nemo_en_titanet_small.onnx'
        }


def get_thresholds_config():
    """
    Load threshold configuration from config.json
    
    Returns:
        dict: Threshold configuration with keys: passive, active
    """
    try:
        with open(CONFIG_FILE, 'r') as f:
            config = json.load(f)
            return config.get('thresholds', {'passive': 0.22, 'active': 0.50})
    except:
        return {'passive': 0.22, 'active': 0.50}


def get_room_config(room_name):
    """
    Load configuration for a specific room
    
    Args:
        room_name: Name of the room (e.g., 'living', 'bedroom')
    
    Returns:
        dict: Room configuration with keys: rtsp_url, recorder_enabled
    """
    try:
        with open(CONFIG_FILE, 'r') as f:
            config = json.load(f)
            rooms = config.get('rooms', {})
            return rooms.get(room_name, {})
    except:
        return {}


# ============================================================================
# VOICEBM TUNABLES (v2.0)
# ============================================================================
# General "voicebm" section in config.json holds engine tunables that are not
# MQTT/paths/thresholds/rooms. Defaults below are the safe shipping values.

# Default gallery cap: oldest sample drops off once a person exceeds this many
# enrolled embeddings. Sits in the architect's 50-100 range. This is the drift
# control for auto-enrollment loops: voice naturally adapts as old samples age out.
DEFAULT_GALLERY_MAX = 75

# Default active-pipeline lead trim (milliseconds). 0 = OFF (no trim).
# Set this to roughly the length of the wake-word chime so the chime is stripped
# from the audio BEFORE embedding on the active pipeline. Stored WAV is untouched;
# only the embedding input is trimmed.
DEFAULT_ACTIVE_LEAD_TRIM_MS = 0

# Default ID-injection switch state. True = ON (prepend identity tag to the
# transcript). config.json is the single source of truth for this switch so the
# dashboard and Home Assistant stay in sync across restarts.
DEFAULT_INJECT_IDENTITY = True

# Default transcript-preferred switch state. True = ON (publish the gate-enforced
# transcript to voicebm/transcript/preferred). Turn OFF to keep bridge-driven
# speech out of the preferred topic (the debug topic is never gated). config.json
# is the single source of truth so the dashboard and HA stay in sync.
DEFAULT_TRANSCRIPT_PREFERRED = True

# ── adaptive (automatic) enrollment ─────────────────────────────────────────
# When a full utterance matches an already-enrolled person *confidently enough*,
# fold that sample straight into their gallery instead of parking it in the
# pending buffer for manual review. The gallery then keeps up with how someone
# actually sounds across different microphones, rooms and distances, without
# anyone doing enrollment chores.
#
# This is a poisoning risk if it is tuned loosely, and the failure compounds:
# one wrong sample drags the centroid toward the wrong voice, which makes the
# next wrong sample easier to accept. Three guards, all of which must pass:
#
#   auto_enroll_threshold   confidence floor. MUST be meaningfully above the
#                           matching threshold — matching answers "who is this
#                           most like", auto-enrollment has to answer "this is
#                           definitely them". 0 = OFF (the default).
#   auto_enroll_margin      the best match must beat the RUNNER-UP by this much.
#                           This is what stops two people in the same house from
#                           being folded into each other: if a sample looks a bit
#                           like both, it is not clearly either.
#   auto_enroll_min_seconds too-short clips make poor enrollment material.
#
# gallery_max is the fourth guard and already exists: samples roll off oldest
# first, so a bad one is transient rather than permanent, and genuine voice
# drift is tracked rather than averaged against years-old audio.
DEFAULT_AUTO_ENROLL_THRESHOLD = 0.0     # OFF until deliberately enabled
DEFAULT_AUTO_ENROLL_MARGIN = 0.10
DEFAULT_AUTO_ENROLL_MIN_SECONDS = 1.5


# ── training mode ───────────────────────────────────────────────────────────
# What the pending buffer is FOR.
#
# OFF (default): pending holds only voices VoiceBM could not place. That keeps
#   the five slots for people who genuinely need naming — a guest, a partner —
#   rather than filling them with samples of someone already enrolled.
#
# ON: samples that matched a known person but fell short of the auto-enrollment
#   bar also queue for review. Turn this on to teach an existing person a new
#   acoustic condition: a different microphone, a different room, a head cold.
#   Without it those samples are discarded, which leaves a chicken-and-egg —
#   a gallery built on one microphone scores low on a second microphone, so the
#   samples that would broaden it never qualify to be kept.
#
# Deliberately a switch rather than always-on: the pending buffer is five deep,
# and a talkative enrolled person will evict a guest's only clip before anyone
# gets round to naming them.
DEFAULT_TRAINING_MODE = False

# ── returning-speaker tracking ──────────────────────────────────────────────
# VoiceBM knows who is speaking and when they last did, so it is the right place
# to answer "is this someone coming back after a while?" — the thing a greeting
# needs. It publishes the signal; what to DO with it (greet, log, arm something)
# is Home Assistant's business.
#
# greet_after_seconds   silence after which someone counts as returning.
# greet_min_confidence  identity confidence required before saying it OUT LOUD.
#     Deliberately stricter than the matching threshold. A false accept
#     currently mis-tags a transcript, which is invisible; greeting someone by
#     the wrong name is audible, lands in front of guests, and is exactly the
#     kind of error that destroys trust in the whole system. Set it high.
DEFAULT_GREET_AFTER_SECONDS = 1800      # 30 minutes
DEFAULT_GREET_MIN_CONFIDENCE = 0.80


# ── unknown-speaker policy ──────────────────────────────────────────────────
# What happens when VoiceBM cannot say who is speaking.
#
#   "allow"   (default) the transcript goes through as 'user'. Anyone can talk
#             to the assistant, which is how a normal voice setup behaves.
#
#   "decline" the utterance is replaced with a sentinel phrase before it
#             reaches Home Assistant. A sentence-triggered automation matches
#             that phrase and answers with a polite refusal, so the
#             conversation agent is never invoked at all.
#
# The sentinel exists because Wyoming can only hand Home Assistant a
# TRANSCRIPT — there is no "refuse this" signal in the protocol. Swapping the
# text for a phrase no human would utter turns the refusal into something HA's
# own sentence matching can catch before the LLM sees it.
#
# It must be matched by an automation with NO conditions on it. Home Assistant
# has a known behaviour where a sentence trigger whose conditions block it
# falls through to neither the LLM nor the built-in intents, and returns an
# empty response instead. Keeping the decision here — and the automation
# unconditional — avoids that entirely.
DEFAULT_UNKNOWN_SPEAKER_POLICY = "allow"
DEFAULT_UNKNOWN_SPEAKER_SENTINEL = "voicebm unknown speaker"


def get_unknown_speaker_policy():
    """('allow'|'decline', sentinel phrase)."""
    vb = get_voicebm_config()
    policy = str(vb.get('unknown_speaker_policy',
                        DEFAULT_UNKNOWN_SPEAKER_POLICY)).strip().lower()
    if policy not in ('allow', 'decline'):
        policy = DEFAULT_UNKNOWN_SPEAKER_POLICY
    sentinel = str(vb.get('unknown_speaker_sentinel',
                          DEFAULT_UNKNOWN_SPEAKER_SENTINEL)).strip()
    return policy, (sentinel or DEFAULT_UNKNOWN_SPEAKER_SENTINEL)


def get_greet_config():
    vb = get_voicebm_config()

    def _f(key, default):
        try:
            return float(vb.get(key, default))
        except (TypeError, ValueError):
            return default

    return {
        "after_seconds":  max(0.0, _f("greet_after_seconds", DEFAULT_GREET_AFTER_SECONDS)),
        "min_confidence": max(0.0, _f("greet_min_confidence", DEFAULT_GREET_MIN_CONFIDENCE)),
    }


def get_training_mode():
    """True when uncertain matches of KNOWN people should also queue for review."""
    try:
        return bool(get_voicebm_config().get('training_mode', DEFAULT_TRAINING_MODE))
    except Exception:
        return DEFAULT_TRAINING_MODE


def get_auto_enroll_config():
    """Adaptive-enrollment tunables from config.json -> voicebm."""
    vb = get_voicebm_config()

    def _f(key, default):
        try:
            return float(vb.get(key, default))
        except (TypeError, ValueError):
            return default

    return {
        "threshold":   max(0.0, _f("auto_enroll_threshold", DEFAULT_AUTO_ENROLL_THRESHOLD)),
        "margin":      max(0.0, _f("auto_enroll_margin", DEFAULT_AUTO_ENROLL_MARGIN)),
        "min_seconds": max(0.0, _f("auto_enroll_min_seconds", DEFAULT_AUTO_ENROLL_MIN_SECONDS)),
    }


def get_voicebm_config():
    """
    Load the general 'voicebm' tunables section from config.json.

    Returns:
        dict: voicebm section (may be empty if not present)
    """
    try:
        with open(CONFIG_FILE, 'r') as f:
            config = json.load(f)
            return config.get('voicebm', {})
    except:
        return {}


def get_gallery_max():
    """
    Configurable maximum number of embeddings retained per person gallery.

    Read from config.json -> voicebm.gallery_max. Falls back to
    DEFAULT_GALLERY_MAX if unset or invalid.

    Returns:
        int: gallery cap (>= 1)
    """
    try:
        value = int(get_voicebm_config().get('gallery_max', DEFAULT_GALLERY_MAX))
        if value < 1:
            return DEFAULT_GALLERY_MAX
        return value
    except:
        return DEFAULT_GALLERY_MAX


def get_active_lead_trim_ms():
    """
    Configurable lead-trim in milliseconds for the ACTIVE pipeline.

    Read from config.json -> voicebm.active_lead_trim_ms. Falls back to
    DEFAULT_ACTIVE_LEAD_TRIM_MS (0 = off) if unset or invalid.

    Returns:
        int: milliseconds to strip from the front of active audio before
             embedding (0 = no trim)
    """
    try:
        value = int(get_voicebm_config().get('active_lead_trim_ms', DEFAULT_ACTIVE_LEAD_TRIM_MS))
        if value < 0:
            return 0
        return value
    except:
        return DEFAULT_ACTIVE_LEAD_TRIM_MS


def get_inject_identity():
    """
    ID-injection switch state.

    Read from config.json -> voicebm.inject_identity. Falls back to
    DEFAULT_INJECT_IDENTITY if unset or invalid. config.json is the single
    source of truth shared by the dashboard and Home Assistant.

    Returns:
        bool: True if identity injection is ON
    """
    try:
        return bool(get_voicebm_config().get('inject_identity', DEFAULT_INJECT_IDENTITY))
    except:
        return DEFAULT_INJECT_IDENTITY


def get_transcript_preferred():
    """
    Transcript-preferred switch state.

    Read from config.json -> voicebm.transcript_preferred. Falls back to
    DEFAULT_TRANSCRIPT_PREFERRED if unset or invalid. config.json is the single
    source of truth shared by the dashboard and Home Assistant.

    Returns:
        bool: True if the preferred transcript topic should be published
    """
    try:
        return bool(get_voicebm_config().get('transcript_preferred', DEFAULT_TRANSCRIPT_PREFERRED))
    except:
        return DEFAULT_TRANSCRIPT_PREFERRED


def enforce_gallery_cap(metadata, person_dir, gallery_max=None):
    """
    Enforce the per-person gallery rollover cap (B-05/B-06).

    SHARED UTILITY - called identically by every enrollment path
    (active pending enroll, passive cluster label). One rule, one place.

    Given a person's metadata dict (already containing the freshly-appended
    sample) and that person's enrollment directory, this trims the gallery
    down to gallery_max samples by dropping the OLDEST samples first. For each
    dropped sample it deletes the on-disk embedding (.txt) and recording (.wav)
    referenced by that sample, then returns the updated metadata.

    Sample age is determined by 'enrolled_at' (ISO8601). Samples without an
    'enrolled_at' are treated as oldest (dropped first) so malformed legacy
    entries age out rather than pin the gallery.

    Args:
        metadata: dict with a 'samples' list (each: embedding, recording,
                  enrolled_at, ...). Modified in place and returned.
        person_dir: pathlib.Path to /enroll/{person_id}
        gallery_max: optional override; defaults to get_gallery_max()

    Returns:
        dict: the updated metadata (samples trimmed, total_samples refreshed)
    """
    from pathlib import Path as _Path

    if gallery_max is None:
        gallery_max = get_gallery_max()

    person_dir = _Path(person_dir)
    samples = metadata.get('samples', [])

    if len(samples) <= gallery_max:
        # Nothing to trim; keep total_samples honest and return.
        metadata['total_samples'] = len(samples)
        return metadata

    # Oldest-first ordering. Missing enrolled_at sorts as "" => oldest.
    samples_sorted = sorted(samples, key=lambda s: s.get('enrolled_at', ''))

    drop_count = len(samples_sorted) - gallery_max
    to_drop = samples_sorted[:drop_count]
    to_keep = samples_sorted[drop_count:]

    for sample in to_drop:
        for rel_key in ('embedding', 'recording'):
            rel = sample.get(rel_key)
            if not rel:
                continue
            try:
                fpath = person_dir / rel
                if fpath.exists():
                    fpath.unlink()
            except Exception as e:
                print(f"[gallery_cap] Failed to delete {rel_key} for "
                      f"{sample.get('event_id', '?')}: {e}")
        print(f"[gallery_cap] Rolled off oldest sample: "
              f"{sample.get('event_id', '?')} "
              f"(enrolled_at={sample.get('enrolled_at', 'unknown')})")

    metadata['samples'] = to_keep
    metadata['total_samples'] = len(to_keep)
    print(f"[gallery_cap] Trimmed gallery to {len(to_keep)}/{gallery_max} samples")

    return metadata


def update_voicebm_config_key(key, value):
    """
    Write a single key into the 'voicebm' section of config.json (v2.0 tunables).

    Used by the HA number entities (Gallery Max, Active Lead Trim) and the
    dashboard/HA switches so a change persists across restarts. Reads-modifies-
    writes the whole file to preserve every other setting. Returns True on success.

    The write is ATOMIC: the new content is written to a temp file in the same
    directory and then os.replace()'d over config.json. os.replace is atomic on
    POSIX, so a reader always sees either the complete old file or the complete
    new file — never a truncated or half-written one. This prevents the
    config.json corruption that a plain open('w')+dump can cause if the process
    is interrupted mid-write or two writers overlap.

    Args:
        key: e.g. 'gallery_max', 'active_lead_trim_ms', 'inject_identity'
        value: value to store
    """
    try:
        if CONFIG_FILE.exists():
            with open(CONFIG_FILE, 'r') as f:
                config = json.load(f)
        else:
            config = {}
        vb = config.get('voicebm', {})
        vb[key] = value
        config['voicebm'] = vb

        # Atomic write: temp file in the same dir, fsync, then atomic rename.
        # Preserve the original file's permissions — mkstemp creates 0600, and
        # os.replace keeps the temp file's mode, which would silently strip
        # config.json from world-readable (644) down to owner-only (600) and
        # lock out any service/user that reads it. Copy the existing mode (or
        # default to 0644 on first create) onto the temp file before the swap.
        dir_name = CONFIG_FILE.parent
        try:
            prev_mode = stat.S_IMODE(os.stat(CONFIG_FILE).st_mode)
        except OSError:
            prev_mode = 0o644
        fd, tmp_path = tempfile.mkstemp(prefix=".config.", suffix=".tmp", dir=str(dir_name))
        try:
            with os.fdopen(fd, 'w') as f:
                json.dump(config, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp_path, prev_mode)
            os.replace(tmp_path, str(CONFIG_FILE))
        except Exception:
            # Clean up the temp file if the swap didn't happen
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        return True
    except Exception as e:
        print(f"Failed to update voicebm.{key} in config.json: {e}")
        return False


if __name__ == "__main__":
    # Test configuration loading
    print("Testing VoiceBM configuration loading...")
    print(f"MQTT Config: {get_mqtt_config()}")
    print(f"Audio Server Config: {get_audio_server_config()}")
    print(f"Thresholds: {get_thresholds_config()}")
    print(f"Gallery Max: {get_gallery_max()}")
    print(f"Active Lead Trim (ms): {get_active_lead_trim_ms()}")



################################################################################
