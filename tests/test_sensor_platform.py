"""Sensor platform + two-tier entity shape (HA-level, PHACC), backed by the
fake Modbus TCP dongle.

Covers ticket #2 (amended) acceptance criteria at the HA level:
- Three devices (Battery, Inverter, Meter) carry their fast-tier entities;
  the slow tier carries SOC (re-tiered, entity stays — no duplicates) and
  work mode with enum labels.
- Fast entities bind to the fast coordinator (~2 s), slow entities to the
  slow coordinator (~10 s); each tier's fail-safe makes only that tier's
  entities unavailable.
"""

from __future__ import annotations

import pytest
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
)

from .test_sensor_platform_ticket4 import ALL_NEW_ENTITY_IDS

BATTERY_MODEL = "GW9.0-BAT-D-G20"
INVERTER_MODEL = "GW9.999K-EHA-G20"

# Entity ids established by the ticket #2 naming convention.
SOC_ENTITY_ID = "sensor.battery_state_of_charge"
BATTERY_POWER_ENTITY_ID = "sensor.battery_power"
BATTERY_CURRENT_ENTITY_ID = "sensor.battery_current"
BATTERY_MODE_ENTITY_ID = "sensor.battery_mode"
PV_POWER_ENTITY_ID = "sensor.inverter_pv_power"
INVERTER_POWER_ENTITY_ID = "sensor.inverter_power"
WORK_MODE_ENTITY_ID = "sensor.inverter_work_mode"
GRID_EXCHANGE_ENTITY_ID = "sensor.meter_grid_exchange"

# The ticket-#2 entity set plus the ticket-#4 slow-tier telemetry
# entities — the full set the config entry creates (no duplicates).
ALL_ENTITY_IDS = [
    SOC_ENTITY_ID,
    BATTERY_POWER_ENTITY_ID,
    BATTERY_CURRENT_ENTITY_ID,
    BATTERY_MODE_ENTITY_ID,
    PV_POWER_ENTITY_ID,
    INVERTER_POWER_ENTITY_ID,
    WORK_MODE_ENTITY_ID,
    GRID_EXCHANGE_ENTITY_ID,
    *ALL_NEW_ENTITY_IDS,
]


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


class TestDeviceAndEntityShape:
    """Three devices carrying the ticket #2 fast/slow tier entities."""

    async def test_three_devices_with_correct_identity(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        dev_reg = dr.async_get(hass)

        battery = dev_reg.async_get_device_by_identifier(
            (DOMAIN, f"{entry.entry_id}_battery"), entry.entry_id
        )
        assert battery is not None
        assert battery.name == "Battery"
        assert battery.model == BATTERY_MODEL
        assert battery.manufacturer == "GoodWe"

        inverter = dev_reg.async_get_device_by_identifier(
            (DOMAIN, f"{entry.entry_id}_inverter"), entry.entry_id
        )
        assert inverter is not None
        assert inverter.name == "Inverter"
        assert inverter.model == INVERTER_MODEL
        assert inverter.manufacturer == "GoodWe"

        meter = dev_reg.async_get_device_by_identifier(
            (DOMAIN, f"{entry.entry_id}_meter"), entry.entry_id
        )
        assert meter is not None
        assert meter.name == "Meter"
        assert meter.manufacturer == "GoodWe"

    async def test_all_eight_entities_exist_on_expected_devices(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        ent_reg = er.async_get(hass)

        expected_devices = {
            SOC_ENTITY_ID: f"{entry.entry_id}_battery",
            BATTERY_POWER_ENTITY_ID: f"{entry.entry_id}_battery",
            BATTERY_CURRENT_ENTITY_ID: f"{entry.entry_id}_battery",
            BATTERY_MODE_ENTITY_ID: f"{entry.entry_id}_battery",
            PV_POWER_ENTITY_ID: f"{entry.entry_id}_inverter",
            INVERTER_POWER_ENTITY_ID: f"{entry.entry_id}_inverter",
            WORK_MODE_ENTITY_ID: f"{entry.entry_id}_inverter",
            GRID_EXCHANGE_ENTITY_ID: f"{entry.entry_id}_meter",
        }
        for entity_id, device_key in expected_devices.items():
            state = hass.states.get(entity_id)
            assert state is not None, f"missing entity {entity_id}"
            registry_entry = ent_reg.async_get(entity_id)
            assert registry_entry is not None
            assert registry_entry.device_id is not None
            device = dr.async_get(hass).async_get(registry_entry.device_id)
            assert device is not None
            assert any(
                ident == (DOMAIN, device_key) for ident in device.identifiers
            ), f"{entity_id} is not on device {device_key}"

        # No extra entities beyond the ticket-#2 eight plus the
        # ticket-#4 telemetry set (no duplicates).
        entry_entities = [
            e.entity_id
            for e in ent_reg.entities.values()
            if e.config_entry_id == entry.entry_id
        ]
        assert sorted(entry_entities) == sorted(ALL_ENTITY_IDS)

    async def test_soc_entity_stays_unique_after_retier(self, hass, dongle):
        """Re-tiering SOC to slow must not create a duplicate entity:
        the ticket-#1 unique_id is kept and exactly one SOC entity exists."""
        entry = await setup_entry(hass, dongle)
        ent_reg = er.async_get(hass)

        soc_registry = ent_reg.async_get(SOC_ENTITY_ID)
        assert soc_registry is not None
        assert soc_registry.unique_id == f"{entry.entry_id}-battery-soc"

        soc_entities = [
            e
            for e in ent_reg.entities.values()
            if e.config_entry_id == entry.entry_id
            and "state_of_charge" in e.entity_id
        ]
        assert len(soc_entities) == 1


class TestFastTierEntities:
    """Fast-tier values decode and flow to entities (~2 s tier)."""

    async def test_field_verified_values_reach_entities(self, hass, dongle):
        await setup_entry(hass, dongle)

        assert hass.states.get(BATTERY_POWER_ENTITY_ID).state == "-504"
        assert hass.states.get(BATTERY_POWER_ENTITY_ID).attributes[
            "unit_of_measurement"
        ] == "W"
        assert hass.states.get(BATTERY_CURRENT_ENTITY_ID).state == "-4.1"
        assert hass.states.get(BATTERY_CURRENT_ENTITY_ID).attributes[
            "unit_of_measurement"
        ] == "A"
        assert hass.states.get(BATTERY_MODE_ENTITY_ID).state == "charging"
        assert hass.states.get(PV_POWER_ENTITY_ID).state == "2435"
        assert hass.states.get(INVERTER_POWER_ENTITY_ID).state == "1496"
        assert hass.states.get(GRID_EXCHANGE_ENTITY_ID).state == "33"

    async def test_power_entities_use_power_device_class(self, hass, dongle):
        await setup_entry(hass, dongle)
        for entity_id in (
            BATTERY_POWER_ENTITY_ID,
            PV_POWER_ENTITY_ID,
            INVERTER_POWER_ENTITY_ID,
            GRID_EXCHANGE_ENTITY_ID,
        ):
            state = hass.states.get(entity_id)
            assert state.attributes["device_class"] == "power", entity_id

    async def test_current_entity_uses_current_device_class(self, hass, dongle):
        await setup_entry(hass, dongle)
        state = hass.states.get(BATTERY_CURRENT_ENTITY_ID)
        assert state.attributes["device_class"] == "current"

    async def test_grid_exchange_sign_documented_in_description(self, hass, dongle):
        """Ticket #2: the grid-exchange sign convention was confirmed
        2026-12-21 (positive = export, negative = import) — the entity
        description must document it and carry no PENDING flag."""
        await setup_entry(hass, dongle)
        # HA does not expose entity descriptions at runtime; the flag
        # lives in the strings.json translation.
        strings = json_loads_strings()
        grid = strings["entity"]["sensor"]["meter_grid_exchange"]
        desc = grid["description"].lower()
        assert "export" in desc and "import" in desc
        assert "pending" not in desc
        assert hass.states.get(GRID_EXCHANGE_ENTITY_ID) is not None

    async def test_battery_power_description_documents_sign(self, hass, dongle):
        """Battery power: negative = charge must be documented."""
        strings = json_loads_strings()
        desc = strings["entity"]["sensor"]["battery_power"]["description"].lower()
        assert "charge" in desc

    async def test_fast_entities_bind_to_fast_coordinator(self, hass, dongle):
        """The fast-tier entities' availability follows the fast tier."""
        entry = await setup_entry(hass, dongle)
        runtime = entry.runtime_data

        # Kill the fast tier only: remove the battery block registers so
        # its reads answer EXC2 while the slow tier keeps working.
        for addr in (35181, 35182, 35183, 35184):
            dongle.slave.registers.pop(addr, None)
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            await runtime.fast.async_refresh()
            await hass.async_block_till_done()

        assert runtime.fast.is_available is False
        assert hass.states.get(BATTERY_POWER_ENTITY_ID).state == "unavailable"
        # Slow tier unaffected.
        assert runtime.slow.is_available is True
        assert hass.states.get(SOC_ENTITY_ID).state == "49"


class TestSlowTierEntities:
    """Slow-tier entities: SOC (re-tiered) + work mode with enum label."""

    async def test_soc_and_work_mode_values(self, hass, dongle):
        await setup_entry(hass, dongle)
        assert hass.states.get(SOC_ENTITY_ID).state == "49"
        assert hass.states.get(SOC_ENTITY_ID).attributes["unit_of_measurement"] == "%"
        assert hass.states.get(SOC_ENTITY_ID).attributes["device_class"] == "battery"
        # Work mode: enum label per the confirmed map (1 = on-grid).
        assert hass.states.get(WORK_MODE_ENTITY_ID).state == "on-grid"

    async def test_work_mode_unknown_code_fallback_visible(self, hass, dongle):
        """An unmapped work-mode code must not crash the entity; the
        decode layer's unknown fallback shows the raw code."""
        entry = await setup_entry(hass, dongle)
        dongle.slave.registers[35187] = 42
        await entry.runtime_data.slow.async_refresh()
        await hass.async_block_till_done()
        state = hass.states.get(WORK_MODE_ENTITY_ID)
        assert state.state == "unknown (42)"

    async def test_slow_entities_bind_to_slow_coordinator(self, hass, dongle):
        """Slow-tier fail-safe makes only slow entities unavailable."""
        entry = await setup_entry(hass, dongle)
        runtime = entry.runtime_data

        dongle.slave.registers.pop(SOC_ADDRESS, None)  # SOC read -> EXC2
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            await runtime.slow.async_refresh()
            await hass.async_block_till_done()

        assert runtime.slow.is_available is False
        assert hass.states.get(SOC_ENTITY_ID).state == "unavailable"
        assert hass.states.get(WORK_MODE_ENTITY_ID).state == "unavailable"
        # Fast tier untouched.
        assert runtime.fast.is_available is True
        assert hass.states.get(BATTERY_POWER_ENTITY_ID).state == "-504"


def json_loads_strings():
    import json
    from pathlib import Path

    path = Path("custom_components/goodwe_eha/strings.json")
    return json.loads(path.read_text(encoding="utf-8"))