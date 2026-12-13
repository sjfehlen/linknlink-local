"""Capture windows: drive the eRemote's learn mode as a HAIR 'capture device'.

The eRemote can't stream received IR. It can only learn one code at a time
after being told to. A capture window repeatedly arms learn mode and hands each
captured code to subscribers (the infrared receiver entity), until the window
ends or is closed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
import logging

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .protocol import ERemoteClient, LearnTimeout, LinknLinkError

_LOGGER = logging.getLogger(__name__)

DEFAULT_WINDOW = 30.0


class CaptureController:
    """Owns the device's learn mode. Only one learn/capture at a time."""

    def __init__(
        self, hass: HomeAssistant, client: ERemoteClient, window: float = DEFAULT_WINDOW
    ) -> None:
        self.hass = hass
        self.client = client
        self.window = window
        self.learn_lock = asyncio.Lock()  # shared with remote.learn_command
        self.window_ends_at: datetime | None = None
        self._task: asyncio.Task | None = None
        self._state_listeners: set[Callable[[], None]] = set()
        self._code_listeners: set[Callable[[bytes], None]] = set()

    @property
    def capturing(self) -> bool:
        return self._task is not None and not self._task.done()

    @callback
    def async_add_state_listener(self, cb: Callable[[], None]) -> CALLBACK_TYPE:
        self._state_listeners.add(cb)
        return lambda: self._state_listeners.discard(cb)

    @callback
    def async_add_code_listener(self, cb: Callable[[bytes], None]) -> CALLBACK_TYPE:
        self._code_listeners.add(cb)
        return lambda: self._code_listeners.discard(cb)

    @callback
    def async_refresh(self) -> None:
        self._notify_state()

    @callback
    def _notify_state(self) -> None:
        for cb in tuple(self._state_listeners):
            cb()

    async def async_open(self) -> None:
        """Open a capture window (no-op if one is already open)."""
        if self.capturing:
            return
        if self.learn_lock.locked():
            from homeassistant.exceptions import HomeAssistantError

            raise HomeAssistantError("The eRemote is busy learning a command")
        self.window_ends_at = dt_util.utcnow() + timedelta(seconds=self.window)
        self._task = self.hass.async_create_background_task(
            self._run(), "linknlink_local capture window"
        )
        self._notify_state()

    async def async_close(self) -> None:
        task = self._task
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def _run(self) -> None:
        try:
            async with self.learn_lock:
                while (left := self._seconds_left()) > 0.5:
                    try:
                        code = await self.client.async_learn(timeout=left)
                    except LearnTimeout:
                        break
                    except LinknLinkError as err:
                        _LOGGER.warning("Capture window aborted: %s", err)
                        break
                    _LOGGER.debug("Captured %d byte IR code", len(code))
                    for cb in tuple(self._code_listeners):
                        try:
                            cb(code)
                        except Exception:  # noqa: BLE001
                            _LOGGER.exception("Error in capture listener")
        finally:
            self.window_ends_at = None
            self._task = None
            self._notify_state()

    def _seconds_left(self) -> float:
        if self.window_ends_at is None:
            return 0.0
        return (self.window_ends_at - dt_util.utcnow()).total_seconds()
