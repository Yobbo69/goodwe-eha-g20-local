"""Config, reconfigure, and options flow behaviour (HA-level, PHACC).

Verified against the fake Modbus TCP dongle (tests/fake_slave.py) and an
unreachable loopback port.
"""

from __future__ import annotations

import asyncio
import json
import socket
from datetime import timedelta

import probatio
import pytest
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.goodwe_eha.const import (
    CONF_ENABLE_CONTROL,
    CONF_FAST_SCAN_INTERVAL,
    CONF_HOST,
    CONF_PHASE_SYSTEM,
    CONF_PORT,
    CONF_SLOW_SCAN_INTERVAL,
    CONF_UNIT_ID,
    DEFAULT_PHASE_SYSTEM,
    DEFAULT_PORT,
    DEFAULT_UNIT_ID,
    DOMAIN,
    FAST_SCAN_INTERVAL,
    SLOW_SCAN_INTERVAL,
    SOC_ADDRESS,
)

from .helpers import COMPONENT_DIR, Dongle, setup_entry


def unreachable_port() -> int:
    """A loopback port with nothing listening (bind then release)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_form_offers_convention_defaults(hass):
    """Port defaults to 502 and unit id to 247 on the presented form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] is FlowResultType.FORM

    defaults = {}
    for key in result["data_schema"].schema:
        default = getattr(key, "default", None)
        if callable(default):
            value = default()
            if value is not probatio.UNDEFINED:
                defaults[getattr(key, "schema", None)] = value
    assert defaults.get(CONF_PORT) == DEFAULT_PORT == 502
    assert defaults.get(CONF_UNIT_ID) == DEFAULT_UNIT_ID == 247


async def test_config_flow_rejects_unreachable_dongle(hass):
    """An unreachable host/port is rejected with a clear cannot_connect error."""
    port = unreachable_port()
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "127.0.0.1", CONF_PORT: port, CONF_UNIT_ID: 247},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}

    suggested = {
        getattr(key, "schema", None): key.description.get("suggested_value")
        for key in result["data_schema"].schema
        if getattr(key, "description", None)
    }
    assert suggested == {
        CONF_HOST: "127.0.0.1",
        CONF_PORT: port,
        CONF_UNIT_ID: 247,
        CONF_PHASE_SYSTEM: DEFAULT_PHASE_SYSTEM,
    }


async def test_config_flow_accepts_valid_dongle(dongle, hass):
    """A dongle that answers Modbus TCP is accepted; entry data is kept."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: dongle.host, CONF_PORT: dongle.port, CONF_UNIT_ID: 247},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_HOST: dongle.host,
        CONF_PORT: dongle.port,
        CONF_UNIT_ID: 247,
        CONF_PHASE_SYSTEM: DEFAULT_PHASE_SYSTEM,
    }
    assert dongle.host in result["title"]


async def test_config_flow_strips_host_whitespace(dongle, hass):
    """Leading/trailing whitespace around host is stripped before storage."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: f"  {dongle.host}  ", CONF_PORT: dongle.port, CONF_UNIT_ID: 247},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_HOST] == dongle.host
    assert result["title"] == f"GoodWe EHA G20 ({dongle.host})"


async def test_config_flow_rejects_dongle_that_is_not_modbus(hass, dongle):
    """TCP-open but not answering Modbus is rejected."""

    async def silent(reader, writer):
        await reader.read()
        writer.close()

    server = await asyncio.start_server(silent, dongle.host, 0)
    port = server.sockets[0].getsockname()[1]
    try:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: dongle.host, CONF_PORT: port, CONF_UNIT_ID: 247},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "cannot_connect"}
    finally:
        server.close()
        await server.wait_closed()


async def test_config_flow_rejects_modbus_exception_response(dongle, hass):
    """A dongle answering FC03 with a Modbus exception is rejected."""
    dongle.slave.mode = "exc"
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: dongle.host, CONF_PORT: dongle.port, CONF_UNIT_ID: 247},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_config_flow_rejects_out_of_range_soc_sentinel(dongle, hass):
    """A device answering SOC with 0xFFFF is rejected."""
    dongle.slave.registers[SOC_ADDRESS] = 0xFFFF
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: dongle.host, CONF_PORT: dongle.port, CONF_UNIT_ID: 247},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


@pytest.mark.parametrize(
    "user_input",
    [
        {CONF_HOST: "   ", CONF_PORT: 502, CONF_UNIT_ID: 247},
        {CONF_HOST: "127.0.0.1", CONF_PORT: 0, CONF_UNIT_ID: 247},
        {CONF_HOST: "127.0.0.1", CONF_PORT: 65536, CONF_UNIT_ID: 247},
        {CONF_HOST: "127.0.0.1", CONF_PORT: 502, CONF_UNIT_ID: 0},
        {CONF_HOST: "127.0.0.1", CONF_PORT: 502, CONF_UNIT_ID: 248},
    ],
)
async def test_config_flow_rejects_invalid_schema_inputs(hass, user_input):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(result["flow_id"], user_input)


async def test_config_flow_duplicate_host_aborts(dongle, hass):
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=dongle.host,
        data={CONF_HOST: dongle.host, CONF_PORT: dongle.port, CONF_UNIT_ID: 247},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={CONF_HOST: dongle.host, CONF_PORT: dongle.port, CONF_UNIT_ID: 247},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_config_flow_duplicate_host_case_and_whitespace_insensitive(hass):
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="dongle.local",
        data={CONF_HOST: "dongle.local", CONF_PORT: 502, CONF_UNIT_ID: 247},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={CONF_HOST: "  DONGLE.LOCAL ", CONF_PORT: 502, CONF_UNIT_ID: 247},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure_same_host_preserves_entry_and_reloads(dongle, hass):
    """Updating port/unit_id on the same host does not self-abort and keeps entry_id."""
    entry = await setup_entry(hass, dongle)
    original_entry_id = entry.entry_id

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    suggested = {
        getattr(key, "schema", None): key.description.get("suggested_value")
        for key in result["data_schema"].schema
        if getattr(key, "description", None)
    }
    assert suggested == {
        CONF_HOST: dongle.host,
        CONF_PORT: dongle.port,
        CONF_UNIT_ID: DEFAULT_UNIT_ID,
    }

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: dongle.host, CONF_PORT: dongle.port, CONF_UNIT_ID: 1},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.entry_id == original_entry_id
    assert entry.data[CONF_UNIT_ID] == 1


async def test_reconfigure_unchanged_conn_reuses_existing_client(
    dongle, hass, monkeypatch
):
    """Toggling enable_control on the same host/port/unit_id opens no 2nd socket."""
    from custom_components.goodwe_eha import config_flow as cf

    entry = await setup_entry(hass, dongle)
    original_client = entry.runtime_data.client
    created = 0
    real_cls = cf.GoodWeModbusClient

    def tracking_cls(*args, **kwargs):
        nonlocal created
        created += 1
        return real_cls(*args, **kwargs)

    monkeypatch.setattr(cf, "GoodWeModbusClient", tracking_cls)
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_HOST: dongle.host,
            CONF_PORT: dongle.port,
            CONF_UNIT_ID: DEFAULT_UNIT_ID,
            CONF_ENABLE_CONTROL: True,
        },
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert created == 0
    assert entry.runtime_data.client is not original_client  # reloaded cleanly


async def test_reconfigure_form_schema_serializes_for_ui(dongle, hass):
    """The reconfigure form must survive HA's UI schema serialization.

    Regression (v0.2.0 field test): the control field used
    ``probatio.Boolean()`` — a bare predicate function that
    ``probatio.to_field_list`` (called by
    ``data_entry_flow._prepare_result_json`` for every form render)
    cannot serialize, so the real UI died with "Config flow could not
    be loaded: 500 Internal Server Error" while PHACC tests — which
    never serialize the form — passed.
    """
    import probatio
    from homeassistant.helpers import config_validation as cv

    entry = await setup_entry(hass, dongle)
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    fields = probatio.to_field_list(
        result["data_schema"], custom_serializer=cv.custom_serializer
    )
    control = [f for f in fields if f["name"] == CONF_ENABLE_CONTROL]
    assert len(control) == 1
    assert control[0]["type"] == "boolean"
    assert control[0]["default"] is False
    # Ticket #43: the phase-system select must serialize too.
    phase = [f for f in fields if f["name"] == CONF_PHASE_SYSTEM]
    assert len(phase) == 1
    assert phase[0]["selector"]["select"]["options"] == ["single", "three"]
    assert phase[0]["default"] == DEFAULT_PHASE_SYSTEM == "three"


async def test_reconfigure_new_host_updates_unique_id_title_and_data(dongle, hass):
    entry = await setup_entry(hass, dongle)
    target = Dongle()
    await target.start()
    try:
        result = await entry.start_reconfigure_flow(hass)
        # Use "localhost" so host.lower() differs from "127.0.0.1".
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: "localhost", CONF_PORT: target.port, CONF_UNIT_ID: 247},
        )
        await hass.async_block_till_done()
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reconfigure_successful"
        assert entry.unique_id == "localhost"
        assert entry.title == "GoodWe EHA G20 (localhost)"
        # Ticket #15: the reconfigure form carries the control opt-in; a
        # submit that does not set it persists the schema default (False).
        # Ticket #43: the phase-system select persists its default too.
        assert entry.data == {
            CONF_HOST: "localhost",
            CONF_PORT: target.port,
            CONF_UNIT_ID: 247,
            CONF_ENABLE_CONTROL: False,
            CONF_PHASE_SYSTEM: DEFAULT_PHASE_SYSTEM,
        }
    finally:
        await target.close()


async def test_reconfigure_unreachable_shows_error(dongle, hass):
    entry = await setup_entry(hass, dongle)
    bad_port = unreachable_port()
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: dongle.host, CONF_PORT: bad_port, CONF_UNIT_ID: 247},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_reconfigure_colliding_host_aborts(dongle, hass):
    entry = await setup_entry(hass, dongle)
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="other.local",
        data={CONF_HOST: "other.local", CONF_PORT: 502, CONF_UNIT_ID: 247},
    ).add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "OTHER.LOCAL", CONF_PORT: 502, CONF_UNIT_ID: 247},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_options_flow_updates_intervals_and_reloads(dongle, hass):
    entry = await setup_entry(hass, dongle)
    assert entry.runtime_data.fast.update_interval == timedelta(seconds=FAST_SCAN_INTERVAL)
    assert entry.runtime_data.slow.update_interval == timedelta(seconds=SLOW_SCAN_INTERVAL)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    defaults = {}
    for key in result["data_schema"].schema:
        default = getattr(key, "default", None)
        if callable(default):
            value = default()
            if value is not probatio.UNDEFINED:
                defaults[getattr(key, "schema", None)] = value
    assert defaults == {
        CONF_FAST_SCAN_INTERVAL: FAST_SCAN_INTERVAL,
        CONF_SLOW_SCAN_INTERVAL: SLOW_SCAN_INTERVAL,
    }

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={CONF_FAST_SCAN_INTERVAL: 5, CONF_SLOW_SCAN_INTERVAL: 30},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.runtime_data.fast.update_interval == timedelta(seconds=5)
    assert entry.runtime_data.slow.update_interval == timedelta(seconds=30)


@pytest.mark.parametrize(
    "user_input",
    [
        {CONF_FAST_SCAN_INTERVAL: 0, CONF_SLOW_SCAN_INTERVAL: 10},
        {CONF_FAST_SCAN_INTERVAL: 61, CONF_SLOW_SCAN_INTERVAL: 10},
        {CONF_FAST_SCAN_INTERVAL: 2, CONF_SLOW_SCAN_INTERVAL: 4},
        {CONF_FAST_SCAN_INTERVAL: 2, CONF_SLOW_SCAN_INTERVAL: 301},
    ],
)
async def test_options_flow_rejects_out_of_range_intervals(dongle, hass, user_input):
    entry = await setup_entry(hass, dongle)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], user_input=user_input
        )


def test_translations_define_required_keys_and_match():
    """strings.json and translations/en.json match and define required keys."""
    strings_text = (COMPONENT_DIR / "strings.json").read_text(encoding="utf-8")
    en_text = (COMPONENT_DIR / "translations" / "en.json").read_text(encoding="utf-8")
    assert strings_text == en_text

    data = json.loads(strings_text)
    form_error = data["config"]["error"]["cannot_connect"]
    exc_message = data["exceptions"]["cannot_connect"]["message"]
    assert isinstance(form_error, str) and form_error.strip()
    assert isinstance(exc_message, str) and exc_message.strip()
    assert "reconfigure" in data["config"]["step"]
    assert "reconfigure_successful" in data["config"]["abort"]
    assert "init" in data["options"]["step"]
