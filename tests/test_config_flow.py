"""Config flow behaviour (HA-level, PHACC): connectivity check on submit,
defaults per convention (502 / 247), duplicate-host abort.

Verified against the fake Modbus TCP dongle (tests/fake_slave.py) and an
unreachable loopback port.
"""

from __future__ import annotations

import asyncio
import socket

import pytest
import voluptuous as vol
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.data_entry_flow import FlowResultType
from custom_components.goodwe_eha.const import (
    CONF_HOST,
    CONF_PORT,
    CONF_UNIT_ID,
    DEFAULT_PORT,
    DEFAULT_UNIT_ID,
    DOMAIN,
)


@pytest.fixture
async def dongle():
    from .test_coordinator import Dongle

    d = Dongle()
    await d.start()
    yield d
    await d.close()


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

    schema = result["data_schema"].schema
    defaults = {}
    for key in schema:
        default = getattr(key, "default", None)
        if callable(default):
            value = default()
            if value is not vol.Undefined:
                defaults[getattr(key, "schema", None)] = value
    assert defaults.get(CONF_PORT) == DEFAULT_PORT == 502
    assert defaults.get(CONF_UNIT_ID) == DEFAULT_UNIT_ID == 247


async def test_config_flow_rejects_unreachable_dongle(hass):
    """An unreachable host/port is rejected with a clear cannot_connect error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: "127.0.0.1", CONF_PORT: unreachable_port(), CONF_UNIT_ID: 247},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}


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
    }
    assert dongle.host in result["title"]


async def test_config_flow_rejects_dongle_that_is_not_modbus(hass, dongle):
    """TCP-open but not answering Modbus is still rejected (check is at
    Modbus level, not just connect level)."""
    # A plain TCP server that accepts and never speaks Modbus. It exits as
    # soon as the client hangs up, so teardown doesn't wait on a sleep.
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


async def test_config_flow_duplicate_host_aborts(dongle, hass):
    """The same dongle host cannot be configured twice."""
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