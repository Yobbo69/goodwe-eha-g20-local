"""RED: HA-level platform tests for the ticket #4 slow-tier entities.

Seam: the sensor platform under PHACC (HA-level), the same seam ticket
#2 established. Covers the ticket's acceptance criteria at this level:

- Every new entity exists on the expected device (devices by role:
  Inverter carries PV strings/MPPT/per-phase/rated power/loads, Meter
  carries meter energy/power/V/I, Battery carries BMS detail).
- unique_ids follow the ticket #2 convention {entry_id}-{role}-{key}.
- Field-verified values reach the entity states with the right
  device classes / units; single-phase S/T entities exist and stay 0.
- Raw-only entities are plain integers with NO device class / unit and
  their descriptions carry the uncertainty note (strings.json).
- Meter energy-totals descriptions flag the not-accumulating anomaly.
- Slow-tier fail-safe makes only slow-tier entities unavailable.
"""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.goodwe_eha.const import (
    CONF_HOST,
    CONF_PORT,
    CONF_UNIT_ID,
    DEFAULT_UNIT_ID,
    DOMAIN,
    MAX_CONSECUTIVE_FAILURES,
)

# --- New entity ids (ticket #2 naming convention: sensor.{device}_{key}) --
# Each entry: (entity_id, role, unique_id key). The entity_id comes from
# the friendly name slug; the unique_id key comes from the sensor key —
# they differ only for battery_state_of_health (key "soh"), the
# intentional parallel of the ticket-#1 SOC exception.
NEW_ENTITIES: list[tuple[str, str, str]] = [
    # PV strings + MPPT powers.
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
    # Per-phase (single-phase install: R real, S/T stay 0).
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
    # RAW-ONLY.
    ("sensor.inverter_rated_power_raw", "inverter", "rated_power_raw"),
    (
        "sensor.inverter_load_backup_power_raw",
        "inverter",
        "load_backup_power_raw",
    ),
    (
        "sensor.inverter_load_total_power_raw",
        "inverter",
        "load_total_power_raw",
    ),
    # Meter detail.
    ("sensor.meter_energy_sell", "meter", "energy_sell"),
    ("sensor.meter_energy_buy", "meter", "energy_buy"),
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
    # BMS detail.
    ("sensor.battery_state_of_health", "battery", "soh"),
    (
        "sensor.battery_bms_max_charge_current_raw",
        "battery",
        "bms_max_charge_current_raw",
    ),
    (
        "sensor.battery_bms_max_discharge_current_raw",
        "battery",
        "bms_max_discharge_current_raw",
    ),
    (
        "sensor.battery_bms_rated_capacity_raw",
        "battery",
        "bms_rated_capacity_raw",
    ),
    ("sensor.battery_bms_power_raw", "battery", "bms_power_raw"),
]

ALL_NEW_ENTITY_IDS = sorted(eid for eid, _role, _key in NEW_ENTITIES)


@pytest.fixture
async def dongle():
    from .test_coordinator import Dongle

    d = Dongle()
    await d.start()
    yield d
    await d.close()


async def setup_entry(hass, dongle) -> MockConfigEntry:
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


def json_loads_strings():
    import json
    from pathlib import Path

    path = Path("custom_components/goodwe_eha/strings.json")
    return json.loads(path.read_text(encoding="utf-8"))


class TestNewEntityShape:
    """Every ticket #4 entity exists on the expected device."""

    async def test_new_entities_exist_on_expected_devices(self, hass, dongle):
        from homeassistant.helpers import device_registry as dr
        from homeassistant.helpers import entity_registry as er

        entry = await setup_entry(hass, dongle)
        ent_reg = er.async_get(hass)
        dev_reg = dr.async_get(hass)

        for entity_id, role, key in NEW_ENTITIES:
            state = hass.states.get(entity_id)
            assert state is not None, f"missing entity {entity_id}"
            registry_entry = ent_reg.async_get(entity_id)
            assert registry_entry is not None, f"not registered: {entity_id}"
            # unique_id follows the ticket #2 convention.
            assert registry_entry.unique_id == (
                f"{entry.entry_id}-{role}-{key}"
            ), entity_id
            device = dev_reg.async_get(registry_entry.device_id)
            assert device is not None
            assert any(
                ident == (DOMAIN, f"{entry.entry_id}_{role}")
                for ident in device.identifiers
            ), f"{entity_id} is not on the {role} device"

    async def test_total_entity_count_matches_convention(self, hass, dongle):
        """8 ticket-#2 entities + the new ones, no duplicates."""
        entry = await setup_entry(hass, dongle)
        from homeassistant.helpers import entity_registry as er

        ent_reg = er.async_get(hass)
        entry_entities = sorted(
            e.entity_id
            for e in ent_reg.entities.values()
            if e.config_entry_id == entry.entry_id
        )
        assert len(entry_entities) == 8 + len(ALL_NEW_ENTITY_IDS)
        assert len(set(entry_entities)) == len(entry_entities)


class TestNewEntityValues:
    """Field-verified seeds reach the entity states.

    Scaled values are compared numerically (HA's float formatting of
    the state string is a framework concern); raw-only integers and
    other exact integers are compared as strings.
    """

    async def test_pv_string_values(self, hass, dongle):
        await setup_entry(hass, dongle)
        assert float(
            hass.states.get("sensor.inverter_pv1_voltage").state
        ) == pytest.approx(89.6)
        assert float(
            hass.states.get("sensor.inverter_pv1_current").state
        ) == pytest.approx(4.3)
        assert float(
            hass.states.get("sensor.inverter_pv2_voltage").state
        ) == pytest.approx(343.8)
        assert float(
            hass.states.get("sensor.inverter_pv2_current").state
        ) == pytest.approx(4.7)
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
        assert float(
            hass.states.get("sensor.inverter_phase_r_voltage").state
        ) == pytest.approx(242.5)
        assert float(
            hass.states.get("sensor.inverter_phase_r_frequency").state
        ) == pytest.approx(49.97)
        # S/T entities exist and stay 0 on this single-phase install.
        for phase in ("s", "t"):
            for kind in ("voltage", "current", "frequency"):
                assert (
                    float(
                        hass.states.get(
                            f"sensor.inverter_phase_{phase}_{kind}"
                        ).state
                    )
                    == 0.0
                )
                assert (
                    int(
                        hass.states.get(
                            f"sensor.inverter_phase_{phase}_power"
                        ).state
                    )
                    == 0
                )

    async def test_meter_values(self, hass, dongle):
        await setup_entry(hass, dongle)
        assert hass.states.get("sensor.meter_power_total").state == "79"
        assert float(
            hass.states.get("sensor.meter_voltage_r").state
        ) == pytest.approx(244.0)
        assert float(
            hass.states.get("sensor.meter_current_r").state
        ) == pytest.approx(1.1)
        assert float(
            hass.states.get("sensor.meter_energy_sell").state
        ) == 0.0
        assert float(
            hass.states.get("sensor.meter_energy_buy").state
        ) == 0.0

    async def test_bms_values(self, hass, dongle):
        await setup_entry(hass, dongle)
        assert (
            hass.states.get("sensor.battery_state_of_health").state == "100"
        )
        assert (
            hass.states.get(
                "sensor.battery_bms_max_charge_current_raw"
            ).state
            == "471"
        )
        assert (
            hass.states.get(
                "sensor.battery_bms_max_discharge_current_raw"
            ).state
            == "489"
        )
        assert (
            hass.states.get(
                "sensor.battery_bms_rated_capacity_raw"
            ).state
            == "942"
        )
        # RAW-ONLY BMS power: official U32 reading of FFFFF996.
        assert (
            hass.states.get("sensor.battery_bms_power_raw").state
            == str(0xFFFF_F996)
        )

    async def test_device_classes_and_units(self, hass, dongle):
        await setup_entry(hass, dongle)
        cases = [
            ("sensor.inverter_pv1_voltage", "voltage", "V"),
            ("sensor.inverter_pv1_current", "current", "A"),
            ("sensor.inverter_mppt1_power", "power", "W"),
            ("sensor.inverter_phase_r_frequency", "frequency", "Hz"),
            ("sensor.meter_power_total", "power", "W"),
            ("sensor.meter_energy_sell", "energy", "kWh"),
            ("sensor.meter_voltage_r", "voltage", "V"),
            ("sensor.meter_current_r", "current", "A"),
        ]
        for entity_id, device_class, unit in cases:
            attrs = hass.states.get(entity_id).attributes
            assert attrs["device_class"] == device_class, entity_id
            assert attrs["unit_of_measurement"] == unit, entity_id

    async def test_raw_entities_have_no_device_class_or_unit(self, hass, dongle):
        """RAW-ONLY: plain integers — no device class, no unit."""
        await setup_entry(hass, dongle)
        for entity_id in (
            "sensor.inverter_rated_power_raw",
            "sensor.inverter_load_backup_power_raw",
            "sensor.inverter_load_total_power_raw",
            "sensor.battery_bms_max_charge_current_raw",
            "sensor.battery_bms_max_discharge_current_raw",
            "sensor.battery_bms_rated_capacity_raw",
            "sensor.battery_bms_power_raw",
        ):
            attrs = hass.states.get(entity_id).attributes
            assert "device_class" not in attrs, entity_id
            assert "unit_of_measurement" not in attrs, entity_id

    async def test_raw_values_are_raw_integers(self, hass, dongle):
        await setup_entry(hass, dongle)
        assert (
            hass.states.get("sensor.inverter_rated_power_raw").state == "16384"
        )
        assert (
            hass.states.get(
                "sensor.inverter_load_backup_power_raw"
            ).state
            == "891"
        )
        assert (
            hass.states.get("sensor.inverter_load_total_power_raw").state
            == "137"
        )


class TestRawOnlyDescriptions:
    """Raw-only descriptions carry the uncertainty note (strings.json)."""

    def test_raw_descriptions_document_uncertainty(self):
        strings = json_loads_strings()
        sensors = strings["entity"]["sensor"]
        for key in (
            "inverter_rated_power_raw",
            "inverter_load_backup_power_raw",
            "inverter_load_total_power_raw",
            "battery_bms_max_charge_current_raw",
            "battery_bms_max_discharge_current_raw",
            "battery_bms_rated_capacity_raw",
            "battery_bms_power_raw",
        ):
            desc = sensors[key]["description"].lower()
            assert "raw" in desc, key
            # The uncertainty itself must be documented, not just the
            # word "raw".
            assert any(
                word in desc
                for word in ("unconfirmed", "unresolved", "contradict", "implausible")
            ), key

    def test_energy_totals_flag_the_anomaly(self):
        """36015/36017 observed 0.0/0.0 and NOT accumulating — the
        description must flag the anomaly (ticket #4)."""
        strings = json_loads_strings()
        sensors = strings["entity"]["sensor"]
        for key in ("meter_energy_sell", "meter_energy_buy"):
            desc = sensors[key]["description"].lower()
            assert "anomaly" in desc or "not accumulating" in desc, key


class TestSlowTierFailSafeAtPlatformLevel:
    """Slow-tier fail-safe reaches the new entities; fast tier survives."""

    async def test_new_entities_unavailable_with_slow_tier(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        runtime = entry.runtime_data

        # Break the meter V/I block: the slow tier's reads now fail.
        for addr in range(36052, 36058):
            dongle.slave.registers.pop(addr, None)
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            await runtime.slow.async_refresh()
            await hass.async_block_till_done()

        assert runtime.slow.is_available is False
        assert (
            hass.states.get("sensor.meter_voltage_r").state == "unavailable"
        )
        assert (
            hass.states.get("sensor.inverter_pv1_voltage").state
            == "unavailable"
        )
        # Fast tier untouched.
        assert runtime.fast.is_available is True
        assert hass.states.get("sensor.battery_power").state == "-504"