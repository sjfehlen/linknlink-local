"""A fake LinknLink eRemote that speaks the device side of the protocol over UDP."""

from __future__ import annotations

import asyncio
import os
import struct

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

INIT_KEY = bytes.fromhex("097628343fe99e23765c1513accf8b02")
IV = bytes.fromhex("562e17996d093d28ddb3ba695a2e6f58")


def _cipher(key: bytes) -> Cipher:
    return Cipher(algorithms.AES(key), modes.CBC(IV))


def _enc(key: bytes, data: bytes) -> bytes:
    data = data + bytes((16 - len(data)) % 16)
    e = _cipher(key).encryptor()
    return e.update(data) + e.finalize()


def _dec(key: bytes, data: bytes) -> bytes:
    d = _cipher(key).decryptor()
    return d.update(data) + d.finalize()


def _checksum(data: bytes) -> int:
    return sum(data, 0xBEAF) & 0xFFFF


class FakeERemote(asyncio.DatagramProtocol):
    """Fake device. Codes 'arrive' after `capture_after` check_data calls."""

    def __init__(
        self,
        devtype: int = 0xAC90,
        mac: bytes = bytes.fromhex("e04b4100c72b"),
        name: str = "eRemote HA",
        locked: bool = False,
        captured_code: bytes | None = None,
        capture_after: int = 1,
        drop_first: int = 0,
    ) -> None:
        self.devtype = devtype
        self.mac = mac
        self.name = name
        self.locked = locked
        self.captured_code = captured_code
        self.capture_after = capture_after
        self.drop_first = drop_first
        self.key = INIT_KEY
        self.session_id = 0x1234ABCD
        self.learning = False
        self.checks = 0
        self.sent_codes: list[bytes] = []
        self.commands: list[int] = []
        self.transport: asyncio.DatagramTransport | None = None

    # asyncio plumbing ------------------------------------------------------
    def connection_made(self, transport):  # noqa: D401
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        if self.drop_first > 0:
            self.drop_first -= 1
            return
        if len(data) == 0x30:  # hello / discovery
            self.transport.sendto(self._hello_response(), addr)
            return
        ptype = struct.unpack_from("<H", data, 0x26)[0]
        assert data[0:8] == bytes.fromhex("5aa5aa555aa5aa55")
        assert struct.unpack_from("<H", data, 0x20)[0] == _checksum(
            data[:0x20] + b"\0\0" + data[0x22:]
        ), "bad packet checksum"
        if ptype == 0x65:
            self.transport.sendto(self._auth_response(data), addr)
        elif ptype == 0x6A:
            self.transport.sendto(self._command_response(data), addr)

    # responses -------------------------------------------------------------
    def _hello_response(self) -> bytes:
        resp = bytearray(0x80)
        struct.pack_into("<H", resp, 0x34, self.devtype)
        resp[0x3A:0x40] = self.mac[::-1]
        name = self.name.encode()
        resp[0x40 : 0x40 + len(name)] = name
        resp[0x7F] = 1 if self.locked else 0
        return bytes(resp)

    def _wrap(self, ptype_resp: int, err: int, payload: bytes, key: bytes) -> bytes:
        resp = bytearray(0x38)
        struct.pack_into("<H", resp, 0x26, ptype_resp)
        struct.pack_into("<h", resp, 0x22, err)
        resp += _enc(key, payload)
        struct.pack_into("<H", resp, 0x20, _checksum(resp))
        return bytes(resp)

    def _auth_response(self, data: bytes) -> bytes:
        if self.locked:
            return self._wrap(0x3E9, -1, b"", INIT_KEY)
        new_key = os.urandom(16)
        payload = struct.pack("<I", self.session_id) + new_key
        resp = self._wrap(0x3E9, 0, payload, INIT_KEY)
        self.key = new_key
        return resp

    def _command_response(self, data: bytes) -> bytes:
        if struct.unpack_from("<I", data, 0x30)[0] != self.session_id:
            return self._wrap(0x3EE, -7, b"", INIT_KEY)  # control key expired
        payload = _dec(self.key, data[0x38:])
        cmd = struct.unpack_from("<I", payload, 0)[0]
        self.commands.append(cmd)
        body = payload[4:]
        err, out = 0, b""
        if cmd == 0x2:  # send IR
            length = struct.unpack_from("<H", body, 2)[0]
            self.sent_codes.append(bytes(body[: 4 + length]))
        elif cmd == 0x3:  # enter learning
            self.learning = True
            self.checks = 0
        elif cmd == 0x4:  # check data
            self.checks += 1
            if self.learning and self.captured_code and self.checks > self.capture_after:
                out = self.captured_code
                self.learning = False
            else:
                err = -5  # what the real device returns while waiting
        else:
            err = -4
        return self._wrap(0x3EE, err, struct.pack("<I", cmd) + out, self.key)


async def start_fake(**kwargs) -> tuple[FakeERemote, int, asyncio.DatagramTransport]:
    loop = asyncio.get_running_loop()
    transport, proto = await loop.create_datagram_endpoint(
        lambda: FakeERemote(**kwargs), local_addr=("127.0.0.1", 0)
    )
    port = transport.get_extra_info("sockname")[1]
    return proto, port, transport
