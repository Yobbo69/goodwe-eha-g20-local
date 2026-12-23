"""HA-level platform tests for the ticket #5 entities.

Seam: the sensor platform under PHACC (HA-level), the same seam ticket
#2/#4 established. Covers:
- The 15 read-only config/status sensors exist on the expected devices
  (Inverter/Battery) with the {entry_id}-{role}-{key} unique ids, and
  field-observed seeds reach entity states with enum labels / units.
- The 45350 capacity-config sensor is raw-only (suspect mislabel).
- The 35 undocumented diagnostic entities are registered in the
  DIAGNOSTIC category, DISABLED BY DEFAULT (no state until enabled),
  marked undocumented in name + note attribute, and read raw U16.
- Enabling a diagnostic entity reveals its raw value (registry reload).
- Read-only guarantee: the config entry owns SENSOR-platform entities
  only — no switch/select/number entity exists anywhere in v1.
- Tier isolation: an exhausted diagnostic-tier budget never touches the
  config/status entities (slow tier) or the shared client.
"""

from __future__ import annotations

from homeassistant.const import EntityCategory
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.goodwe_eha.const import (
    DIAGNOSTIC_ADDRESSES,
    DOMAIN,
    MAX_CONSECUTIVE_FAILURES,
)

from .helpers import json_loads_strings, setup_entry
from .test_sensor_platform_ticket4 import ALL_NEW_ENTITY_IDS
from .test_tou_sensors import TOU_ENTITY_IDS

# (entity_id, role, key) for the 15 ticket #5 config/status sensors.
CONFIG_ENTITIES: list[tuple[str, str, str]] = [
    ("sensor.inverter_ems_mode_a", "inverter", "ems_mode_a"),
    ("sensor.inverter_ems_power_set_a", "inverter", "ems_power_set_a"),
    ("sensor.inverter_export_limit_enable_a", "inverter", "export_limit_enable_a"),
    ("sensor.inverter_export_limit_a", "inverter", "export_limit_a"),
    ("sensor.inverter_work_mode_setting", "inverter", "work_mode_setting"),
    ("sensor.inverter_ems_fallback_mode", "inverter", "ems_fallback_mode"),
    ("sensor.inverter_export_limit_enable_b", "inverter", "export_limit_enable_b"),
    ("sensor.inverter_export_limit_b", "inverter", "export_limit_b"),
    ("sensor.inverter_ems_mode_b", "inverter", "ems_mode_b"),
    ("sensor.inverter_ems_power_set_b", "inverter", "ems_power_set_b"),
    ("sensor.inverter_fast_charge_enable", "inverter", "fast_charge_enable"),
    ("sensor.inverter_fast_charge_stop_soc", "inverter", "fast_charge_stop_soc"),
    ("sensor.inverter_tou_master_switch", "inverter", "tou_master_switch"),
    ("sensor.battery_capacity_config_raw", "battery", "capacity_config_raw"),
    ("sensor.battery_min_soc_config", "battery", "min_soc_config"),
]

CONFIG_ENTITY_IDS = [eid for eid, _role, _key in CONFIG_ENTITIES]

# (entity_id, role, key) for the 35 undocumented diagnostic entities.
DIAGNOSTIC_ENTITIES: list[tuple[str, str, str]] = [
    (
        f"sensor.inverter_diagnostic_{addr}_undocumented",
        "inverter",
        f"diag_{addr}",
    )
    for addr in DIAGNOSTIC_ADDRESSES
]

DIAGNOSTIC_ENTITY_IDS = [eid for eid, _role, _key in DIAGNOSTIC_ENTITIES]

ALL_TICKET5_ENTITY_IDS = sorted(CONFIG_ENTITY_IDS + DIAGNOSTIC_ENTITY_IDS)


class TestConfigEntities:
    """The 15 read-only config/status sensors on Inverter + Battery."""

    async def test_config_entities_exist_on_expected_devices(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        ent_reg = er.async_get(hass)
        dev_reg = dr.async_get(hass)

        for entity_id, role, key in CONFIG_ENTITIES:
            assert hass.states.get(entity_id) is not None, f"missing entity {entity_id}"
            registry_entry = ent_reg.async_get(entity_id)
            assert registry_entry is not None, f"not registered: {entity_id}"
            assert registry_entry.unique_id == f"{entry.entry_id}-{role}-{key}"
            assert registry_entry.disabled_by is None, entity_id
            device = dev_reg.async_get(registry_entry.device_id)
            assert device is not None
            assert any(
                ident == (DOMAIN, f"{entry.entry_id}_{role}")
                for ident in device.identifiers
            ), f"{entity_id} is not on the {role} device"

    async def test_config_values_decode_with_enum_labels(self, hass, dongle):
        """Field-observed seeds (fake_slave) reach entity states."""
        await setup_entry(hass, dongle)
        expected = {
            "sensor.inverter_ems_mode_a": "Auto (self-use)",
            "sensor.inverter_ems_power_set_a": "0",
            "sensor.inverter_export_limit_enable_a": "Enabled",
            "sensor.inverter_export_limit_a": "6000",
            "sensor.inverter_work_mode_setting": "General (self-use)",
            "sensor.inverter_ems_fallback_mode": "Keep last mode",
            "sensor.inverter_export_limit_enable_b": "Enabled",
            "sensor.inverter_export_limit_b": "6000",
            "sensor.inverter_ems_mode_b": "Auto (self-use)",
            "sensor.inverter_ems_power_set_b": "0",
            "sensor.inverter_fast_charge_enable": "Disabled",
            "sensor.inverter_fast_charge_stop_soc": "100",
            "sensor.inverter_tou_master_switch": "On",
            "sensor.battery_capacity_config_raw": "942",
            "sensor.battery_min_soc_config": "5",
        }
        for entity_id, state in expected.items():
            assert hass.states.get(entity_id).state == state, entity_id

    async def test_config_units_and_device_classes(self, hass, dongle):
        await setup_entry(hass, dongle)
        cases = [
            ("sensor.inverter_ems_power_set_a", "power", "W"),
            ("sensor.inverter_export_limit_a", "power", "W"),
            ("sensor.inverter_ems_power_set_b", "power", "W"),
            ("sensor.inverter_export_limit_b", "power", "W"),
            ("sensor.inverter_fast_charge_stop_soc", None, "%"),
            ("sensor.battery_min_soc_config", None, "%"),
        ]
        for entity_id, device_class, unit in cases:
            attrs = hass.states.get(entity_id).attributes
            assert attrs.get("device_class") == device_class, entity_id
            assert attrs.get("unit_of_measurement") == unit, entity_id

    async def test_capacity_config_is_raw_only(self, hass, dongle):
        """45350 ships raw: suspect mislabel ('Ah' absurd, drifted 942->9420)."""
        await setup_entry(hass, dongle)
        attrs = hass.states.get("sensor.battery_capacity_config_raw").attributes
        assert attrs.get("raw_only") is True
        assert "device_class" not in attrs
        assert "unit_of_measurement" not in attrs
        note = attrs["note"].lower()
        assert "raw" in note
        assert any(
            word in note for word in ("unresolved", "mislabel", "contradict", "implausible")
        )

    async def test_config_entities_bind_to_slow_coordinator(self, hass, dongle):
        """Config entities go unavailable with the slow tier, not the diag tier."""
        entry = await setup_entry(hass, dongle)
        runtime = entry.runtime_data

        # Enable one diagnostic entity while everything is healthy.
        ent_reg = er.async_get(hass)
        ent_reg.async_update_entity(
            "sensor.inverter_diagnostic_48920_undocumented", disabled_by=None
        )
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        runtime = entry.runtime_data  # fresh coordinators after reload
        diag_entity = "sensor.inverter_diagnostic_48920_undocumented"
        assert hass.states.get(diag_entity).state == "860"

        # Exhaust the slow tier: config entities go unavailable ...
        dongle.slave.registers.pop(35187, None)  # work-mode status batch
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            await runtime.slow.async_refresh()
            await hass.async_block_till_done()

        assert runtime.slow.is_available is False
        for entity_id in (
            "sensor.inverter_ems_mode_a",
            "sensor.inverter_tou_master_switch",
        ):
            assert hass.states.get(entity_id).state == "unavailable", entity_id
        # ... while the diagnostic tier keeps serving and the socket lives.
        assert runtime.diagnostic.is_available is True
        assert hass.states.get(diag_entity).state == "860"
        assert runtime.client.connected is True

    async def test_read_only_guarantee_no_writable_platforms(self, hass, dongle):
        """v1 ships read-only: the entry owns sensor entities ONLY."""
        entry = await setup_entry(hass, dongle)
        ent_reg = er.async_get(hass)
        # Entity-id prefixes mirror the entity domain: a switch/select/
        # number entity would show up as "switch."/"select."/"number.".
        domains = {
            e.entity_id.split(".", 1)[0]
            for e in ent_reg.entities.values()
            if e.config_entry_id == entry.entry_id
        }
        assert domains == {"sensor"}
        # And the integration registers the sensor platform only.
        from homeassistant.const import Platform

        from custom_components.goodwe_eha import PLATFORMS

        assert PLATFORMS == [Platform.SENSOR]


class TestDiagnosticEntities:
    """The 35 undocumented registers: diagnostic category, off by default."""

    async def test_diagnostic_entities_registered_disabled_by_default(
        self, hass, dongle
    ):
        entry = await setup_entry(hass, dongle)
        ent_reg = er.async_get(hass)

        assert len(DIAGNOSTIC_ENTITY_IDS) == 35
        for entity_id in DIAGNOSTIC_ENTITY_IDS:
            registry_entry = ent_reg.async_get(entity_id)
            assert registry_entry is not None, f"not registered: {entity_id}"
            assert (
                registry_entry.disabled_by == er.RegistryEntryDisabler.INTEGRATION
            ), entity_id
            assert (
                registry_entry.entity_category == EntityCategory.DIAGNOSTIC
            ), entity_id
            # Disabled entities carry no state at all.
            assert hass.states.get(entity_id) is None, entity_id

    async def test_diagnostic_entities_on_inverter_device(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        ent_reg = er.async_get(hass)
        dev_reg = dr.async_get(hass)

        device_ids = set()
        for entity_id in DIAGNOSTIC_ENTITY_IDS:
            registry_entry = ent_reg.async_get(entity_id)
            device_ids.add(registry_entry.device_id)
        assert len(device_ids) == 1
        device = dev_reg.async_get(device_ids.pop())
        assert any(
            ident == (DOMAIN, f"{entry.entry_id}_inverter")
            for ident in device.identifiers
        )

    async def test_names_and_notes_mark_undocumented(self, hass, dongle):
        """Names come from strings.json (translation_key) — check there."""
        entry = await setup_entry(hass, dongle)
        ent_reg = er.async_get(hass)
        strings = json_loads_strings()
        for addr in DIAGNOSTIC_ADDRESSES:
            entity_id = f"sensor.inverter_diagnostic_{addr}_undocumented"
            registry_entry = ent_reg.async_get(entity_id)
            assert registry_entry.translation_key == f"inverter_diag_{addr}"
            name = strings["entity"]["sensor"][f"inverter_diag_{addr}"]["name"]
            assert "undocumented" in name.lower()
            assert str(addr) in name

    async def test_enabling_reveals_raw_value_and_provenance(self, hass, dongle):
        """Disabled diagnostic tier does zero setup reads; enabling triggers reload refresh."""
        entry = await setup_entry(hass, dongle)
        diag_set = set(DIAGNOSTIC_ADDRESSES)
        assert not any(
            addr in diag_set for _unit, addr, _count in dongle.slave.received_requests
        )

        ent_reg = er.async_get(hass)
        entity_id = "sensor.inverter_diagnostic_48920_undocumented"
        ent_reg.async_update_entity(entity_id, disabled_by=None)
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

        assert any(
            addr in diag_set for _unit, addr, _count in dongle.slave.received_requests
        )
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == "860"  # fake-slave seed sample
        assert state.attributes["register"] == 48920
        note = state.attributes["note"].lower()
        assert "undocumented" in note
        assert "scale" in note  # raw-only rule: no scale guessed

    async def test_diagnostic_outage_isolated_from_config_entities(
        self, hass, dongle
    ):
        """An exhausted diagnostic budget never blanks the config sensors."""
        entry = await setup_entry(hass, dongle)
        runtime = entry.runtime_data

        # Break the 48920..48925 run.
        for addr in range(48920, 48926):
            dongle.slave.registers.pop(addr, None)
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            await runtime.diagnostic.async_refresh()
            await hass.async_block_till_done()

        assert runtime.diagnostic.is_available is False
        assert runtime.slow.is_available is True
        assert runtime.fast.is_available is True
        assert runtime.client.connected is True
        # Config/status entities keep serving their last good values.
        assert hass.states.get("sensor.inverter_ems_mode_a").state == "Auto (self-use)"
        assert hass.states.get("sensor.battery_min_soc_config").state == "5"


class TestTicket5EntityShapeTotals:
    """The full entity set: 8 original + 42 #4 + 50 #5 + 4 #16 + 2 #34
    + 28 #36 + 9 #39/#40 + 2 #33-amended derived grid totals."""

    async def test_total_entity_count(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        ent_reg = er.async_get(hass)
        entry_entities = sorted(
            e.entity_id
            for e in ent_reg.entities.values()
            if e.config_entry_id == entry.entry_id
        )
        # + 4 ticket #16: 2 raw config (47606/47616) + 2 configured TOU
        # group summary sensors (see test_tou_sensors).
        # + 28 ticket #36: expanded read-only telemetry (less two
        # entities retired 2026-12-23 under #33 amended scope).
        # + 9 tickets #39/#40: energy-counter family + temperatures
        # (less day-sell/day-buy, retired under #33).
        # + 2 ticket #33 amended scope: DERIVED grid export/import totals.
        assert len(entry_entities) == (
            8 + len(ALL_NEW_ENTITY_IDS) + 50 + len(TOU_ENTITY_IDS) + 2 + 28 + 9 + 2
        )
        assert len(set(entry_entities)) == len(entry_entities)
