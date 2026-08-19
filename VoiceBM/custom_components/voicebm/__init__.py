"""VoiceBM — speaker identity for Home Assistant.

VoiceBM itself runs outside Home Assistant and publishes who is speaking over
MQTT. This integration turns that into something Home Assistant acts on: it
wraps a conversation agent and rewrites each turn's Context so the request runs
as the person who actually spoke it.

Deliberately thin. It performs no recognition of its own -- VoiceBM's Wyoming
proxy already identifies the speaker during speech-to-text, before the
transcript is handed to Home Assistant. Recognising again here would cost time
and could disagree with the answer VoiceBM already published.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

PLATFORMS: list[Platform] = [Platform.CONVERSATION]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up VoiceBM from a config entry."""
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload when options change, so a new mapping or threshold takes effect
    without restarting Home Assistant."""
    await hass.config_entries.async_reload(entry.entry_id)
