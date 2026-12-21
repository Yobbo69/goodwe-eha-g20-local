"""Sensor platform + integration setup (HA-level, PHACC), backed by the
fake Modbus TCP dongle.

Acceptance criteria covered here (ticket #1 identity, kept green through
the ticket #2 amendment): a Battery device with the SOC sensor appears;
SOC is plain integer percent; after 3 consecutive slow-tier read failures
the entity goes unavailable (stale value never served as fresh) and
recovers on a successful read; unloading shuts both tiers down. The full
three-device / eight-entity shape is asserted in
tests/test_sensor_platform.py.
"""

from __future__ import annotations

import pytest
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.goodwe_eha.const import (
    CONF_HOST,
    CONF_PORT,
    CONF_UNIT_ID,
    DEFAULT_UNIT_ID,
    DOMAIN,
    MAX_CONSECUTIVE_FAILURES,
    SOC_ADDRESS,
)

BATTERY_MODEL = "GW9.0-BAT-D-G20"
ENTITY_ID = "sensor.battery_state_of_charge"


@pytest.fixture
async def dongle():
    from .test_coordinator import Dongle

    d = Dongle()
    await d.start()
    yield d
    await d.close()


async def setup_entry(hass, dongle) -> MockConfigEntry:
    """Add and set up a config entry pointed at the fake dongle."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=dongle.host,
        data={
            CONF_HOST: dongle.host,
            CONF_PORT: dongle.port,
            CONF_UNIT_ID: DEFAULT_UNIT_ID,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_battery_device_with_soc_sensor_appears(hass, dongle):
    """Setup creates a Battery device carrying the SOC sensor.

    Adapted for ticket #2: the entry now carries eight entities across
    three devices (Battery/Inverter/Meter); the full shape is asserted in
    tests/test_sensor_platform.py. This test keeps the ticket-#1 identity
    checks: the Battery device and the single SOC entity.
    """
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
    # Plain integer percent, matching the field-verified seed (49 %).
    assert state.state == "49"
    assert state.attributes["unit_of_measurement"] == "%"
    assert state.attributes["device_class"] == "battery"

    # Exactly one SOC entity on the entry (re-tiered to slow, not duplicated).
    from homeassistant.helpers import entity_registry as er

    ent_reg = er.async_get(hass)
    soc_entities = [
        e.entity_id
        for e in ent_reg.entities.values()
        if e.config_entry_id == entry.entry_id and "state_of_charge" in e.entity_id
    ]
    assert soc_entities == [ENTITY_ID]


async def test_soc_sensor_unavailable_after_three_failures_never_stale(hass, dongle):
    """3 consecutive slow-tier read failures -> entity unavailable; last
    value is not served as fresh; a successful read restores it.

    Adapted for ticket #2: SOC rides the slow tier, and the fail-safe is
    per tier — the failure is injected on the slow tier only (SOC register
    removed so its exact-address read answers EXC2) while the fast tier
    keeps working.
    """
    entry = await setup_entry(hass, dongle)
    runtime = entry.runtime_data
    assert hass.states.get(ENTITY_ID).state == "49"

    dongle.slave.registers.pop(SOC_ADDRESS, None)
    for i in range(MAX_CONSECUTIVE_FAILURES):
        await runtime.slow.async_refresh()
        await hass.async_block_till_done()
        if i < MAX_CONSECUTIVE_FAILURES - 1:
            # Within the failure budget the last value still stands.
            assert hass.states.get(ENTITY_ID).state == "49"

    state = hass.states.get(ENTITY_ID)
    assert state.state == "unavailable", (
        "stale SOC must never be served as fresh after the failure budget"
    )
    # Per-tier fail-safe: the fast tier is untouched.
    assert runtime.fast.is_available is True

    # Recovery: dongle answers again with a new value.
    dongle.slave.registers[SOC_ADDRESS] = 43
    await runtime.slow.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == "43"


async def test_unload_entry_shuts_down_coordinators_and_closes_client(hass, dongle):
    """Unloading shuts down BOTH tier coordinators and closes the shared
    Modbus client. Adapted for the ticket-#2 runtime-data holder."""
    entry = await setup_entry(hass, dongle)
    runtime = entry.runtime_data
    client = runtime.client
    assert client.connected is True

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert not hasattr(entry, "runtime_data")
    assert runtime.fast._shutdown_requested is True
    assert runtime.slow._shutdown_requested is True
    assert client.connected is False


async def test_entry_setup_fails_when_dongle_unreachable(hass):
    """Setup against an unreachable dongle raises ConfigEntryNotReady
    (HA retries with backoff); no entity is created."""
    import socket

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

    assert entry.state is not None
    from homeassistant.config_entries import ConfigEntryState

    assert entry.state in (ConfigEntryState.SETUP_RETRY, ConfigEntryState.SETUP_ERROR)
    assert hass.states.get(ENTITY_ID) is None
