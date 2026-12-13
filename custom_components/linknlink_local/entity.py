"""Shared entity helpers."""

from __future__ import annotations

from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceInfo,
    format_mac,
)

from .const import DOMAIN, MANUFACTURER
from .protocol import DeviceInfo as ERemoteInfo


def device_info(info: ERemoteInfo) -> DeviceInfo:
    mac = format_mac(info.mac)
    return DeviceInfo(
        identifiers={(DOMAIN, mac)},
        connections={(CONNECTION_NETWORK_MAC, mac)},
        manufacturer=MANUFACTURER,
        model=info.model,
        name=info.name or info.model,
    )
