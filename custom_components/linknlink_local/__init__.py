"""LinknLink Local: control a LinknLink eRemote over the LAN, no cloud or MQTT."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady

from .protocol import AuthenticationError, ERemoteClient, LinknLinkError

PLATFORMS = [Platform.REMOTE]

type LinknLinkConfigEntry = ConfigEntry[ERemoteClient]


async def async_setup_entry(hass: HomeAssistant, entry: LinknLinkConfigEntry) -> bool:
    client = ERemoteClient(entry.data[CONF_HOST])
    try:
        await client.async_auth()
    except AuthenticationError as err:
        raise ConfigEntryError(
            "The eRemote is locked; turn Lock off in the LinknLink app"
        ) from err
    except LinknLinkError as err:
        raise ConfigEntryNotReady(f"Cannot reach eRemote: {err}") from err

    entry.runtime_data = client
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LinknLinkConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
