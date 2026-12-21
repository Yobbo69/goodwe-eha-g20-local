"""Sensor platform + integration setup (HA-level, PHACC), backed by the
fake Modbus TCP dongle.

Acceptance criteria covered here (ticket #1 identity, kept green through
tickets #2 and #4): a Battery device with the SOC sensor appears; SOC is
plain integer percent; after 3 consecutive slow-tier read failures the
entity goes unavailable (stale value never served as fresh) and recovers
on a successful read; slow-tier first-refresh failure does not block
entry setup; CancelledError propagates; unloading shuts all tiers down.
"""

from __future__ import annotations

import asyncio
import socket

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.goodwe_eha.const import (
    CONF_HOST,
    CONF_PORT,
    CONF_UNIT_ID,
    DEFAULT_UNIT_ID,
    DOMAIN,
    MAX_CONSECUTIVE_FAILURES,
    SOC_ADDRESS,
    WORK_MODE_ADDRESS,
)
from custom_components.goodwe_eha.coordinator import GoodWeSlowCoordinator

from .helpers import BATTERY_MODEL, setup_entry

ENTITY_ID = "sensor.battery_state_of_charge"


async def test_battery_device_with_soc_sensor_appears(hass, dongle):
    """Setup creates a Battery device carrying the SOC sensor."""
    entry = await setup_entry(hass, dongle)

    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_device_by_identifier(
        (DOMAIN, f"{entry.entry_id}_battery"), entry.entry_id
    )
    assert device is not None
    assert device.model == BATTERY_MODEL
    assert device.name == "Battery"

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "49"
    assert state.attributes["unit_of_measurement"] == "%"
    assert state.attributes["device_class"] == "battery"

    ent_reg = er.async_get(hass)
    soc_entities = [
        e.entity_id
        for e in ent_reg.entities.values()
        if e.config_entry_id == entry.entry_id and "state_of_charge" in e.entity_id
    ]
    assert soc_entities == [ENTITY_ID]


async def test_soc_sensor_unavailable_after_three_failures_never_stale(hass, dongle):
    """3 consecutive slow-tier read failures -> entity unavailable; last
    value is not served as fresh; a successful read restores it."""
    entry = await setup_entry(hass, dongle)
    runtime = entry.runtime_data
    assert hass.states.get(ENTITY_ID).state == "49"

    dongle.slave.registers.pop(SOC_ADDRESS, None)
    for i in range(MAX_CONSECUTIVE_FAILURES):
        await runtime.slow.async_refresh()
        await hass.async_block_till_done()
        if i < MAX_CONSECUTIVE_FAILURES - 1:
            assert hass.states.get(ENTITY_ID).state == "49"

    state = hass.states.get(ENTITY_ID)
    assert state.state == "unavailable", (
        "stale SOC must never be served as fresh after the failure budget"
    )
    assert runtime.client.connected is True
    await runtime.fast.async_refresh()
    assert runtime.fast.is_available is True

    dongle.slave.registers[SOC_ADDRESS] = 43
    await runtime.slow.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == "43"


async def test_slow_tier_first_refresh_failure_does_not_block_setup(hass, dongle):
    """A failing slow-tier first refresh still loads fast entities and recovers."""
    saved_mode = dongle.slave.registers.pop(WORK_MODE_ADDRESS)
    entry = await setup_entry(hass, dongle)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.battery_power").state == "-504"
    assert hass.states.get(ENTITY_ID).state == "unknown"

    dongle.slave.registers[WORK_MODE_ADDRESS] = saved_mode
    await entry.runtime_data.slow.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == "49"


async def test_slow_tier_first_refresh_propagates_cancelled_error(
    hass, dongle, monkeypatch
):
    """CancelledError during slow-tier first refresh propagates and cleans up."""
    from custom_components.goodwe_eha import async_setup_entry

    async def cancel_refresh(self):
        raise asyncio.CancelledError

    monkeypatch.setattr(
        GoodWeSlowCoordinator, "async_config_entry_first_refresh", cancel_refresh
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=dongle.host,
        data={
            CONF_HOST: dongle.host,
            CONF_PORT: dongle.port,
            CONF_UNIT_ID: DEFAULT_UNIT_ID,
        },
        state=ConfigEntryState.SETUP_IN_PROGRESS,
    )
    entry.add_to_hass(hass)
    with pytest.raises(asyncio.CancelledError):
        await async_setup_entry(hass, entry)
    assert entry.runtime_data.client.connected is False


async def test_unload_entry_shuts_down_coordinators_and_closes_client(hass, dongle):
    """Unloading shuts down ALL tier coordinators and closes the client."""
    entry = await setup_entry(hass, dongle)
    runtime = entry.runtime_data
    client = runtime.client
    assert client.connected is True

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert not hasattr(entry, "runtime_data")
    assert runtime.fast._shutdown_requested is True
    assert runtime.slow._shutdown_requested is True
    assert runtime.diagnostic._shutdown_requested is True
    assert client.connected is False


async def test_entry_setup_fails_when_dongle_unreachable(hass):
    """Setup against an unreachable dongle raises ConfigEntryNotReady."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="127.0.0.1",
        data={CONF_HOST: "127.0.0.1", CONF_PORT: port, CONF_UNIT_ID: DEFAULT_UNIT_ID},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state in (ConfigEntryState.SETUP_RETRY, ConfigEntryState.SETUP_ERROR)
    assert hass.states.get(ENTITY_ID) is None
