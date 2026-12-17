"""Config flow for Claude Voice: set up from the add-on's discovery, no typing needed."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from .api import ClaudeVoiceClient, ClaudeVoiceError
from .const import CONF_API_KEY, DOMAIN


class ClaudeVoiceConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the add-on's discovery."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._config: dict[str, Any] = {}

    async def async_step_hassio(self, discovery_info: HassioServiceInfo) -> ConfigFlowResult:
        """The add-on announced itself; a changed key or port updates the existing entry."""
        self._config = {
            CONF_HOST: discovery_info.config[CONF_HOST],
            CONF_PORT: discovery_info.config[CONF_PORT],
            CONF_API_KEY: discovery_info.config[CONF_API_KEY],
        }
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured(updates=self._config)
        return await self.async_step_hassio_confirm()

    async def async_step_hassio_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Confirm, after checking that the add-on answers."""
        errors: dict[str, str] = {}
        if user_input is not None:
            client = ClaudeVoiceClient(async_get_clientsession(self.hass), **self._config)
            try:
                await client.health()
            except ClaudeVoiceError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(title="Claude Voice", data=self._config)
        return self.async_show_form(step_id="hassio_confirm", errors=errors)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manual setup is not possible: the key comes from the add-on."""
        return self.async_abort(reason="start_addon")
