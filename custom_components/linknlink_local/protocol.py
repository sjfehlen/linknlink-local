"""Async client for the LinknLink eRemote local protocol.

The eRemote speaks a Broadlink-derived protocol over UDP port 80: a plain
"hello" for discovery, then AES-128-CBC encrypted packets after an auth
handshake. Protocol details come from the MIT-licensed python-linknlink /
python-broadlink libraries; this is an independent asyncio implementation
with no dependency on them.

This module must not import Home Assistant so it can be tested standalone.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import random
import socket
import struct
import time
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

DEFAULT_PORT = 80
DEFAULT_TIMEOUT = 10.0
DEFAULT_RETRY_INTERVAL = 1.0

_INIT_KEY = bytes.fromhex("097628343fe99e23765c1513accf8b02")
_IV = bytes.fromhex("562e17996d093d28ddb3ba695a2e6f58")
_MAGIC = bytes.fromhex("5aa5aa555aa5aa55")

_PTYPE_AUTH = 0x65
_PTYPE_COMMAND = 0x6A

_CMD_SEND = 0x2
_CMD_LEARN = 0x3
_CMD_CHECK = 0x4

# Broadlink-format code markers: 0x26 = IR, 0xB2 = RF 433 MHz, 0xD7 = RF 315 MHz.
_CODE_MARKERS = (0x26, 0xB2, 0xD7)

MODELS = {
    0xAC99: "eRemote",
    0xAC90: "eRemote HA",
}


# --- errors ----------------------------------------------------------------


class LinknLinkError(Exception):
    """Base error."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code


class AuthenticationError(LinknLinkError):
    """Device refused auth. Usually means Lock is on in the LinknLink app."""


class AuthorizationError(LinknLinkError):
    """Session key expired or rejected; re-auth needed."""


class NotReadyError(LinknLinkError):
    """Nothing captured yet (device returns -5 or -10 while learning)."""


class NetworkTimeoutError(LinknLinkError):
    """No response from the device."""


class LearnTimeout(Exception):
    """No IR code was captured before the learning window closed."""


_ERRORS = {
    -1: (AuthenticationError, "Authentication failed (is Lock on in the app?)"),
    -2: (AuthorizationError, "Logged out"),
    -4: (LinknLinkError, "Command not supported"),
    -5: (NotReadyError, "No data captured yet"),
    -7: (AuthorizationError, "Control key expired"),
    -10: (NotReadyError, "No data captured yet"),
}


def _check_error(resp: bytes) -> None:
    code = struct.unpack_from("<h", resp, 0x22)[0]
    if code:
        cls, msg = _ERRORS.get(code, (LinknLinkError, "Device error"))
        raise cls(code, msg)


# --- helpers ---------------------------------------------------------------


def _checksum(data: bytes) -> int:
    return sum(data, 0xBEAF) & 0xFFFF


def trim_ir_code(data: bytes) -> bytes:
    """Strip AES padding from a captured Broadlink-format code."""
    if len(data) >= 4 and data[0] in _CODE_MARKERS:
        length = struct.unpack_from("<H", data, 2)[0]
        if 4 + length <= len(data):
            return bytes(data[: 4 + length])
    return bytes(data)


def decode_code(code: str) -> bytes:
    """Decode a base64 code, with or without the Broadlink-style 'b64:' prefix."""
    if code.startswith("b64:"):
        code = code[4:]
    return base64.b64decode(code)


def encode_code(data: bytes) -> str:
    return base64.b64encode(data).decode()


# Broadlink IR timing unit: 269/8192 ms ~= 32.84 us per tick.
_TICK_US = 32.84


def timings_to_code(timings: list[int]) -> bytes:
    """Encode signed microsecond timings (+pulse / -space) as a Broadlink IR code.

    Same encoding as python-broadlink's pulses_to_data, used by HA's Broadlink
    infrared emitter.
    """
    out = bytearray(4)
    out[0] = 0x26
    for t in timings:
        div, mod = divmod(round(abs(t) / _TICK_US), 256)
        if div:
            out += bytes((0, div))
        out.append(mod)
    struct.pack_into("<H", out, 2, len(out) - 4)
    return bytes(out)


def code_to_timings(code: bytes) -> list[int]:
    """Decode a Broadlink IR code to signed microsecond timings (+pulse / -space)."""
    end = min(4 + struct.unpack_from("<H", code, 2)[0], len(code))
    out: list[int] = []
    i = 4
    while i < end:
        ticks = code[i]
        i += 1
        if ticks == 0:
            if i + 2 > len(code):
                raise ValueError("Malformed IR code")
            ticks = (code[i] << 8) | code[i + 1]
            i += 2
        us = int(ticks * _TICK_US)
        out.append(us if len(out) % 2 == 0 else -us)
    return out


def _hello_packet() -> bytes:
    now = dt.datetime.now().astimezone()
    offset = int(now.utcoffset().total_seconds() // 3600)
    packet = bytearray(0x30)
    packet[0x08:0x0C] = offset.to_bytes(4, "little", signed=True)
    packet[0x0C:0x0E] = now.year.to_bytes(2, "little")
    packet[0x0E] = now.minute
    packet[0x0F] = now.hour
    packet[0x10] = now.year % 100
    packet[0x11] = now.isoweekday()
    packet[0x12] = now.day
    packet[0x13] = now.month
    packet[0x26] = 6
    struct.pack_into("<H", packet, 0x20, _checksum(packet))
    return bytes(packet)


@dataclass(frozen=True)
class DeviceInfo:
    host: str
    port: int
    devtype: int
    mac: str
    name: str
    is_locked: bool

    @property
    def model(self) -> str:
        return MODELS.get(self.devtype, f"Unknown ({self.devtype:#06x})")

    @property
    def supported(self) -> bool:
        return self.devtype in MODELS


# --- UDP transport -----------------------------------------------------------


class _Collector(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes] = asyncio.Queue()

    def datagram_received(self, data: bytes, addr) -> None:
        self.queue.put_nowait(data)

    def error_received(self, exc: Exception) -> None:  # e.g. ICMP unreachable
        pass


async def _request(
    host: str,
    port: int,
    packet: bytes,
    timeout: float,
    retry_interval: float,
    validate=None,
) -> bytes:
    """Send `packet`, resending every `retry_interval`, until a valid reply."""
    loop = asyncio.get_running_loop()
    transport, proto = await loop.create_datagram_endpoint(
        _Collector, remote_addr=(host, port), family=socket.AF_INET
    )
    deadline = time.monotonic() + timeout
    try:
        while (left := deadline - time.monotonic()) > 0:
            transport.sendto(packet)
            wait_until = time.monotonic() + min(retry_interval, left)
            while (wait := wait_until - time.monotonic()) > 0:
                try:
                    resp = await asyncio.wait_for(proto.queue.get(), wait)
                except TimeoutError:
                    break
                if validate is None or validate(resp):
                    return resp
        raise NetworkTimeoutError(-4000, f"No response from {host} within {timeout}s")
    finally:
        transport.close()


async def async_hello(
    host: str, port: int = DEFAULT_PORT, timeout: float = DEFAULT_TIMEOUT
) -> DeviceInfo:
    """Ask a device at `host` to identify itself. Works even when locked."""
    resp = await _request(
        host,
        port,
        _hello_packet(),
        timeout,
        DEFAULT_RETRY_INTERVAL,
        validate=lambda r: len(r) >= 0x80,
    )
    return DeviceInfo(
        host=host,
        port=port,
        devtype=struct.unpack_from("<H", resp, 0x34)[0],
        mac=resp[0x3A:0x40][::-1].hex(":"),
        name=resp[0x40:0x7F].split(b"\x00")[0].decode(errors="replace"),
        is_locked=bool(resp[0x7F]),
    )


# --- client ----------------------------------------------------------------


class ERemoteClient:
    """One authenticated session with an eRemote. Calls are serialized."""

    def __init__(
        self,
        host: str,
        port: int = DEFAULT_PORT,
        timeout: float = DEFAULT_TIMEOUT,
        retry_interval: float = DEFAULT_RETRY_INTERVAL,
    ) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.retry_interval = retry_interval
        self._lock = asyncio.Lock()
        self._info: DeviceInfo | None = None
        self._key = _INIT_KEY
        self._id = 0
        self._count = random.randint(0x8000, 0xFFFF)
        self._authed = False

    @property
    def info(self) -> DeviceInfo:
        """Device info from the last successful auth."""
        if self._info is None:
            raise RuntimeError("Call async_auth() first")
        return self._info

    def _crypt(self, key: bytes, data: bytes, encrypt: bool) -> bytes:
        c = Cipher(algorithms.AES(key), modes.CBC(_IV))
        op = c.encryptor() if encrypt else c.decryptor()
        return op.update(data) + op.finalize()

    def _build(self, ptype: int, payload: bytes, key: bytes) -> bytes:
        assert self._info is not None
        self._count = ((self._count + 1) | 0x8000) & 0xFFFF
        header = bytearray(0x38)
        header[0x00:0x08] = _MAGIC
        struct.pack_into("<HHH", header, 0x24, self._info.devtype, ptype, self._count)
        header[0x2A:0x30] = bytes.fromhex(self._info.mac.replace(":", ""))[::-1]
        struct.pack_into("<I", header, 0x30, self._id)
        struct.pack_into("<H", header, 0x34, _checksum(payload))
        payload = payload + bytes((16 - len(payload)) % 16)
        packet = header + self._crypt(key, payload, encrypt=True)
        struct.pack_into("<H", packet, 0x20, _checksum(packet))
        return bytes(packet)

    @staticmethod
    def _valid(resp: bytes) -> bool:
        if len(resp) < 0x38:
            return False
        stored = struct.unpack_from("<H", resp, 0x20)[0]
        return stored == _checksum(resp[:0x20] + b"\0\0" + resp[0x22:])

    async def _exchange(self, ptype: int, payload: bytes, key: bytes) -> bytes:
        resp = await _request(
            self.host,
            self.port,
            self._build(ptype, payload, key),
            self.timeout,
            self.retry_interval,
            validate=self._valid,
        )
        _check_error(resp)
        return self._crypt(key, resp[0x38:], encrypt=False)

    async def _auth_locked(self) -> None:
        if self._info is None:
            self._info = await async_hello(self.host, self.port, self.timeout)
        self._id = 0
        payload = bytearray(0x50)
        payload[0x04:0x14] = b"\x31" * 16
        payload[0x1E] = 0x01
        payload[0x2D] = 0x01
        payload[0x30:0x36] = b"Test 1"
        out = await self._exchange(_PTYPE_AUTH, bytes(payload), _INIT_KEY)
        self._id = struct.unpack_from("<I", out, 0)[0]
        self._key = bytes(out[0x04:0x14])
        self._authed = True

    async def async_auth(self) -> DeviceInfo:
        """Identify and authenticate. Raises AuthenticationError if locked."""
        async with self._lock:
            self._info = None
            await self._auth_locked()
            return self._info

    async def _command(self, cmd: int, data: bytes = b"") -> bytes:
        """Run a command, re-authenticating once if the session went stale."""
        async with self._lock:
            for attempt in (0, 1):
                if not self._authed:
                    await self._auth_locked()
                try:
                    out = await self._exchange(
                        _PTYPE_COMMAND, struct.pack("<I", cmd) + data, self._key
                    )
                    return out[4:]
                except (AuthorizationError, NetworkTimeoutError):
                    # Device rebooted / session dropped: start a new session.
                    self._authed = False
                    if attempt:
                        raise
            raise AssertionError("unreachable")

    async def async_send_code(self, code: bytes) -> None:
        await self._command(_CMD_SEND, code)

    async def async_learn(
        self, timeout: float = 30.0, poll_interval: float = 1.0, rearm: float = 10.0
    ) -> bytes:
        """Enter learning mode and wait for an IR code.

        The real device sometimes drops out of learning mode silently, so it
        is re-armed every `rearm` seconds within the window.
        """
        deadline = time.monotonic() + timeout
        next_arm = 0.0
        while time.monotonic() < deadline:
            if time.monotonic() >= next_arm:
                await self._command(_CMD_LEARN)
                next_arm = time.monotonic() + rearm
            await asyncio.sleep(poll_interval)
            try:
                data = await self._command(_CMD_CHECK)
            except NotReadyError:
                continue
            code = trim_ir_code(data)
            if code and any(code[4:]):
                return code
        raise LearnTimeout(f"No IR code received within {timeout:.0f}s")
