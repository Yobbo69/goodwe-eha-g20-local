"""Sensor platform + two-tier entity shape (HA-level, PHACC), backed by the
fake Modbus TCP dongle.

Covers ticket #2 (amended) acceptance criteria at the HA level:
- Three devices (Inverter, Battery, Meter) with Battery/Meter linked via
  the Inverter (`via_device`).
- Fast entities bind to the fast coordinator (~2 s), slow entities to the
  slow coordinator (~10 s); each tier's fail-safe makes only that tier's
  entities unavailable without closing the shared socket on protocol errors.
- Sign conventions are exposed in runtime `note` attributes (excluded from
  recorder), while `strings.json` contains no invalid entity `description` keys.
"""

from __future__ import annotations

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.goodwe_eha.const import (
    DOMAIN,
    MAX_CONSECUTIVE_FAILURES,
    SOC_ADDRESS,
)
from custom_components.goodwe_eha.sensor import GoodWeSensorEntity

from .helpers import BATTERY_MODEL, INVERTER_MODEL, json_loads_strings, setup_entry
from .test_sensor_platform_ticket4 import ALL_NEW_ENTITY_IDS
from .test_sensor_platform_ticket5 import CONFIG_ENTITY_IDS
from .test_tou_sensors import TOU_ENTITY_IDS

# Entity ids established by the ticket #2 naming convention.
SOC_ENTITY_ID = "sensor.battery_state_of_charge"
BATTERY_POWER_ENTITY_ID = "sensor.battery_power"
BATTERY_CURRENT_ENTITY_ID = "sensor.battery_current"
BATTERY_MODE_ENTITY_ID = "sensor.battery_mode"
PV_POWER_ENTITY_ID = "sensor.inverter_pv_power"
INVERTER_POWER_ENTITY_ID = "sensor.inverter_power"
WORK_MODE_ENTITY_ID = "sensor.inverter_work_mode"
GRID_EXCHANGE_ENTITY_ID = "sensor.meter_grid_exchange"

# Full set for the three-phase (default) mode. Single-mode coverage
# (three minus the 20 S/T phase ids) lives in tests/test_phase_system.py
# (SINGLE_PHASE_ENTITY_IDS / R_PHASE_ENTITY_IDS).
ALL_ENTITY_IDS = [
    # Ticket #39 (T16) energy-counter family + Ticket #40 (T17) temps
    # (probe 2026-12-23)
    "sensor.inverter_load_energy_total",
    "sensor.inverter_load_energy_day",
    "sensor.inverter_air_temperature",
    "sensor.inverter_module_temperature",
    "sensor.inverter_heatsink_temperature",
    "sensor.battery_charge_energy_total",
    "sensor.battery_charge_energy_day",
    "sensor.battery_discharge_energy_total",
    "sensor.battery_discharge_energy_day",
    # Ticket #33 amended scope (2026-12-23): day-sell/day-buy retired
    # (wrong vs the GoodWe app); derived cumulative totals added.
    "sensor.meter_grid_export_total",
    "sensor.meter_grid_import_total",
    # Ticket #49 (2026-12-26): midnight-reset daily counterparts.
    "sensor.meter_grid_export_today",
    "sensor.meter_grid_import_today",
    # Ticket #36 (T15): expanded read-only telemetry (probe 2026-12-23)
    "sensor.inverter_max_pv_power",
    "sensor.inverter_ac_reactive_power",
    "sensor.inverter_ac_apparent_power",
    "sensor.inverter_hour_total",
    "sensor.inverter_mppt1_current",
    "sensor.inverter_mppt2_current",
    "sensor.inverter_mppt3_current",
    "sensor.inverter_mppt4_current",
    "sensor.inverter_phase_r_reactive_power",
    "sensor.inverter_phase_s_reactive_power",
    "sensor.inverter_phase_t_reactive_power",
    "sensor.inverter_phase_r_apparent_power",
    "sensor.inverter_phase_s_apparent_power",
    "sensor.inverter_phase_t_apparent_power",
    "sensor.inverter_warning_code",
    "sensor.battery_voltage",
    "sensor.meter_power_factor_r",
    "sensor.meter_power_factor_s",
    "sensor.meter_power_factor_t",
    "sensor.meter_power_factor_total",
    "sensor.meter_frequency",
    "sensor.meter_total_reactive_power",
    "sensor.meter_total_apparent_power",
    # Ticket #34: PV energy counters (35191/35193)
    "sensor.inverter_pv_energy_total",
    "sensor.inverter_pv_energy_day",
    SOC_ENTITY_ID,
    BATTERY_POWER_ENTITY_ID,
    BATTERY_CURRENT_ENTITY_ID,
    BATTERY_MODE_ENTITY_ID,
    PV_POWER_ENTITY_ID,
    INVERTER_POWER_ENTITY_ID,
    WORK_MODE_ENTITY_ID,
    GRID_EXCHANGE_ENTITY_ID,
    *ALL_NEW_ENTITY_IDS,
    *CONFIG_ENTITY_IDS,
    *TOU_ENTITY_IDS,
]


class TestDeviceAndEntityShape:
    """Three devices carrying the ticket #2/#4 fast/slow tier entities."""

    async def test_three_devices_with_correct_identity_and_via_device(
        self, hass, dongle, caplog
    ):
        entry = await setup_entry(hass, dongle)
        dev_reg = dr.async_get(hass)

        assert not any(
            "deprecated `via_device`" in rec.message for rec in caplog.records
        )

        inverter = dev_reg.async_get_device_by_identifier(
            (DOMAIN, f"{entry.entry_id}_inverter"), entry.entry_id
        )
        assert inverter is not None
        assert inverter.name == "Inverter"
        assert inverter.model == INVERTER_MODEL
        assert inverter.manufacturer == "GoodWe"

        battery = dev_reg.async_get_device_by_identifier(
            (DOMAIN, f"{entry.entry_id}_battery"), entry.entry_id
        )
        assert battery is not None
        assert battery.name == "Battery"
        assert battery.model == BATTERY_MODEL
        assert battery.manufacturer == "GoodWe"
        assert battery.via_device_id == inverter.id

        meter = dev_reg.async_get_device_by_identifier(
            (DOMAIN, f"{entry.entry_id}_meter"), entry.entry_id
        )
        assert meter is not None
        assert meter.name == "Meter"
        assert meter.manufacturer == "GoodWe"
        assert meter.via_device_id == inverter.id

    async def test_all_entities_exist_on_expected_devices(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        ent_reg = er.async_get(hass)
        dev_reg = dr.async_get(hass)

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
            assert hass.states.get(entity_id) is not None, f"missing entity {entity_id}"
            registry_entry = ent_reg.async_get(entity_id)
            assert registry_entry is not None
            device = dev_reg.async_get(registry_entry.device_id)
            assert device is not None
            assert any(
                ident == (DOMAIN, device_key) for ident in device.identifiers
            ), f"{entity_id} is not on device {device_key}"

        entry_entities = [
            e.entity_id
            for e in ent_reg.entities.values()
            if e.config_entry_id == entry.entry_id
        ]
        assert sorted(entry_entities) == sorted(ALL_ENTITY_IDS)

    async def test_soc_entity_stays_unique_after_retier(self, hass, dongle):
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

    def test_provenance_attributes_are_unrecorded(self):
        assert {"register", "raw_only", "note"} <= GoodWeSensorEntity._unrecorded_attributes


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

    async def test_grid_exchange_sign_documented_in_attributes(self, hass, dongle):
        await setup_entry(hass, dongle)
        attrs = hass.states.get(GRID_EXCHANGE_ENTITY_ID).attributes
        note = attrs["note"].lower()
        assert attrs["register"] == 35139
        assert "export" in note and "import" in note
        assert "pending" not in note

    async def test_battery_power_documents_sign_in_attributes(self, hass, dongle):
        await setup_entry(hass, dongle)
        attrs = hass.states.get(BATTERY_POWER_ENTITY_ID).attributes
        assert attrs["register"] == 35182
        assert "charge" in attrs["note"].lower() or "charging" in attrs["note"].lower()

    def test_strings_have_no_entity_description_keys(self):
        strings = json_loads_strings()
        for key, body in strings["entity"]["sensor"].items():
            assert "description" not in body, f"invalid description key on {key}"

    async def test_fast_entities_bind_to_fast_coordinator(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        runtime = entry.runtime_data

        for addr in (35181, 35182, 35183, 35184):
            dongle.slave.registers.pop(addr, None)
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            await runtime.fast.async_refresh()
            await hass.async_block_till_done()

        assert runtime.fast.is_available is False
        assert hass.states.get(BATTERY_POWER_ENTITY_ID).state == "unavailable"
        assert runtime.client.connected is True
        await runtime.slow.async_refresh()
        await hass.async_block_till_done()
        assert runtime.slow.is_available is True
        assert hass.states.get(SOC_ENTITY_ID).state == "49"


class TestSlowTierEntities:
    """Slow-tier entities: SOC (re-tiered) + work mode with enum label."""

    async def test_soc_and_work_mode_values(self, hass, dongle):
        await setup_entry(hass, dongle)
        assert hass.states.get(SOC_ENTITY_ID).state == "49"
        assert hass.states.get(SOC_ENTITY_ID).attributes["unit_of_measurement"] == "%"
        assert hass.states.get(SOC_ENTITY_ID).attributes["device_class"] == "battery"
        assert hass.states.get(WORK_MODE_ENTITY_ID).state == "on-grid"

    async def test_work_mode_unknown_code_fallback_visible(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        dongle.slave.registers[35187] = 42
        await entry.runtime_data.slow.async_refresh()
        await hass.async_block_till_done()
        state = hass.states.get(WORK_MODE_ENTITY_ID)
        assert state.state == "unknown (42)"

    async def test_slow_entities_bind_to_slow_coordinator(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        runtime = entry.runtime_data

        dongle.slave.registers.pop(SOC_ADDRESS, None)
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            await runtime.slow.async_refresh()
            await hass.async_block_till_done()

        assert runtime.slow.is_available is False
        assert hass.states.get(SOC_ENTITY_ID).state == "unavailable"
        assert hass.states.get(WORK_MODE_ENTITY_ID).state == "unavailable"
        assert runtime.client.connected is True
        await runtime.fast.async_refresh()
        await hass.async_block_till_done()
        assert runtime.fast.is_available is True
        assert hass.states.get(BATTERY_POWER_ENTITY_ID).state == "-504"