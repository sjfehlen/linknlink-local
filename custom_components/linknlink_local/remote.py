"""Remote entity: learn and send IR codes through a LinknLink eRemote."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
import logging
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.components.remote import (
    ATTR_COMMAND_TYPE,
    ATTR_DELAY_SECS,
    ATTR_DEVICE,
    ATTR_NUM_REPEATS,
    RemoteEntity,
    RemoteEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.storage import Store

from . import LinknLinkConfigEntry, RuntimeData
from .const import DEFAULT_DELAY_SECS, DOMAIN, LEARN_TIMEOUT
from .entity import device_info
from .protocol import LearnTimeout, LinknLinkError, decode_code, encode_code

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1
CODE_STORAGE_VERSION = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LinknLinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    data = entry.runtime_data
    info = data.client.info
    store = Store[dict[str, dict[str, str]]](
        hass, CODE_STORAGE_VERSION, f"{DOMAIN}_codes_{format_mac(info.mac).replace(':', '')}"
    )
    codes = await store.async_load() or {}
    async_add_entities([ERemoteEntity(data, store, codes)])


class ERemoteEntity(RemoteEntity):
    """IR remote backed by a LinknLink eRemote."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = (
        RemoteEntityFeature.LEARN_COMMAND | RemoteEntityFeature.DELETE_COMMAND
    )

    def __init__(
        self,
        data: RuntimeData,
        store: Store[dict[str, dict[str, str]]],
        codes: dict[str, dict[str, str]],
    ) -> None:
        info = data.client.info
        self._data = data
        self._client = data.client
        self._store = store
        self._codes = codes
        self._attr_is_on = True
        self._attr_unique_id = format_mac(info.mac)
        self._attr_device_info = device_info(info)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"learned_commands": {d: sorted(c) for d, c in self._codes.items()}}

    _attr_should_poll = False

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._data.async_add_listener(self.async_write_ha_state))

    @property
    def available(self) -> bool:
        return self._data.available

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._attr_is_on = False
        self.async_write_ha_state()

    # --- sending -----------------------------------------------------------

    def _resolve(self, command: str, device: str | None) -> bytes:
        if command.startswith("b64:"):
            return decode_code(command)
        if not device:
            raise ServiceValidationError(
                f"'{command}' is not a b64: code, so a device must be given"
            )
        try:
            return decode_code(self._codes[device][command])
        except KeyError as err:
            raise ServiceValidationError(
                f"No learned command '{command}' for device '{device}'"
            ) from err

    async def async_send_command(self, command: Iterable[str], **kwargs: Any) -> None:
        if not self._attr_is_on:
            _LOGGER.debug("Remote is off; ignoring send_command")
            return
        device = kwargs.get(ATTR_DEVICE)
        repeats = kwargs.get(ATTR_NUM_REPEATS, 1)
        delay = kwargs.get(ATTR_DELAY_SECS, DEFAULT_DELAY_SECS)
        codes = [self._resolve(c, device) for c in command]  # validate all first
        first = True
        for _ in range(repeats):
            for code in codes:
                if not first:
                    await asyncio.sleep(delay)
                first = False
                try:
                    await self._client.async_send_code(code)
                except LinknLinkError as err:
                    raise HomeAssistantError(f"Failed to send IR code: {err}") from err

    # --- learning ----------------------------------------------------------

    async def async_learn_command(self, **kwargs: Any) -> None:
        device = kwargs.get(ATTR_DEVICE)
        commands = kwargs.get("command") or []
        if not device:
            raise ServiceValidationError("A device name is required to learn commands")
        if kwargs.get(ATTR_COMMAND_TYPE, "ir") != "ir":
            raise ServiceValidationError("The eRemote only supports IR learning")

        if self._data.capture.capturing:
            raise HomeAssistantError("An IR capture window is open; close it first")
        async with self._data.capture.learn_lock:
            await self._learn(device, commands)

    async def _learn(self, device: str, commands: list[str]) -> None:
        notif_id = f"{DOMAIN}_learn_{self._attr_unique_id}"
        for command in commands:
            persistent_notification.async_create(
                self.hass,
                f"Point the remote at the eRemote and press the **{command}** "
                f"button for '{device}'. You have {LEARN_TIMEOUT} seconds.",
                title="Learning IR command",
                notification_id=notif_id,
            )
            try:
                code = await self._client.async_learn(timeout=LEARN_TIMEOUT)
            except LearnTimeout as err:
                raise HomeAssistantError(
                    f"No IR signal received for '{command}' within {LEARN_TIMEOUT}s"
                ) from err
            except LinknLinkError as err:
                raise HomeAssistantError(f"Learning failed: {err}") from err
            finally:
                persistent_notification.async_dismiss(self.hass, notif_id)

            self._codes.setdefault(device, {})[command] = encode_code(code)
            await self._store.async_save(self._codes)
            _LOGGER.info("Learned '%s' for '%s' (%d bytes)", command, device, len(code))
        self.async_write_ha_state()

    async def async_delete_command(self, **kwargs: Any) -> None:
        device = kwargs.get(ATTR_DEVICE)
        commands = kwargs.get("command") or []
        if not device or device not in self._codes:
            raise ServiceValidationError(f"No learned commands for device '{device}'")
        missing = [c for c in commands if c not in self._codes[device]]
        for c in commands:
            self._codes[device].pop(c, None)
        if not self._codes[device]:
            del self._codes[device]
        await self._store.async_save(self._codes)
        self.async_write_ha_state()
        if missing:
            raise ServiceValidationError(
                f"Not found for '{device}': {', '.join(missing)}"
            )
