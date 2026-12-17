"""Claude Voice: Claude Code, running in the Claude Voice add-on, as an Assist conversation agent."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import ClaudeVoiceClient
from .const import CONF_API_KEY

PLATFORMS = [Platform.CONVERSATION]

type ClaudeVoiceConfigEntry = ConfigEntry[ClaudeVoiceClient]


async def async_setup_entry(hass: HomeAssistant, entry: ClaudeVoiceConfigEntry) -> bool:
    """Set up Claude Voice from a config entry."""
    entry.runtime_data = ClaudeVoiceClient(
        async_get_clientsession(hass), entry.data[CONF_HOST], entry.data[CONF_PORT], entry.data[CONF_API_KEY]
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ClaudeVoiceConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
