"""LinknLink Local: control a LinknLink eRemote over the LAN, no cloud or MQTT."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers.event import async_track_time_interval

from .capture import CaptureController
from .protocol import AuthenticationError, ERemoteClient, LinknLinkError, async_hello

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.INFRARED, Platform.REMOTE, Platform.SWITCH]
HEARTBEAT = timedelta(seconds=60)


@dataclass
class RuntimeData:
    client: ERemoteClient
    capture: CaptureController
    available: bool = True
    _listeners: set = field(default_factory=set)

    @callback
    def async_add_listener(self, cb) -> callable:
        self._listeners.add(cb)
        return lambda: self._listeners.discard(cb)

    @callback
    def set_available(self, available: bool) -> None:
        if available != self.available:
            self.available = available
            for cb in tuple(self._listeners):
                cb()


type LinknLinkConfigEntry = ConfigEntry[RuntimeData]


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

    data = RuntimeData(client=client, capture=CaptureController(hass, client))
    entry.runtime_data = data

    async def _heartbeat(_now=None) -> None:
        try:
            await async_hello(client.host, client.port, timeout=5)
        except LinknLinkError:
            if data.available:
                _LOGGER.warning("eRemote at %s is not responding", client.host)
            data.set_available(False)
        else:
            data.set_available(True)

    entry.async_on_unload(async_track_time_interval(hass, _heartbeat, HEARTBEAT))
    entry.async_on_unload(data.capture.async_close)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # The receiver names the capture switch in its attributes; the switch only
    # exists once every platform is set up, so refresh states now.
    data.capture.async_refresh()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LinknLinkConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
