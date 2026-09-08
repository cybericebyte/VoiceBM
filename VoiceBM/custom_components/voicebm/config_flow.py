"""Config flow for VoiceBM.

Two steps, because the second one cannot be guessed:

  1. which conversation agent to wrap, and how confident VoiceBM must be
  2. which Home Assistant user each enrolled person actually IS

Step 2 is the whole point. VoiceBM knows "michael"; Home Assistant knows a user
with a UUID. Only a human can say those are the same person, and getting it
wrong grants one household member another's permissions by voice. So the
mapping is explicit, and anyone left unmapped is simply never attributed.

The list of enrolled people is read from the VoiceBM MQTT sensors already in
Home Assistant, so there is nothing to type by hand.
"""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er, selector

from .const import (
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
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


async def _enrolled_people(hass) -> list[str]:
    """person_ids VoiceBM currently knows about.

    Derived from the per-person blocklist switches VoiceBM publishes via MQTT
    discovery -- one exists for every enrolled person, so the list stays in step
    with enrollment without this integration talking to VoiceBM directly.

    Read from the registry's unique_id, which VoiceBM sets to
    "{person_id}_blocklist" verbatim, and NOT from the entity_id: Home
    Assistant builds that from the device name (the display name) plus the
    entity name, so person_id "michael" with display name "Michael Arthur"
    becomes switch.michael_arthur_blocklist. Keying the map on that would give
    an id VoiceBM never reports, and attribution would silently never fire
    while the setup looked complete.
    """
    people: set[str] = set()
    registry = er.async_get(hass)
    for entry in registry.entities.values():
        if entry.domain != "switch" or entry.platform != "mqtt":
            continue
        uid = entry.unique_id or ""
        if uid.endswith("_blocklist"):
            people.add(uid[: -len("_blocklist")])

    # Fall back to whoever is currently in the session sensor, so a fresh
    # install with one person still has something to map.
    session = hass.states.get(DEFAULT_SESSION_ENTITY)
    if session and (pid := session.attributes.get("person_id")):
        people.add(pid)

    people.discard("user")  # the virtual unknown-speaker identity
    return sorted(people)


def _user_selector(hass, optional: bool = True):
    """A picker over real Home Assistant users."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=[
                selector.SelectOptionDict(value=user.id, label=user.name or user.id)
                for user in hass.data["voicebm_users"]
            ],
            mode=selector.SelectSelectorMode.DROPDOWN,
            custom_value=False,
        )
    )


class VoiceBMConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up the VoiceBM conversation wrapper."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the agent to wrap and the confidence bar."""
        # One entry per install: the wrapper is configured by which agent it
        # wraps, and a second entry would add a second conversation entity
        # fighting over the same session sensor.
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()

        if user_input is not None:
            self._data.update(user_input)
            return await self.async_step_users()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CONVERSATION_ENTITY): selector.EntitySelector(
                        selector.EntitySelectorConfig(domain="conversation")
                    ),
                    vol.Optional(
                        CONF_SESSION_ENTITY, default=DEFAULT_SESSION_ENTITY
                    ): selector.EntitySelector(
                        selector.EntitySelectorConfig(domain="sensor")
                    ),
                    vol.Optional(
                        CONF_MIN_CONFIDENCE, default=DEFAULT_MIN_CONFIDENCE
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0.0, max=1.0, step=0.01,
                            mode=selector.NumberSelectorMode.SLIDER,
                        )
                    ),
                    vol.Optional(
                        CONF_MAX_AGE, default=DEFAULT_MAX_AGE
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=1, max=120, step=1,
                            unit_of_measurement="s",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Optional(
                        CONF_INJECT_PROMPT, default=DEFAULT_INJECT_PROMPT
                    ): selector.BooleanSelector(),
                }
            ),
        )

    async def async_step_users(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Map each enrolled person to a Home Assistant user."""
        users = [
            u for u in await self.hass.auth.async_get_users()
            if not u.system_generated and u.is_active
        ]
        self.hass.data["voicebm_users"] = users

        people = await _enrolled_people(self.hass)

        if user_input is not None:
            # Drop blanks: an unmapped person must have NO entry, so the
            # conversation entity passes them through rather than attributing.
            self._data[CONF_USER_MAP] = {
                person: uid for person, uid in user_input.items() if uid
            }
            return self.async_create_entry(title="VoiceBM", data=self._data)

        if not people:
            # Nothing enrolled yet. Let setup finish; the mapping can be filled
            # in from the options flow once people exist.
            self._data[CONF_USER_MAP] = {}
            return self.async_create_entry(title="VoiceBM", data=self._data)

        return self.async_show_form(
            step_id="users",
            data_schema=vol.Schema(
                {
                    vol.Optional(person): _user_selector(self.hass)
                    for person in people
                }
            ),
            description_placeholders={"people": ", ".join(people)},
        )

    @staticmethod
    @callback
    def async_get_options_flow(entry: ConfigEntry) -> OptionsFlow:
        return VoiceBMOptionsFlow()


class VoiceBMOptionsFlow(OptionsFlow):
    """Adjust thresholds and re-map people as enrollment changes."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self.config_entry
        users = [
            u for u in await self.hass.auth.async_get_users()
            if not u.system_generated and u.is_active
        ]
        self.hass.data["voicebm_users"] = users

        people = await _enrolled_people(self.hass)
        current_map = entry.options.get(
            CONF_USER_MAP, entry.data.get(CONF_USER_MAP, {})
        )

        if user_input is not None:
            # Start from what is already stored, so people this flow could not
            # SEE are not silently unmapped. `people` comes from MQTT discovery;
            # right after a restart, or during a broker hiccup, it can be empty
            # -- and rebuilding the map from it alone would wipe every mapping
            # the moment somebody opened options and pressed Submit.
            mapping = dict(current_map)
            for p in people:
                chosen = user_input.pop(p, None)
                if chosen:
                    mapping[p] = chosen
                else:
                    # Present in the form and deliberately left blank: that is
                    # an explicit "do not attribute this person" and must clear
                    # any existing entry.
                    mapping.pop(p, None)
            return self.async_create_entry(
                data={**user_input, CONF_USER_MAP: mapping}
            )

        def _cur(key, default):
            return entry.options.get(key, entry.data.get(key, default))

        schema: dict = {
            vol.Optional(
                CONF_MIN_CONFIDENCE,
                default=_cur(CONF_MIN_CONFIDENCE, DEFAULT_MIN_CONFIDENCE),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0.0, max=1.0, step=0.01,
                    mode=selector.NumberSelectorMode.SLIDER,
                )
            ),
            vol.Optional(
                CONF_MAX_AGE, default=_cur(CONF_MAX_AGE, DEFAULT_MAX_AGE)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1, max=120, step=1, unit_of_measurement="s",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_INJECT_PROMPT,
                default=_cur(CONF_INJECT_PROMPT, DEFAULT_INJECT_PROMPT),
            ): selector.BooleanSelector(),
        }

        for person in people:
            key = (
                vol.Optional(person, default=current_map[person])
                if person in current_map
                else vol.Optional(person)
            )
            schema[key] = _user_selector(self.hass)

        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema))
