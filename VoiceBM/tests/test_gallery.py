#!/usr/bin/env python3
"""
Tests for the parts of VoiceBM that can run without models or a broker:
gallery normalization, matching, and the role split.

Run:  python -m pytest tests/ -v
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import pytest

# Point the config layer at a scratch install root BEFORE importing anything
# that reads it at import time.
_TMP = tempfile.mkdtemp(prefix="voicebm-test-")
os.environ["VOICEBM_BASE"] = _TMP
os.environ["VOICEBM_CONFIG"] = os.path.join(_TMP, "config.json")
os.environ["VOICEBM_MODEL_DIR"] = os.path.join(_TMP, "models")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))

import voicebm_config  # noqa: E402


def _write_config(data):
    with open(os.environ["VOICEBM_CONFIG"], "w") as f:
        json.dump(data, f)


# ── config layer ────────────────────────────────────────────────────────────

def test_model_defaults_are_not_titanet():
    _write_config({})
    cfg = voicebm_config.get_models_config()
    assert cfg["speaker_model"] == "wespeaker_en_voxceleb_resnet34_LM.onnx"


def test_env_overrides_config_file():
    _write_config({"models": {"speaker_model": "from_file.onnx"}})
    assert voicebm_config.get_models_config()["speaker_model"] == "from_file.onnx"

    os.environ["VOICEBM_SPEAKER_MODEL"] = "from_env.onnx"
    try:
        assert voicebm_config.get_models_config()["speaker_model"] == "from_env.onnx"
    finally:
        del os.environ["VOICEBM_SPEAKER_MODEL"]


def test_resolve_path_bare_name_lands_in_model_dir():
    resolved = voicebm_config.resolve_path("model.onnx")
    assert resolved == str(Path(os.environ["VOICEBM_MODEL_DIR"]) / "model.onnx")


def test_resolve_path_absolute_passes_through(tmp_path):
    # tmp_path is absolute on whatever platform the tests run on; a literal
    # POSIX path would be reinterpreted as drive-relative on Windows.
    p = str(tmp_path / "custom" / "model.onnx")
    assert voicebm_config.resolve_path(p) == p


def test_mqtt_env_overrides():
    _write_config({"mqtt": {"broker": "file-host", "port": 1883}})
    assert voicebm_config.get_mqtt_config()["broker"] == "file-host"

    os.environ["MQTT_BROKER"] = "env-host"
    os.environ["MQTT_PORT"] = "8883"
    try:
        mc = voicebm_config.get_mqtt_config()
        assert mc["broker"] == "env-host"
        assert mc["port"] == 8883 and isinstance(mc["port"], int)
    finally:
        del os.environ["MQTT_BROKER"], os.environ["MQTT_PORT"]


def test_availability_block_shape():
    block = voicebm_config.availability_block("analyzer")
    assert block["availability_topic"] == "voicebm/status/analyzer"
    assert block["payload_available"] == "online"
    assert block["payload_not_available"] == "offline"


# ── gallery math ────────────────────────────────────────────────────────────
# Imported lazily: voicebm_stt_service pulls in paho at module scope.

def _svc():
    return pytest.importorskip(
        "voicebm_stt_service",
        reason="paho-mqtt not installed",
    )


def _unit(v):
    v = np.asarray(v, dtype=np.float32)
    return v / np.linalg.norm(v)


def test_centroid_ignores_sample_magnitude(tmp_path):
    """The old code averaged raw embeddings, so a loud/long sample with a large
    norm dragged the centroid toward itself. With per-sample normalization the
    centroid depends only on direction."""
    svc = _svc()

    enroll = tmp_path / "enroll" / "alice" / "embeddings"
    enroll.mkdir(parents=True)
    (tmp_path / "enroll" / "alice" / "metadata.json").write_text(
        json.dumps({"display_name": "Alice"})
    )

    a = _unit([1.0, 0.0, 0.0])
    b = _unit([0.0, 1.0, 0.0])
    np.savetxt(enroll / "s1.txt", a)
    np.savetxt(enroll / "s2.txt", b * 50.0)  # same direction, 50x the magnitude

    svc.ENROLL_DIR = str(tmp_path / "enroll")
    gallery = svc.load_gallery()

    centroid = gallery[("alice", "Alice")]
    # Equal weight => 45 degrees between the two axes.
    assert centroid[0] == pytest.approx(centroid[1], abs=1e-5)
    assert np.linalg.norm(centroid) == pytest.approx(1.0, abs=1e-5)


def test_identify_picks_nearest_and_respects_threshold(tmp_path):
    svc = _svc()

    root = tmp_path / "enroll"
    for name, vec in (("alice", [1, 0, 0]), ("bob", [0, 1, 0])):
        d = root / name / "embeddings"
        d.mkdir(parents=True)
        np.savetxt(d / "s1.txt", _unit(vec))

    svc.ENROLL_DIR = str(root)
    gallery = svc.load_gallery()

    sid, name, conf = svc.identify_speaker(_unit([1, 0, 0]), gallery, 0.5)
    assert sid == "alice" and conf == pytest.approx(1.0, abs=1e-5)

    # Exactly between the two: cosine ~0.707 to each, so it passes a 0.5
    # threshold but fails a 0.8 one.
    mid = _unit([1, 1, 0])
    sid, _, conf = svc.identify_speaker(mid, gallery, 0.5)
    assert sid in ("alice", "bob") and conf == pytest.approx(0.7071, abs=1e-3)

    sid, _, conf = svc.identify_speaker(mid, gallery, 0.8)
    assert sid is None
    assert conf == pytest.approx(0.7071, abs=1e-3)  # score still reported


def test_identify_rejects_dimension_mismatch(tmp_path):
    """Swapping speaker models changes the embedding size. Matching a 3-dim
    probe against a 192-dim gallery must refuse, not crash or return noise."""
    svc = _svc()

    d = tmp_path / "enroll" / "alice" / "embeddings"
    d.mkdir(parents=True)
    np.savetxt(d / "s1.txt", _unit(np.ones(192)))

    svc.ENROLL_DIR = str(tmp_path / "enroll")
    gallery = svc.load_gallery()

    sid, name, conf = svc.identify_speaker(_unit([1, 0, 0]), gallery, 0.5)
    assert sid is None and conf == 0.0


def test_empty_gallery_is_falsy_and_safe():
    svc = _svc()
    assert not svc.build_gallery_index({})
    assert svc.identify_speaker(_unit([1, 0, 0]), {}, 0.5) == (None, None, 0.0)


def test_identify_normalizes_a_raw_probe(tmp_path):
    """Callers outside the embed path may hand over an unnormalized vector.
    Scale must not change the score."""
    svc = _svc()

    d = tmp_path / "enroll" / "alice" / "embeddings"
    d.mkdir(parents=True)
    np.savetxt(d / "s1.txt", _unit([1, 0, 0]))
    svc.ENROLL_DIR = str(tmp_path / "enroll")
    gallery = svc.load_gallery()

    _, _, c1 = svc.identify_speaker(np.array([1.0, 0.0, 0.0]), gallery, 0.5)
    _, _, c2 = svc.identify_speaker(np.array([99.0, 0.0, 0.0]), gallery, 0.5)
    assert c1 == pytest.approx(c2, abs=1e-5)


# ── role split ──────────────────────────────────────────────────────────────

def test_roles_do_not_both_own_commands():
    """The bug this split fixes: two services both acting on one HA button
    press. Exactly one role may own each responsibility."""
    import subprocess

    probe = (
        "import os,sys;"
        "sys.path.insert(0, os.environ['BIN']);"
        "import voicebm_stt_service as s;"
        "print(int(s.OWNS_ANALYSIS), int(s.OWNS_COMMANDS), "
        "int(s.OWNS_DISCOVERY), int(s.OWNS_SWITCHES))"
    )
    env_base = dict(os.environ, BIN=str(Path(__file__).resolve().parents[1] / "bin"))

    flags = {}
    for role in ("analyzer", "publisher"):
        out = subprocess.run(
            [sys.executable, "-c", probe],
            env=dict(env_base, VOICEBM_ROLE=role),
            capture_output=True, text=True,
        )
        if out.returncode != 0:
            pytest.skip(f"could not import service ({out.stderr.strip()[:120]})")
        # The module prints banner lines on import ("[emote] ...") — the flags
        # are the last line.
        flags[role] = [int(x) for x in out.stdout.strip().splitlines()[-1].split()]

    for i, what in enumerate(("analysis", "commands", "discovery", "switches")):
        owners = sum(flags[r][i] for r in flags)
        assert owners == 1, f"{what} owned by {owners} roles, must be exactly 1"


# ── adaptive enrollment guards ──────────────────────────────────────────────
# Auto-enrollment feeds its own input: a wrongly-accepted sample drags the
# centroid toward the wrong voice, which makes the next wrong sample easier to
# accept. These tests pin the guards that stop that runaway.

def _gallery_with(tmp_path, people):
    svc = _svc()
    root = tmp_path / "enroll"
    for name, vec in people.items():
        d = root / name / "embeddings"
        d.mkdir(parents=True)
        np.savetxt(d / "s1.txt", _unit(vec))
        (root / name / "metadata.json").write_text(
            json.dumps({"display_name": name.title(), "samples": []})
        )
    svc.ENROLL_DIR = str(root)
    return svc, svc.load_gallery(), root


def test_margin_reports_runner_up(tmp_path):
    svc, gallery, _ = _gallery_with(tmp_path, {"alice": [1, 0, 0], "bob": [0, 1, 0]})

    best, second = svc.match_margin(_unit([1, 0, 0]), gallery)
    assert best == pytest.approx(1.0, abs=1e-5)
    assert second == pytest.approx(0.0, abs=1e-5)

    # Ambiguous probe: close to both, so the margin collapses.
    best, second = svc.match_margin(_unit([1, 1, 0]), gallery)
    assert best == pytest.approx(second, abs=1e-5)


def test_margin_single_person_gallery(tmp_path):
    """One enrolled person means no runner-up to be confused with, so the
    margin must not block. The confidence floor guards that case instead."""
    svc, gallery, _ = _gallery_with(tmp_path, {"alice": [1, 0, 0]})
    best, second = svc.match_margin(_unit([1, 0, 0]), gallery)
    assert best == pytest.approx(1.0, abs=1e-5)
    assert second == -1.0


def test_margin_handles_empty_and_mismatched(tmp_path):
    svc = _svc()
    assert svc.match_margin(_unit([1, 0, 0]), {}) == (-1.0, -1.0)

    _, gallery, _ = _gallery_with(tmp_path, {"alice": list(np.ones(192))})
    assert svc.match_margin(_unit([1, 0, 0]), gallery) == (-1.0, -1.0)


def test_auto_enroll_off_by_default(tmp_path, monkeypatch):
    """Shipping default must be OFF — this changes the gallery without asking."""
    svc, gallery, root = _gallery_with(tmp_path, {"alice": [1, 0, 0]})
    _write_config({})
    assert svc.get_auto_enroll_config()["threshold"] == 0.0

    called = svc.maybe_auto_enroll(
        None, {"gallery": gallery}, "alice", "Alice", 0.99,
        _unit([1, 0, 0]), tmp_path / "nope.wav", "req1",
    )
    assert called is False


def test_auto_enroll_rejects_unknown_speaker(tmp_path):
    """Only ever strengthens an existing person — never creates one."""
    svc, gallery, _ = _gallery_with(tmp_path, {"alice": [1, 0, 0]})
    _write_config({"voicebm": {"auto_enroll_threshold": 0.5}})
    assert svc.maybe_auto_enroll(
        None, {"gallery": gallery}, None, None, 0.99,
        _unit([1, 0, 0]), tmp_path / "x.wav", "r",
    ) is False


def test_auto_enroll_rejects_below_threshold(tmp_path):
    svc, gallery, _ = _gallery_with(tmp_path, {"alice": [1, 0, 0]})
    _write_config({"voicebm": {"auto_enroll_threshold": 0.80}})
    assert svc.maybe_auto_enroll(
        None, {"gallery": gallery}, "alice", "Alice", 0.79,
        _unit([1, 0, 0]), tmp_path / "x.wav", "r",
    ) is False


def test_auto_enroll_rejects_ambiguous_margin(tmp_path):
    """The household case: a sample that looks like two people is neither."""
    svc, gallery, root = _gallery_with(tmp_path, {"alice": [1, 0, 0], "bob": [0, 1, 0]})
    _write_config({"voicebm": {
        "auto_enroll_threshold": 0.50,
        "auto_enroll_margin": 0.10,
        "auto_enroll_min_seconds": 0.0,
    }})

    wav = tmp_path / "a.wav"
    _write_silent_wav(wav, 3.0)

    # Equidistant between alice and bob: ~0.707 to each, margin ~0.
    assert svc.maybe_auto_enroll(
        None, {"gallery": gallery}, "alice", "Alice", 0.707,
        _unit([1, 1, 0]), wav, "r",
    ) is False
    assert not (root / "alice" / "embeddings" / "auto_0.txt").exists()


def test_auto_enroll_rejects_short_clip(tmp_path):
    svc, gallery, _ = _gallery_with(tmp_path, {"alice": [1, 0, 0]})
    _write_config({"voicebm": {
        "auto_enroll_threshold": 0.50,
        "auto_enroll_min_seconds": 2.0,
    }})
    wav = tmp_path / "short.wav"
    _write_silent_wav(wav, 0.5)
    assert svc.maybe_auto_enroll(
        None, {"gallery": gallery}, "alice", "Alice", 0.99,
        _unit([1, 0, 0]), wav, "r",
    ) is False


def test_auto_enroll_accepts_clear_match(tmp_path):
    """The happy path: confident, unambiguous, long enough."""
    svc, gallery, root = _gallery_with(tmp_path, {"alice": [1, 0, 0], "bob": [0, 1, 0]})
    _write_config({"voicebm": {
        "auto_enroll_threshold": 0.70,
        "auto_enroll_margin": 0.10,
        "auto_enroll_min_seconds": 1.0,
        "gallery_max": 50,
    }})
    wav = tmp_path / "good.wav"
    _write_silent_wav(wav, 3.0)

    class FakeClient:
        published = []
        def publish(self, *a, **k): FakeClient.published.append(a)

    userdata = {"gallery": gallery}
    assert svc.maybe_auto_enroll(
        FakeClient(), userdata, "alice", "Alice", 0.95,
        _unit([1, 0, 0]), wav, "req-happy",
    ) is True

    meta = json.loads((root / "alice" / "metadata.json").read_text())
    assert meta["total_samples"] == 1
    sample = meta["samples"][0]
    assert sample["source"] == "auto_enroll"
    assert sample["confidence"] == pytest.approx(0.95)
    # Files actually landed, and the gallery was reloaded to include them.
    assert (root / "alice" / sample["embedding"]).exists()
    assert (root / "alice" / sample["recording"]).exists()


def _write_silent_wav(path, seconds, rate=16000):
    import wave
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))


# ── training mode ───────────────────────────────────────────────────────────
# The pending buffer is five deep. Whether a recognised-but-uncertain sample is
# allowed to occupy one of those slots is the whole point of this switch: off,
# the slots belong to voices we could not place; on, they can also be used to
# teach an enrolled person a new microphone or room.

def test_training_mode_off_by_default():
    _write_config({})
    assert voicebm_config.get_training_mode() is False


def test_training_mode_reads_config():
    _write_config({"voicebm": {"training_mode": True}})
    assert voicebm_config.get_training_mode() is True
    _write_config({"voicebm": {"training_mode": False}})
    assert voicebm_config.get_training_mode() is False


def test_training_mode_survives_broken_config():
    """A malformed config must not silently start filling pending with knowns."""
    with open(os.environ["VOICEBM_CONFIG"], "w") as f:
        f.write("{ not json")
    assert voicebm_config.get_training_mode() is False


def test_mic_discards_known_below_bar_when_off(tmp_path, monkeypatch):
    """Off: a recognised-but-uncertain sample is dropped, leaving the five
    pending slots for genuinely unknown voices."""
    svc, gallery, root = _gallery_with(tmp_path, {"alice": [1, 0, 0]})
    _write_config({"voicebm": {
        "training_mode": False,
        "auto_enroll_threshold": 0.95,   # high, so the sample cannot auto-enrol
    }})

    added = []
    monkeypatch.setattr(svc, "add_to_pending_buffer",
                        lambda *a, **k: added.append(a) or None)
    monkeypatch.setattr(svc, "identify_speaker",
                        lambda *a, **k: ("alice", "Alice", 0.70))
    monkeypatch.setattr(svc, "verify_person_threshold", lambda sid, *a: sid)
    monkeypatch.setattr(svc.voicebm_models, "embed_samples",
                        lambda *a, **k: _unit([1, 0, 0]))

    svc.handle_mic_segment(None, {"gallery": gallery},
                           np.zeros(16000 * 2, dtype=np.float32), 16000)
    assert added == [], "known-but-uncertain must not consume a pending slot"


def test_mic_queues_known_below_bar_when_on(tmp_path, monkeypatch):
    """On: the same sample is kept for review, so the gallery can learn a new
    microphone instead of scoring low on it forever."""
    svc, gallery, root = _gallery_with(tmp_path, {"alice": [1, 0, 0]})
    _write_config({"voicebm": {
        "training_mode": True,
        "auto_enroll_threshold": 0.95,
    }})

    added = []
    monkeypatch.setattr(svc, "add_to_pending_buffer",
                        lambda *a, **k: added.append(a) or {"id": "p1"})
    monkeypatch.setattr(svc, "publish_pending_status", lambda *a, **k: None)
    monkeypatch.setattr(svc, "identify_speaker",
                        lambda *a, **k: ("alice", "Alice", 0.70))
    monkeypatch.setattr(svc, "verify_person_threshold", lambda sid, *a: sid)
    monkeypatch.setattr(svc.voicebm_models, "embed_samples",
                        lambda *a, **k: _unit([1, 0, 0]))

    svc.handle_mic_segment(None, {"gallery": gallery},
                           np.zeros(16000 * 2, dtype=np.float32), 16000)
    assert len(added) == 1, "training mode must keep the sample for review"


def test_mic_always_queues_unknown(tmp_path, monkeypatch):
    """Unknown voices queue regardless of the switch — that is pending's job."""
    svc, gallery, root = _gallery_with(tmp_path, {"alice": [1, 0, 0]})

    for training in (False, True):
        _write_config({"voicebm": {"training_mode": training,
                                   "auto_enroll_threshold": 0.95}})
        added = []
        monkeypatch.setattr(svc, "add_to_pending_buffer",
                            lambda *a, **k: added.append(a) or {"id": "p1"})
        monkeypatch.setattr(svc, "publish_pending_status", lambda *a, **k: None)
        monkeypatch.setattr(svc, "identify_speaker", lambda *a, **k: (None, None, 0.3))
        monkeypatch.setattr(svc, "verify_person_threshold", lambda sid, *a: None)
        monkeypatch.setattr(svc.voicebm_models, "embed_samples",
                            lambda *a, **k: _unit([0, 1, 0]))

        svc.handle_mic_segment(None, {"gallery": gallery},
                               np.zeros(16000 * 2, dtype=np.float32), 16000)
        assert len(added) == 1, f"unknown must queue with training_mode={training}"


# ── returning-speaker / greeting signal ─────────────────────────────────────
# Greeting the wrong person is an audible, in-front-of-guests error, unlike a
# mis-tagged transcript. These pin the conservatism.

class _RecordingClient:
    def __init__(self): self.sent = {}
    def publish(self, topic, payload=None, **kw): self.sent[topic] = payload


def _session(svc, client, sid="alice", name="Alice", conf=0.95):
    svc.publish_speaker_session(client, sid, name, conf)
    return json.loads(client.sent["voicebm/speaker_session"])


def test_first_sighting_should_greet():
    svc = _svc()
    svc._last_seen.clear()
    _write_config({})
    d = _session(svc, _RecordingClient())
    assert d["should_greet"] is True
    assert d["first_seen_this_session"] is True
    assert d["seconds_away"] is None


def test_second_utterance_does_not_greet():
    """Back-to-back speech is one conversation, not a return."""
    svc = _svc()
    svc._last_seen.clear()
    _write_config({})
    c = _RecordingClient()
    _session(svc, c)
    d = _session(svc, c)
    assert d["should_greet"] is False
    assert d["seconds_away"] == 0


def test_greets_again_after_the_window():
    svc = _svc()
    svc._last_seen.clear()
    _write_config({"voicebm": {"greet_after_seconds": 1800}})
    c = _RecordingClient()
    _session(svc, c)
    # Pretend the last sighting was 31 minutes ago.
    svc._last_seen["alice"] = time.time() - 1860
    d = _session(svc, c)
    assert d["should_greet"] is True
    assert d["seconds_away"] >= 1800


def test_low_confidence_never_greets():
    """The important one: silence beats calling someone the wrong name."""
    svc = _svc()
    svc._last_seen.clear()
    _write_config({"voicebm": {"greet_min_confidence": 0.80}})
    d = _session(svc, _RecordingClient(), conf=0.62)
    assert d["should_greet"] is False, "must not greet on a shaky match"


def test_unknown_speaker_publishes_an_explicit_non_identity():
    """Silence here would leave the PREVIOUS speaker's name standing.

    The topic is retained and the HA wrapper attributes a voice request to
    whoever it names, so an unidentified speaker must actively say "nobody" --
    otherwise a guest talking seconds after a household member runs with that
    member's permissions.
    """
    svc = _svc()
    c = _RecordingClient()
    svc.publish_speaker_session(c, None, None, 0.4)
    payload = json.loads(c.sent["voicebm/speaker_session"])
    assert payload["person_id"] is None
    assert payload["should_greet"] is False


def test_unknown_speaker_does_not_disturb_the_greeting_timer():
    """An unrecognised utterance is not evidence about anyone in particular."""
    svc = _svc()
    svc._last_seen.clear()
    _write_config({})
    c = _RecordingClient()
    _session(svc, c, "alice", "Alice")
    svc.publish_speaker_session(c, None, None, 0.4)
    d = _session(svc, c, "alice", "Alice")
    assert d["should_greet"] is False, "alice was already greeted"


def test_each_person_tracked_separately():
    """Alice speaking must not suppress Bob's greeting."""
    svc = _svc()
    svc._last_seen.clear()
    _write_config({})
    c = _RecordingClient()
    _session(svc, c, "alice", "Alice")
    d = _session(svc, c, "bob", "Bob")
    assert d["should_greet"] is True and d["person_id"] == "bob"


# ── unknown-speaker policy ──────────────────────────────────────────────────

def test_unknown_policy_defaults_to_allow():
    """Default must not lock anyone out of their own house."""
    _write_config({})
    policy, sentinel = voicebm_config.get_unknown_speaker_policy()
    assert policy == "allow"
    assert sentinel == "voicebm unknown speaker"


def test_unknown_policy_decline():
    _write_config({"voicebm": {"unknown_speaker_policy": "decline"}})
    policy, _ = voicebm_config.get_unknown_speaker_policy()
    assert policy == "decline"


def test_unknown_policy_rejects_garbage():
    """A typo must fail OPEN, not silently refuse every request."""
    _write_config({"voicebm": {"unknown_speaker_policy": "declien"}})
    policy, _ = voicebm_config.get_unknown_speaker_policy()
    assert policy == "allow"


def test_unknown_policy_custom_sentinel():
    _write_config({"voicebm": {"unknown_speaker_policy": "decline",
                               "unknown_speaker_sentinel": "reject me please"}})
    policy, sentinel = voicebm_config.get_unknown_speaker_policy()
    assert (policy, sentinel) == ("decline", "reject me please")


def test_unknown_policy_blank_sentinel_falls_back():
    """An empty sentinel would make the automation match everything."""
    _write_config({"voicebm": {"unknown_speaker_policy": "decline",
                               "unknown_speaker_sentinel": "   "}})
    _, sentinel = voicebm_config.get_unknown_speaker_policy()
    assert sentinel == "voicebm unknown speaker"


# ── level normalization ─────────────────────────────────────────────────────
# The speaker model is not amplitude invariant. Measured on a real gallery,
# the same speaker 20dB quieter scored 0.52 instead of 0.83 -- below the
# matching threshold, so a person who steps back from the microphone is
# refused as a stranger. These pin the mechanism that removes that.

def _models():
    return pytest.importorskip("voicebm_models", reason="numpy/sherpa missing")


def test_normalize_volume_hits_target_level():
    m = _models()
    rng = np.random.default_rng(0)
    quiet = (rng.standard_normal(16000) * 0.001).astype(np.float32)

    out = m.normalize_volume(quiet, target_dbfs=-30.0)
    rms_db = 20 * np.log10(np.sqrt(np.mean(out.astype(np.float64) ** 2)))
    assert rms_db == pytest.approx(-30.0, abs=0.5)


def test_normalize_volume_is_level_invariant():
    """The whole point: differently-scaled copies of one signal must come out
    the same, so gallery and probe land in the same place regardless of how
    loud the speaker was."""
    m = _models()
    rng = np.random.default_rng(1)
    base = (rng.standard_normal(16000) * 0.05).astype(np.float32)

    ref = m.normalize_volume(base)
    for gain_db in (-30, -20, -12, -6, 6):
        scaled = (base * (10 ** (gain_db / 20))).astype(np.float32)
        out = m.normalize_volume(scaled)
        # Same direction, to within clipping.
        cos = float(out @ ref / (np.linalg.norm(out) * np.linalg.norm(ref)))
        assert cos > 0.999, f"{gain_db}dB copy diverged (cos={cos:.5f})"


def test_normalize_volume_survives_silence():
    """Digital silence has no level to normalize to -- must not divide by zero
    or return NaNs that would poison an embedding."""
    m = _models()
    silence = np.zeros(16000, dtype=np.float32)
    out = m.normalize_volume(silence)
    assert np.all(np.isfinite(out))
    assert np.allclose(out, 0.0)


def test_normalize_volume_clamps_to_valid_range():
    m = _models()
    loud = (np.ones(16000) * 0.9).astype(np.float32)
    out = m.normalize_volume(loud, target_dbfs=0.0)
    assert out.max() <= 1.0 and out.min() >= -1.0
    assert out.dtype == np.float32

# ── dashboard recording playback ────────────────────────────────────────────
# The dashboard serves recordings from its own origin because a browser cannot
# always reach the WAV server's port: under Home Assistant Ingress the page is
# loaded from Home Assistant's origin, and the add-on publishes no port for it.
# That makes the dashboard a file server, so the path resolution is worth
# pinning -- the gallery, config.json and the enrolment recordings all live
# within a couple of directories of what it is allowed to hand out.

def _dash(tmp_path):
    dash = pytest.importorskip(
        "voicebm_dashboard", reason="flask not installed"
    )
    dash.PENDING_RECORDINGS = str(tmp_path / "pending_active" / "recordings")
    dash.RECORDINGS_DIR = str(tmp_path / "recordings")
    for d in (dash.PENDING_RECORDINGS, dash.RECORDINGS_DIR):
        Path(d).mkdir(parents=True, exist_ok=True)
    return dash


def test_audio_path_resolves_the_published_url_shapes(tmp_path):
    dash = _dash(tmp_path)
    pending = Path(dash.PENDING_RECORDINGS) / "active_1.wav"
    pending.write_bytes(b"RIFF")
    room = Path(dash.RECORDINGS_DIR) / "living" / "living_1.wav"
    room.parent.mkdir(parents=True, exist_ok=True)
    room.write_bytes(b"RIFF")

    # The three shapes audio_server.py serves, as they appear in audio_url.
    assert dash._resolve_audio_path("pending/active_1.wav") == pending.resolve()
    assert dash._resolve_audio_path("living/living_1.wav") == room.resolve()
    assert dash._resolve_audio_path("recordings/living/living_1.wav") == room.resolve()


def test_audio_path_refuses_to_escape_or_serve_non_wav(tmp_path):
    dash = _dash(tmp_path)
    secret = tmp_path / "config.json"
    secret.write_text("{}")
    (Path(dash.RECORDINGS_DIR) / "notes.txt").write_text("hi")

    for bad in (
        "pending/../../config.json",
        "../config.json",
        "recordings/../../config.json",
        "notes.txt",              # exists, but is not a recording
        "pending/missing.wav",
        "",
        "pending",
    ):
        assert dash._resolve_audio_path(bad) is None, bad
