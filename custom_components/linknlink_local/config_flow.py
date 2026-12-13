"""Config flow for LinknLink Local."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST
from homeassistant.helpers.device_registry import format_mac

from .const import DOMAIN
from .protocol import (
    AuthenticationError,
    DeviceInfo,
    ERemoteClient,
    LinknLinkError,
    async_hello,
)

_LOGGER = logging.getLogger(__name__)

SCHEMA = vol.Schema({vol.Required(CONF_HOST): str})


class LinknLinkConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def _async_probe(self, host: str) -> tuple[DeviceInfo | None, str | None]:
        """Return (info, error_key). info is set when the device answered hello."""
        try:
            info = await async_hello(host, timeout=5)
        except LinknLinkError:
            return None, "cannot_connect"
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Unexpected error contacting %s", host)
            return None, "unknown"
        if not info.supported:
            return info, None
        try:
            await ERemoteClient(host, timeout=5).async_auth()
        except AuthenticationError:
            return info, "device_locked"
        except LinknLinkError:
            return info, "cannot_connect"
        return info, None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            info, error = await self._async_probe(host)
            if info is not None:
                if not info.supported:
                    return self.async_abort(reason="not_supported")
                await self.async_set_unique_id(format_mac(info.mac))
                self._abort_if_unique_id_configured(updates={CONF_HOST: host})
            if error:
                errors["base"] = error
            else:
                return self.async_create_entry(
                    title=info.name or info.model, data={CONF_HOST: host}
                )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            info, error = await self._async_probe(host)
            if info is not None:
                await self.async_set_unique_id(format_mac(info.mac))
                self._abort_if_unique_id_mismatch(reason="wrong_device")
            if error:
                errors["base"] = error
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_HOST: host}
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                SCHEMA, user_input or entry.data
            ),
            errors=errors,
        )
