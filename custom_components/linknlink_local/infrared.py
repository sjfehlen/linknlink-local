"""Infrared platform: an emitter for HA's infrared platform (HAIR etc.) and a
windowed receiver that HAIR drives as a capture device."""

from __future__ import annotations

from typing import Any, override

from homeassistant.components.infrared import (
    InfraredCommand,
    InfraredEmitterEntity,
    InfraredReceivedSignal,
    InfraredReceiverEntity,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import LinknLinkConfigEntry, RuntimeData
from .const import DOMAIN
from .entity import device_info
from .protocol import LinknLinkError, code_to_timings, timings_to_code

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LinknLinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    data = entry.runtime_data
    async_add_entities([ERemoteEmitter(data), ERemoteReceiver(data)])


class _Base:
    _attr_has_entity_name = True

    def __init__(self, data: RuntimeData, suffix: str) -> None:
        info = data.client.info
        self._data = data
        self._attr_unique_id = f"{format_mac(info.mac)}-{suffix}"
        self._attr_device_info = device_info(info)

    @property
    def available(self) -> bool:
        return self._data.available

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._data.async_add_listener(self.async_write_ha_state))


class ERemoteEmitter(_Base, InfraredEmitterEntity):
    """Sends raw IR timings through the eRemote."""

    _attr_translation_key = "ir_emitter"

    def __init__(self, data: RuntimeData) -> None:
        super().__init__(data, "emitter")

    @override
    async def async_send_command(self, command: InfraredCommand) -> None:
        code = timings_to_code(command.get_raw_timings())
        try:
            await self._data.client.async_send_code(code)
        except LinknLinkError as err:
            raise HomeAssistantError(f"Failed to send IR command: {err}") from err


class ERemoteReceiver(_Base, InfraredReceiverEntity):
    """Reports codes captured during a capture window (HAIR capture device)."""

    _attr_translation_key = "ir_receiver"

    def __init__(self, data: RuntimeData) -> None:
        super().__init__(data, "receiver")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        capture = self._data.capture
        self.async_on_remove(capture.async_add_state_listener(self.async_write_ha_state))
        self.async_on_remove(capture.async_add_code_listener(self._on_code))

    @callback
    def _on_code(self, code: bytes) -> None:
        try:
            timings = code_to_timings(code)
        except ValueError:
            return
        self._handle_received_signal(InfraredReceivedSignal(timings=timings))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        capture = self._data.capture
        ends = capture.window_ends_at
        return {
            "capturing": capture.capturing,
            "capture_switch": self._capture_switch_entity_id(),
            "window_ends_at": ends.isoformat(timespec="milliseconds") if ends else None,
            "capture_mode": "multiple",
        }

    def _capture_switch_entity_id(self) -> str | None:
        if self.hass is None or self._attr_unique_id is None:
            return None
        mac = self._attr_unique_id.rsplit("-", 1)[0]
        return er.async_get(self.hass).async_get_entity_id(
            "switch", DOMAIN, f"{mac}-ir_capture"
        )
