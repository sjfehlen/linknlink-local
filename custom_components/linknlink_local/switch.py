"""IR capture switch: on opens a capture window, off closes it (HAIR contract)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import LinknLinkConfigEntry, RuntimeData
from .entity import device_info

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LinknLinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([CaptureSwitch(entry.runtime_data)])


class CaptureSwitch(SwitchEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "ir_capture"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False

    def __init__(self, data: RuntimeData) -> None:
        info = data.client.info
        self._data = data
        self._capture = data.capture
        self._attr_unique_id = f"{format_mac(info.mac)}-ir_capture"
        self._attr_device_info = device_info(info)

    @property
    def available(self) -> bool:
        return self._data.available

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._data.async_add_listener(self.async_write_ha_state))
        self.async_on_remove(
            self._capture.async_add_state_listener(self.async_write_ha_state)
        )

    @property
    def is_on(self) -> bool:
        return self._capture.capturing

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._capture.async_open()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._capture.async_close()
