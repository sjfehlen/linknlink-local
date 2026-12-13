"""Tests for the LinknLink eRemote protocol client, against a fake device."""

import base64

import pytest

from llk_protocol import (
    AuthenticationError,
    DeviceInfo,
    ERemoteClient,
    LearnTimeout,
    NetworkTimeoutError,
    async_hello,
    decode_code,
    trim_ir_code,
)

from .fake_device import start_fake

# The real code captured from the user's eRemote HA (truncated to a valid frame).
IR_CODE = bytes.fromhex(
    "26000c00" "0001258e1311143513111311"
)


@pytest.fixture
async def fake(request):
    kwargs = getattr(request, "param", {})
    proto, port, transport = await start_fake(**kwargs)
    yield proto, port
    transport.close()


async def test_hello_reads_device_info(fake):
    _, port = fake
    info = await async_hello("127.0.0.1", port=port, timeout=2)
    assert info == DeviceInfo(
        host="127.0.0.1",
        port=port,
        devtype=0xAC90,
        mac="e0:4b:41:00:c7:2b",
        name="eRemote HA",
        is_locked=False,
    )
    assert info.model == "eRemote HA"


@pytest.mark.parametrize("fake", [{"locked": True}], indirect=True)
async def test_locked_device_fails_auth(fake):
    _, port = fake
    client = ERemoteClient("127.0.0.1", port=port, timeout=2)
    with pytest.raises(AuthenticationError):
        await client.async_auth()


async def test_send_code_reaches_device(fake):
    proto, port = fake
    client = ERemoteClient("127.0.0.1", port=port, timeout=2)
    await client.async_send_code(IR_CODE)
    assert proto.sent_codes == [IR_CODE]


async def test_send_reauths_automatically(fake):
    proto, port = fake
    client = ERemoteClient("127.0.0.1", port=port, timeout=2)
    await client.async_send_code(IR_CODE)
    proto.key = bytes(16)  # simulate device reboot: old session key now wrong
    proto.session_id = 0x99  # and a new session id
    # The client should get garbage/error, re-auth and retry once.
    await client.async_send_code(IR_CODE)
    assert proto.sent_codes[-1] == IR_CODE


@pytest.mark.parametrize(
    "fake", [{"captured_code": IR_CODE + bytes(4), "capture_after": 2}], indirect=True
)
async def test_learn_returns_trimmed_code(fake):
    proto, port = fake
    client = ERemoteClient("127.0.0.1", port=port, timeout=2)
    code = await client.async_learn(timeout=5, poll_interval=0.05)
    assert code == IR_CODE
    assert proto.commands[0] == 0x3  # entered learning first


async def test_learn_times_out(fake):
    _, port = fake
    client = ERemoteClient("127.0.0.1", port=port, timeout=2)
    with pytest.raises(LearnTimeout):
        await client.async_learn(timeout=0.3, poll_interval=0.05)


@pytest.mark.parametrize("fake", [{"drop_first": 1}], indirect=True)
async def test_retries_dropped_packet(fake):
    proto, port = fake
    client = ERemoteClient("127.0.0.1", port=port, timeout=3, retry_interval=0.2)
    await client.async_send_code(IR_CODE)
    assert proto.sent_codes == [IR_CODE]


async def test_unreachable_host_times_out():
    with pytest.raises(NetworkTimeoutError):
        await async_hello("127.0.0.1", port=9, timeout=0.5)


def test_trim_ir_code_drops_padding():
    assert trim_ir_code(IR_CODE + bytes(8)) == IR_CODE


def test_trim_leaves_unknown_format_alone():
    assert trim_ir_code(b"\x99\x00\x01\x00abc") == b"\x99\x00\x01\x00abc"


def test_decode_code_accepts_b64_prefix_and_plain():
    b64 = base64.b64encode(IR_CODE).decode()
    assert decode_code("b64:" + b64) == IR_CODE
    assert decode_code(b64) == IR_CODE
