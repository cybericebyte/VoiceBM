"""Conversation entity that attributes a turn to the person who spoke it.

This wraps an existing conversation agent. On every turn it asks VoiceBM who
was speaking and, when the answer is confident and recent enough, rewrites the
turn's Context so Home Assistant treats it as coming from that HA user.

WHY BOTHER, GIVEN THE MQTT SENSORS ALREADY EXIST
------------------------------------------------
A sensor tells you who spoke. A populated Context makes Home Assistant BELIEVE
it, which is a different and much more useful thing:

  * {{ user_name }} resolves in templates and LLM prompts
  * per-user permission policies apply
  * the logbook attributes the action to a person rather than to "Assist"
  * LLM agents receive the user natively instead of via a prompt hack

The alternative -- telling the LLM the name in its system prompt -- only ever
informs the model. It cannot make Home Assistant itself enforce anything.

SECURITY
--------
Setting user_id means the request runs with that user's permissions. A wrong
identification is therefore not a cosmetic error; it is one household member
able to act as another by voice. Hence a confidence floor well above the
matching threshold, a freshness window, and an explicit person->user mapping
with no fallback: an unmapped or unconvincing speaker is passed through
unattributed rather than guessed at.
"""

from __future__ import annotations

import dataclasses
import logging

from homeassistant.components import conversation
from homeassistant.components.conversation import (
    AbstractConversationAgent,
    ConversationEntity,
    ConversationInput,
    ConversationResult,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.intent import IntentResponse, IntentResponseErrorCode
from homeassistant.util import dt as dt_util

from .const import (
    ATTR_CONFIDENCE,
    ATTR_DISPLAY_NAME,
    ATTR_PERSON_ID,
    CONF_CONVERSATION_ENTITY,
    CONF_INJECT_PROMPT,
    CONF_MAX_AGE,
    CONF_MIN_CONFIDENCE,
    CONF_SESSION_ENTITY,
    CONF_USER_MAP,
    DEFAULT_INJECT_PROMPT,
    DEFAULT_MAX_AGE,
    DEFAULT_MIN_CONFIDENCE,
    DEFAULT_SESSION_ENTITY,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the VoiceBM conversation wrapper."""
    async_add_entities([VoiceBMConversationEntity(hass, entry)])


class VoiceBMConversationEntity(ConversationEntity, AbstractConversationAgent):
    """Attributes each turn to the identified speaker, then delegates."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_conversation"
        self._attr_name = "VoiceBM"

    # ── options ─────────────────────────────────────────────────────────────
    # Read through to options-then-data on every access so the reconfigure flow
    # takes effect without a restart.

    def _opt(self, key, default):
        return self._entry.options.get(key, self._entry.data.get(key, default))

    @property
    def _wrapped_entity_id(self) -> str:
        return self._entry.data[CONF_CONVERSATION_ENTITY]

    @property
    def supported_languages(self) -> list[str] | str:
        # MATCH_ALL rather than the wrapped agent's own list. This property is
        # read during Home Assistant startup, when the wrapped agent may not
        # exist yet -- and an empty list there makes the pipeline reject the
        # request as an unsupported language, which looks like a broken
        # integration rather than a not-ready one. Delegating the language
        # decision to the wrapped agent (which fails the turn with its own,
        # accurate error) is the better failure mode.
        agent = conversation.async_get_agent(self.hass, self._wrapped_entity_id)
        if agent is None:
            return MATCH_ALL
        return agent.supported_languages

    # ── identity ────────────────────────────────────────────────────────────

    @callback
    def _resolve_speaker(self) -> tuple[str | None, str | None, float]:
        """(ha_user_id, display_name, confidence) for the current speaker.

        Returns (None, ...) whenever the turn must not be attributed: no
        identity, stale identity, low confidence, or a person with no mapping
        to a Home Assistant user.
        """
        entity_id = self._opt(CONF_SESSION_ENTITY, DEFAULT_SESSION_ENTITY)
        state = self.hass.states.get(entity_id)
        if state is None or state.state in ("unknown", "unavailable", ""):
            return None, None, 0.0

        # Age is measured from Home Assistant's own state machine rather than
        # the timestamp inside the payload: that one comes from VoiceBM's clock,
        # and a few seconds of drift between two machines would either expire
        # good identities or accept stale ones.
        #
        # last_updated, NOT last_changed. The sensor's state string is the
        # display name, so two utterances in a row from the same person leave
        # it unchanged and last_changed frozen at the first one -- attribution
        # would silently stop mid-conversation. The attributes (ts_iso,
        # confidence) do change every utterance, which moves last_updated.
        age = (dt_util.utcnow() - state.last_updated).total_seconds()
        max_age = float(self._opt(CONF_MAX_AGE, DEFAULT_MAX_AGE))
        if age > max_age:
            _LOGGER.debug("VoiceBM identity is %.1fs old (max %.1fs) — ignoring",
                          age, max_age)
            return None, None, 0.0

        person_id = state.attributes.get(ATTR_PERSON_ID)
        display_name = state.attributes.get(ATTR_DISPLAY_NAME)
        try:
            confidence = float(state.attributes.get(ATTR_CONFIDENCE, 0.0))
        except (TypeError, ValueError):
            confidence = 0.0

        if not person_id:
            # VoiceBM publishes this sensor for EVERY utterance, including ones
            # it could not identify (person_id null). That is what makes the
            # freshness window mean "nobody was recognised on this turn" rather
            # than "nobody has spoken lately" -- without it, an unidentified
            # guest speaking seconds after a household member would inherit
            # that member's identity and permissions.
            _LOGGER.debug("VoiceBM did not identify this speaker — "
                          "passing the turn through unattributed")
            return None, None, confidence

        min_conf = float(self._opt(CONF_MIN_CONFIDENCE, DEFAULT_MIN_CONFIDENCE))
        if confidence < min_conf:
            _LOGGER.debug("VoiceBM identified %s at %.3f, below %.3f — "
                          "not attributing", person_id, confidence, min_conf)
            return None, display_name, confidence

        user_map = self._opt(CONF_USER_MAP, {}) or {}
        user_id = user_map.get(person_id)
        if not user_id:
            # Known to VoiceBM, not mapped to a Home Assistant user. Passing the
            # turn through unattributed is the only safe option -- there is no
            # user id to use and inventing one would be worse than none.
            _LOGGER.debug("VoiceBM identified %s but no Home Assistant user is "
                          "mapped — passing through unattributed", person_id)
            return None, display_name, confidence

        return user_id, display_name, confidence

    # ── the turn ────────────────────────────────────────────────────────────

    async def async_process(self, user_input: ConversationInput) -> ConversationResult:
        agent = conversation.async_get_agent(self.hass, self._wrapped_entity_id)
        if agent is None:
            response = IntentResponse(language=user_input.language)
            response.async_set_error(
                IntentResponseErrorCode.FAILED_TO_HANDLE,
                f"Conversation agent {self._wrapped_entity_id} is not available",
            )
            return ConversationResult(response=response, conversation_id=None)

        user_id, display_name, confidence = self._resolve_speaker()

        if user_id:
            changes: dict = {
                "context": Context(
                    user_id=user_id,
                    parent_id=user_input.context.parent_id,
                    id=user_input.context.id,
                )
            }

            if self._opt(CONF_INJECT_PROMPT, DEFAULT_INJECT_PROMPT) and display_name:
                note = f"You are speaking with {display_name}."
                existing = getattr(user_input, "extra_system_prompt", None)
                # Append rather than replace: the pipeline may already be
                # carrying a prompt fragment, and clobbering it would silently
                # drop whatever set it.
                changes["extra_system_prompt"] = (
                    f"{existing}\n{note}" if existing else note
                )

            # dataclasses.replace rather than rebuilding ConversationInput field
            # by field. Home Assistant adds fields to it between releases
            # (satellite_id was one), and an explicit constructor call silently
            # drops any field it does not know about.
            try:
                user_input = dataclasses.replace(user_input, **changes)
            except TypeError:
                # Not a dataclass, or a field this HA version lacks. Attribution
                # is an enhancement; never fail the turn over it.
                _LOGGER.warning("Could not attribute this turn to %s — "
                                "passing it through unchanged", display_name)
            else:
                _LOGGER.info("Attributed turn to %s (person=%s, confidence=%.3f)",
                             display_name, user_id, confidence)

        return await agent.async_process(user_input)
