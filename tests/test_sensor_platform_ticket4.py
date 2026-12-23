"""HA-level platform tests for the ticket #4 slow-tier entities.

Seam: the sensor platform under PHACC (HA-level), the same seam ticket
#2 established. Covers:
- Every new entity exists on the expected device (Inverter/Meter/Battery).
- unique_ids follow the ticket #2 convention {entry_id}-{role}-{key}.
- Field-verified values reach entity states with the right device classes
  and units; single-phase S/T entities exist and stay 0.
- Raw-only entities are plain integers with NO device class / unit, carry
  `raw_only=True`, and expose uncertainty notes in runtime attributes.
- The meter energy totals were retired 2026-12-23 (#33 amended scope)
  and replaced by DERIVED cumulative grid totals (grid_energy.py).
- Slow-tier fail-safe makes only slow-tier entities unavailable while
  leaving the shared client and fast tier healthy.
"""

from __future__ import annotations

import pytest
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.goodwe_eha.const import DOMAIN, MAX_CONSECUTIVE_FAILURES

from .helpers import setup_entry
from .test_tou_sensors import TOU_ENTITY_IDS

NEW_ENTITIES: list[tuple[str, str, str]] = [
    ("sensor.inverter_pv1_voltage", "inverter", "pv1_voltage"),
    ("sensor.inverter_pv1_current", "inverter", "pv1_current"),
    ("sensor.inverter_pv2_voltage", "inverter", "pv2_voltage"),
    ("sensor.inverter_pv2_current", "inverter", "pv2_current"),
    ("sensor.inverter_pv3_voltage", "inverter", "pv3_voltage"),
    ("sensor.inverter_pv3_current", "inverter", "pv3_current"),
    ("sensor.inverter_pv4_voltage", "inverter", "pv4_voltage"),
    ("sensor.inverter_pv4_current", "inverter", "pv4_current"),
    ("sensor.inverter_mppt1_power", "inverter", "mppt1_power"),
    ("sensor.inverter_mppt2_power", "inverter", "mppt2_power"),
    ("sensor.inverter_mppt3_power", "inverter", "mppt3_power"),
    ("sensor.inverter_mppt4_power", "inverter", "mppt4_power"),
    ("sensor.inverter_phase_r_voltage", "inverter", "phase_r_voltage"),
    ("sensor.inverter_phase_r_current", "inverter", "phase_r_current"),
    ("sensor.inverter_phase_r_frequency", "inverter", "phase_r_frequency"),
    ("sensor.inverter_phase_r_power", "inverter", "phase_r_power"),
    ("sensor.inverter_phase_s_voltage", "inverter", "phase_s_voltage"),
    ("sensor.inverter_phase_s_current", "inverter", "phase_s_current"),
    ("sensor.inverter_phase_s_frequency", "inverter", "phase_s_frequency"),
    ("sensor.inverter_phase_s_power", "inverter", "phase_s_power"),
    ("sensor.inverter_phase_t_voltage", "inverter", "phase_t_voltage"),
    ("sensor.inverter_phase_t_current", "inverter", "phase_t_current"),
    ("sensor.inverter_phase_t_frequency", "inverter", "phase_t_frequency"),
    ("sensor.inverter_phase_t_power", "inverter", "phase_t_power"),
    ("sensor.inverter_rated_power_raw", "inverter", "rated_power_raw"),
    ("sensor.inverter_load_backup_power", "inverter", "load_backup_power"),
    ("sensor.inverter_load_total_power_raw", "inverter", "load_total_power_raw"),
    ("sensor.meter_power_r", "meter", "power_r"),
    ("sensor.meter_power_s", "meter", "power_s"),
    ("sensor.meter_power_t", "meter", "power_t"),
    ("sensor.meter_power_total", "meter", "power_total"),
    ("sensor.meter_voltage_r", "meter", "voltage_r"),
    ("sensor.meter_voltage_s", "meter", "voltage_s"),
    ("sensor.meter_voltage_t", "meter", "voltage_t"),
    ("sensor.meter_current_r", "meter", "current_r"),
    ("sensor.meter_current_s", "meter", "current_s"),
    ("sensor.meter_current_t", "meter", "current_t"),
    ("sensor.battery_state_of_health", "battery", "soh"),
    ("sensor.battery_bms_max_charge_current_raw", "battery", "bms_max_charge_current_raw"),
    ("sensor.battery_bms_max_discharge_current_raw", "battery", "bms_max_discharge_current_raw"),
    ("sensor.battery_bms_rated_capacity_raw", "battery", "bms_rated_capacity_raw"),
    ("sensor.battery_bms_power", "battery", "bms_power"),
]

RAW_ENTITY_IDS = (
    "sensor.inverter_rated_power_raw",
    "sensor.inverter_load_total_power_raw",
    "sensor.battery_bms_max_charge_current_raw",
    "sensor.battery_bms_max_discharge_current_raw",
    "sensor.battery_bms_rated_capacity_raw",
)

ALL_NEW_ENTITY_IDS = sorted(eid for eid, _role, _key in NEW_ENTITIES)


class TestNewEntityShape:
    """Every ticket #4 entity exists on the expected device."""

    async def test_new_entities_exist_on_expected_devices(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        ent_reg = er.async_get(hass)
        dev_reg = dr.async_get(hass)

        for entity_id, role, key in NEW_ENTITIES:
            assert hass.states.get(entity_id) is not None, f"missing entity {entity_id}"
            registry_entry = ent_reg.async_get(entity_id)
            assert registry_entry is not None, f"not registered: {entity_id}"
            assert registry_entry.unique_id == f"{entry.entry_id}-{role}-{key}", entity_id
            device = dev_reg.async_get(registry_entry.device_id)
            assert device is not None
            assert any(
                ident == (DOMAIN, f"{entry.entry_id}_{role}")
                for ident in device.identifiers
            ), f"{entity_id} is not on the {role} device"

    async def test_total_entity_count_matches_convention(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        ent_reg = er.async_get(hass)
        entry_entities = sorted(
            e.entity_id
            for e in ent_reg.entities.values()
            if e.config_entry_id == entry.entry_id
        )
        # 8 original + 42 ticket #4 + 50 ticket #5 (15 config/status +
        # 35 undocumented diagnostic; see test_sensor_platform_ticket5)
        # + 4 ticket #16 (2 raw config + 2 configured TOU group summary
        # sensors; see test_tou_sensors) + 2 ticket #34 (PV energy
        # day/total; see test_pv_energy_platform) + 28 ticket #36
        # (expanded telemetry less the two entities retired 2026-12-23
        # under #33 amended scope) + 9 tickets #39/#40 (energy counters
        # + temperatures less day-sell/day-buy, retired under #33) + 2
        # ticket #33 amended scope (DERIVED grid export/import totals;
        # see test_grid_energy.py)
        assert len(entry_entities) == (
            8 + len(ALL_NEW_ENTITY_IDS) + 50 + len(TOU_ENTITY_IDS) + 2 + 28 + 9 + 2
        )
        assert len(set(entry_entities)) == len(entry_entities)


class TestNewEntityValues:
    """Field-verified seeds reach the entity states."""

    async def test_pv_string_values(self, hass, dongle):
        await setup_entry(hass, dongle)
        assert float(hass.states.get("sensor.inverter_pv1_voltage").state) == pytest.approx(89.6)
        assert float(hass.states.get("sensor.inverter_pv1_current").state) == pytest.approx(4.3)
        assert float(hass.states.get("sensor.inverter_pv2_voltage").state) == pytest.approx(343.8)
        assert float(hass.states.get("sensor.inverter_pv2_current").state) == pytest.approx(4.7)
        for eid in (
            "sensor.inverter_pv3_voltage",
            "sensor.inverter_pv3_current",
            "sensor.inverter_pv4_voltage",
            "sensor.inverter_pv4_current",
        ):
            assert float(hass.states.get(eid).state) == 0.0

    async def test_mppt_power_values(self, hass, dongle):
        await setup_entry(hass, dongle)
        assert hass.states.get("sensor.inverter_mppt1_power").state == "400"
        assert hass.states.get("sensor.inverter_mppt2_power").state == "1659"
        assert hass.states.get("sensor.inverter_mppt3_power").state == "543"
        assert hass.states.get("sensor.inverter_mppt4_power").state == "0"

    async def test_per_phase_values_and_single_phase_zeros(self, hass, dongle):
        await setup_entry(hass, dongle)
        assert float(hass.states.get("sensor.inverter_phase_r_voltage").state) == pytest.approx(242.5)
        assert float(hass.states.get("sensor.inverter_phase_r_frequency").state) == pytest.approx(49.97)
        for phase in ("s", "t"):
            for kind in ("voltage", "current", "frequency"):
                assert float(hass.states.get(f"sensor.inverter_phase_{phase}_{kind}").state) == 0.0
            assert int(hass.states.get(f"sensor.inverter_phase_{phase}_power").state) == 0

    async def test_meter_values(self, hass, dongle):
        await setup_entry(hass, dongle)
        assert hass.states.get("sensor.meter_power_total").state == "79"
        assert float(hass.states.get("sensor.meter_voltage_r").state) == pytest.approx(244.0)
        assert float(hass.states.get("sensor.meter_current_r").state) == pytest.approx(1.1)
        # 36015/36017 float totals retired 2026-12-23 (#33 amended scope).
        assert hass.states.get("sensor.meter_energy_sell") is None
        assert hass.states.get("sensor.meter_energy_buy") is None

    async def test_bms_values(self, hass, dongle):
        await setup_entry(hass, dongle)
        assert hass.states.get("sensor.battery_state_of_health").state == "100"
        assert hass.states.get("sensor.battery_bms_max_charge_current_raw").state == "471"
        assert hass.states.get("sensor.battery_bms_max_discharge_current_raw").state == "489"
        assert hass.states.get("sensor.battery_bms_rated_capacity_raw").state == "942"
        # Promoted 2026-12-22: 37080 decodes S32 W (fake seed FFFFF996 = -1642)
        assert hass.states.get("sensor.battery_bms_power").state == "-1642"

    async def test_device_classes_and_units(self, hass, dongle):
        await setup_entry(hass, dongle)
        cases = [
            ("sensor.inverter_pv1_voltage", "voltage", "V"),
            ("sensor.inverter_pv1_current", "current", "A"),
            ("sensor.inverter_mppt1_power", "power", "W"),
            ("sensor.inverter_load_backup_power", "power", "W"),
            ("sensor.battery_bms_power", "power", "W"),
            ("sensor.inverter_phase_r_frequency", "frequency", "Hz"),
            ("sensor.meter_power_total", "power", "W"),
            ("sensor.meter_grid_export_total", "energy", "kWh"),
            ("sensor.meter_grid_import_total", "energy", "kWh"),
            ("sensor.meter_voltage_r", "voltage", "V"),
            ("sensor.meter_current_r", "current", "A"),
        ]
        for entity_id, device_class, unit in cases:
            attrs = hass.states.get(entity_id).attributes
            assert attrs["device_class"] == device_class, entity_id
            assert attrs["unit_of_measurement"] == unit, entity_id

    async def test_derived_grid_totals_are_energy_entities(self, hass, dongle):
        """#33 amended scope: the DERIVED grid totals carry the energy
        device class, kWh, and a total_increasing state class (the
        source power 35139 is field-verified, unlike the retired
        register-backed totals which withheld state_class).
        """
        await setup_entry(hass, dongle)
        for entity_id in ("sensor.meter_grid_export_total", "sensor.meter_grid_import_total"):
            attrs = hass.states.get(entity_id).attributes
            assert attrs["device_class"] == "energy", entity_id
            assert attrs["unit_of_measurement"] == "kWh", entity_id
            assert attrs["state_class"] == "total_increasing", entity_id
            assert "register" not in attrs, entity_id

    async def test_raw_entities_have_no_device_class_or_unit(self, hass, dongle):
        await setup_entry(hass, dongle)
        for entity_id in RAW_ENTITY_IDS:
            attrs = hass.states.get(entity_id).attributes
            assert "device_class" not in attrs, entity_id
            assert "unit_of_measurement" not in attrs, entity_id
            assert attrs.get("raw_only") is True, entity_id

    async def test_raw_values_are_raw_integers(self, hass, dongle):
        await setup_entry(hass, dongle)
        assert hass.states.get("sensor.inverter_rated_power_raw").state == "16384"
        assert hass.states.get("sensor.inverter_load_total_power_raw").state == "137"

    async def test_promoted_entities_are_scaled_measurements(self, hass, dongle):
        """2026-12-22 promotions: backup load + BMS power are scaled W."""
        await setup_entry(hass, dongle)
        for entity_id, expected in (
            ("sensor.inverter_load_backup_power", "891"),
            ("sensor.battery_bms_power", "-1642"),
        ):
            attrs = hass.states.get(entity_id).attributes
            assert hass.states.get(entity_id).state == expected, entity_id
            assert attrs["device_class"] == "power", entity_id
            assert attrs["unit_of_measurement"] == "W", entity_id
            assert attrs["state_class"] == "measurement", entity_id
            assert "raw_only" not in attrs, entity_id


class TestRawOnlyAndAnomalyAttributes:
    """Raw-only uncertainty and energy anomaly notes live in runtime attributes."""

    async def test_raw_attributes_document_uncertainty(self, hass, dongle):
        await setup_entry(hass, dongle)
        for entity_id in RAW_ENTITY_IDS:
            attrs = hass.states.get(entity_id).attributes
            assert attrs["raw_only"] is True, entity_id
            note = attrs["note"].lower()
            assert "raw" in note, entity_id
            assert any(
                word in note
                for word in ("unconfirmed", "unresolved", "contradict", "implausible")
            ), entity_id

    async def test_derived_grid_totals_document_their_provenance(self, hass, dongle):
        await setup_entry(hass, dongle)
        for entity_id in ("sensor.meter_grid_export_total", "sensor.meter_grid_import_total"):
            note = hass.states.get(entity_id).attributes["note"].lower()
            assert "derived" in note, entity_id
            assert "35139" in note, entity_id


class TestSlowTierFailSafeAtPlatformLevel:
    """Slow-tier fail-safe reaches the new entities; fast tier survives."""

    async def test_new_entities_unavailable_with_slow_tier(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        runtime = entry.runtime_data

        for addr in range(36052, 36058):
            dongle.slave.registers.pop(addr, None)
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            await runtime.slow.async_refresh()
            await hass.async_block_till_done()

        assert runtime.slow.is_available is False
        assert hass.states.get("sensor.meter_voltage_r").state == "unavailable"
        assert hass.states.get("sensor.inverter_pv1_voltage").state == "unavailable"
        assert runtime.client.connected is True
        await runtime.fast.async_refresh()
        await hass.async_block_till_done()
        assert runtime.fast.is_available is True
        assert hass.states.get("sensor.battery_power").state == "-504"