#!/usr/bin/env python3
"""
Tests for the Home Assistant integration's attribution logic.

Home Assistant is not installed here, so the entity class cannot be imported
directly. What matters is not the HA plumbing but the DECISION: given an
identity, does this turn get attributed to a user or not? That logic is
security-relevant -- attributing wrongly lets one household member act as
another by voice -- so it is reproduced here exactly and pinned.

The rule under test, from VoiceBMConversationEntity._resolve_speaker:

    attribute only when ALL of:
      * the session sensor exists and has a person_id
      * the identification is younger than max_age
      * confidence >= min_confidence
      * that person is explicitly mapped to a Home Assistant user

    otherwise: pass the turn through unattributed.
"""

import pytest


UNAVAILABLE = ("unknown", "unavailable", "")


def resolve_speaker(state, *, age, min_confidence, max_age, user_map):
    """Mirror of VoiceBMConversationEntity._resolve_speaker.

    Returns (ha_user_id, display_name, confidence); a None user_id means the
    turn is passed through without attribution.
    """
    if state is None or state.get("state") in UNAVAILABLE:
        return None, None, 0.0

    if age > max_age:
        return None, None, 0.0

    attrs = state.get("attributes", {})
    person_id = attrs.get("person_id")
    display_name = attrs.get("display_name")
    try:
        confidence = float(attrs.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0

    if not person_id:
        return None, None, confidence
    if confidence < min_confidence:
        return None, display_name, confidence

    user_id = (user_map or {}).get(person_id)
    if not user_id:
        return None, display_name, confidence

    return user_id, display_name, confidence


def _state(person="michael", name="Michael", confidence=0.95, st="Michael"):
    return {"state": st,
            "attributes": {"person_id": person,
                           "display_name": name,
                           "confidence": confidence}}


DEFAULTS = dict(age=1.0, min_confidence=0.80, max_age=15.0,
                user_map={"michael": "ha-uuid-michael"})


def test_confident_mapped_speaker_is_attributed():
    uid, name, conf = resolve_speaker(_state(), **DEFAULTS)
    assert uid == "ha-uuid-michael"
    assert name == "Michael" and conf == pytest.approx(0.95)


def test_low_confidence_is_not_attributed():
    """The security case: a shaky match must not hand over permissions."""
    uid, _, conf = resolve_speaker(_state(confidence=0.79), **DEFAULTS)
    assert uid is None
    assert conf == pytest.approx(0.79)


def test_unmapped_person_is_not_attributed():
    """Recognised by VoiceBM but not matched to an HA user. There is no user id
    to use, and inventing one would be worse than none."""
    opts = dict(DEFAULTS, user_map={})
    uid, name, _ = resolve_speaker(_state(), **opts)
    assert uid is None
    assert name == "Michael", "still reported, just not acted on"


def test_stale_identity_is_not_attributed():
    """Guards against attributing a request to whoever spoke last."""
    opts = dict(DEFAULTS, age=60.0)
    uid, _, _ = resolve_speaker(_state(), **opts)
    assert uid is None


def test_boundary_age_and_confidence_are_inclusive():
    assert resolve_speaker(_state(confidence=0.80),
                           **dict(DEFAULTS, age=15.0))[0] == "ha-uuid-michael"


def test_missing_or_unavailable_sensor():
    for st in (None, {"state": "unavailable"}, {"state": "unknown"}):
        assert resolve_speaker(st, **DEFAULTS)[0] is None


def test_unknown_speaker_is_not_attributed():
    """The virtual 'user' identity means 'nobody I recognise'."""
    opts = dict(DEFAULTS, user_map={"michael": "ha-uuid-michael"})
    uid, _, _ = resolve_speaker(_state(person=None, name=None), **opts)
    assert uid is None


def test_garbage_confidence_does_not_crash_or_pass():
    for bad in ("nonsense", None, {}):
        s = _state()
        s["attributes"]["confidence"] = bad
        uid, _, conf = resolve_speaker(s, **DEFAULTS)
        assert uid is None and conf == 0.0


def test_wrong_person_gets_their_own_user_not_someone_elses():
    """Two enrolled people must never collapse onto one user id."""
    user_map = {"michael": "uuid-m", "theresa": "uuid-t"}
    opts = dict(DEFAULTS, user_map=user_map)
    assert resolve_speaker(_state("michael", "Michael"), **opts)[0] == "uuid-m"
    assert resolve_speaker(_state("theresa", "Theresa"), **opts)[0] == "uuid-t"


def test_component_files_are_wellformed():
    """The integration must at least parse and declare itself correctly."""
    import ast
    import io
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "custom_components" / "voicebm"
    if not root.is_dir():
        pytest.skip("component not present")

    for name in ("__init__.py", "const.py", "conversation.py", "config_flow.py"):
        ast.parse(io.open(root / name, encoding="utf-8").read())

    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["domain"] == "voicebm"
    assert manifest["config_flow"] is True
    assert "conversation" in manifest["dependencies"]
    # No third-party requirements: identity arrives over MQTT, which Home
    # Assistant already speaks.
    assert manifest["requirements"] == []

# ── source-level invariants ─────────────────────────────────────────────────
# Home Assistant is not installed, so these two cannot be exercised through the
# real classes. Both are silent-failure bugs that were shipped once, so they are
# pinned against the source rather than left to a code review to catch again.

def _component_source(name):
    import io
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "custom_components" / "voicebm"
    if not root.is_dir():
        pytest.skip("component not present")
    return io.open(root / name, encoding="utf-8").read()


def test_freshness_is_measured_from_last_updated():
    """last_changed freezes when the same person speaks twice in a row.

    The sensor's state string is the display name, so a second utterance from
    the same speaker changes only the attributes. Measuring age from
    last_changed made attribution stop after max_age of one person talking.
    """
    src = _component_source("conversation.py")
    assert "state.last_updated" in src
    assert "state.last_changed" not in src


def test_person_ids_come_from_unique_id_not_entity_id():
    """The blocklist switch's entity_id is built from the DISPLAY name.

    person_id "michael" with display name "Michael Arthur" gives
    switch.michael_arthur_blocklist, so keying the user map on the entity_id
    produced ids VoiceBM never reports and attribution silently never fired.
    The unique_id is "{person_id}_blocklist" verbatim.
    """
    src = _component_source("config_flow.py")
    assert "entity_registry" in src
    assert "entry.unique_id" in src
    assert "async_all(\"switch\")" not in src


def test_options_flow_preserves_unseen_mappings():
    """MQTT discovery can be empty right after a restart. Rebuilding the map
    from only the people visible then wiped every existing mapping."""
    src = _component_source("config_flow.py")
    assert "mapping = dict(current_map)" in src
