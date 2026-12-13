"""Home Assistant tests: config flow + remote entity against the fake eRemote."""

from __future__ import annotations

import base64
import functools

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant import config_entries  # noqa: E402
from homeassistant.const import CONF_HOST  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402

from custom_components.linknlink_local import config_flow, protocol  # noqa: E402
from custom_components.linknlink_local import remote as remote_mod  # noqa: E402
import custom_components.linknlink_local as init_mod  # noqa: E402
from custom_components.linknlink_local.const import DOMAIN  # noqa: E402

from .fake_device import start_fake  # noqa: E402

IR_CODE = bytes.fromhex("26000c00" "0001258e1311143513111311")
ENTITY = "remote.eremote_ha"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
async def fake(request, monkeypatch):
    """Start a fake eRemote and point the integration at its port."""
    kwargs = getattr(request, "param", {})
    proto, port, transport = await start_fake(**kwargs)
    client_cls = functools.partial(protocol.ERemoteClient, port=port, retry_interval=0.2)
    hello = functools.partial(protocol.async_hello, port=port)
    for mod in (config_flow, init_mod):
        monkeypatch.setattr(mod, "ERemoteClient", client_cls)
    for mod in (config_flow, remote_mod):
        monkeypatch.setattr(mod, "async_hello", hello)
    yield proto
    transport.close()


async def _start_flow(hass: HomeAssistant, host="127.0.0.1"):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: host}
    )


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="e0:4b:41:00:c7:2b", data={CONF_HOST: "127.0.0.1"}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


# --- config flow ---------------------------------------------------------------


async def test_flow_creates_entry(hass, fake):
    result = await _start_flow(hass)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "eRemote HA"
    assert result["data"] == {CONF_HOST: "127.0.0.1"}
    assert result["result"].unique_id == "e0:4b:41:00:c7:2b"


@pytest.mark.parametrize("fake", [{"locked": True}], indirect=True)
async def test_flow_locked_device(hass, fake):
    result = await _start_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "device_locked"}


@pytest.mark.parametrize("fake", [{"devtype": 0x1234}], indirect=True)
async def test_flow_unsupported_device(hass, fake):
    result = await _start_flow(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_supported"


async def test_flow_cannot_connect(hass, monkeypatch):
    monkeypatch.setattr(
        config_flow,
        "async_hello",
        functools.partial(protocol.async_hello, port=9, timeout=0.3),
    )
    result = await _start_flow(hass)
    assert result["errors"] == {"base": "cannot_connect"}


async def test_flow_already_configured(hass, fake):
    MockConfigEntry(
        domain=DOMAIN, unique_id="e0:4b:41:00:c7:2b", data={CONF_HOST: "10.0.0.9"}
    ).add_to_hass(hass)
    result = await _start_flow(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


# --- remote entity ---------------------------------------------------------------


async def test_setup_creates_remote(hass, fake):
    await _setup(hass)
    state = hass.states.get(ENTITY)
    assert state is not None
    assert state.state == "on"


@pytest.mark.parametrize("fake", [{"locked": True}], indirect=True)
async def test_setup_locked_errors(hass, fake):
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id="e0:4b:41:00:c7:2b", data={CONF_HOST: "127.0.0.1"}
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR


async def test_send_b64_code(hass, fake):
    await _setup(hass)
    await hass.services.async_call(
        "remote",
        "send_command",
        {"entity_id": ENTITY, "command": "b64:" + base64.b64encode(IR_CODE).decode()},
        blocking=True,
    )
    assert fake.sent_codes == [IR_CODE]


@pytest.mark.parametrize(
    "fake", [{"captured_code": IR_CODE + bytes(4), "capture_after": 1}], indirect=True
)
async def test_learn_send_delete_roundtrip(hass, fake, monkeypatch, hass_storage):
    monkeypatch.setattr(
        protocol.ERemoteClient,
        "async_learn",
        functools.partialmethod(protocol.ERemoteClient.async_learn, poll_interval=0.05),
    )
    await _setup(hass)
    await hass.services.async_call(
        "remote",
        "learn_command",
        {"entity_id": ENTITY, "device": "tv", "command": "power"},
        blocking=True,
    )
    attrs = hass.states.get(ENTITY).attributes
    assert attrs["learned_commands"] == {"tv": ["power"]}
    stored = hass_storage[f"{DOMAIN}_codes_e04b4100c72b"]["data"]
    assert base64.b64decode(stored["tv"]["power"]) == IR_CODE

    await hass.services.async_call(
        "remote",
        "send_command",
        {"entity_id": ENTITY, "device": "tv", "command": "power", "num_repeats": 2,
         "delay_secs": 0},
        blocking=True,
    )
    assert fake.sent_codes == [IR_CODE, IR_CODE]

    await hass.services.async_call(
        "remote",
        "delete_command",
        {"entity_id": ENTITY, "device": "tv", "command": "power"},
        blocking=True,
    )
    assert hass.states.get(ENTITY).attributes["learned_commands"] == {}


async def test_send_unknown_command_is_validation_error(hass, fake):
    await _setup(hass)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "remote",
            "send_command",
            {"entity_id": ENTITY, "device": "tv", "command": "nope"},
            blocking=True,
        )
    assert fake.sent_codes == []


async def test_learn_timeout_raises(hass, fake, monkeypatch):
    monkeypatch.setattr(remote_mod, "LEARN_TIMEOUT", 0.3)
    monkeypatch.setattr(
        protocol.ERemoteClient,
        "async_learn",
        functools.partialmethod(protocol.ERemoteClient.async_learn, poll_interval=0.05),
    )
    await _setup(hass)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "remote",
            "learn_command",
            {"entity_id": ENTITY, "device": "tv", "command": "power"},
            blocking=True,
        )


async def test_turned_off_remote_does_not_send(hass, fake):
    await _setup(hass)
    await hass.services.async_call("remote", "turn_off", {"entity_id": ENTITY}, blocking=True)
    await hass.services.async_call(
        "remote",
        "send_command",
        {"entity_id": ENTITY, "command": "b64:" + base64.b64encode(IR_CODE).decode()},
        blocking=True,
    )
    assert fake.sent_codes == []
