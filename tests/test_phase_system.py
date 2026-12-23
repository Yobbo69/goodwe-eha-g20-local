"""Ticket #43 (T18): setup-time single/three-phase system selection.

Seam: the sensor platform under PHACC (HA-level) + the config flow.
A single-phase entry creates ZERO S/T phase entities (20 ids: 12
inverter + 8 meter); a three entry creates all 20; phase R is never
gated. Entries created before this change carry no phase_system key
and resolve to the default (three).
"""

from __future__ import annotations

import probatio
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from custom_components.goodwe_eha.const import (
    CONF_HOST,
    CONF_PHASE_SYSTEM,
    CONF_PORT,
    CONF_UNIT_ID,
    DEFAULT_PHASE_SYSTEM,
    DOMAIN,
    PHASE_SYSTEM_SINGLE,
    PHASE_SYSTEM_THREE,
)

from .helpers import setup_entry

# The 20 S/T entities a single-phase entry must NOT create.
SINGLE_PHASE_ENTITY_IDS = [
    # Inverter (12): V/I/freq/power + reactive + apparent, phases S and T.
    "sensor.inverter_phase_s_voltage",
    "sensor.inverter_phase_s_current",
    "sensor.inverter_phase_s_frequency",
    "sensor.inverter_phase_s_power",
    "sensor.inverter_phase_t_voltage",
    "sensor.inverter_phase_t_current",
    "sensor.inverter_phase_t_frequency",
    "sensor.inverter_phase_t_power",
    "sensor.inverter_phase_s_reactive_power",
    "sensor.inverter_phase_t_reactive_power",
    "sensor.inverter_phase_s_apparent_power",
    "sensor.inverter_phase_t_apparent_power",
    # Meter (8): power / voltage / current / power-factor, phases S and T.
    "sensor.meter_power_s",
    "sensor.meter_power_t",
    "sensor.meter_voltage_s",
    "sensor.meter_voltage_t",
    "sensor.meter_current_s",
    "sensor.meter_current_t",
    "sensor.meter_power_factor_s",
    "sensor.meter_power_factor_t",
]

# Phase R counterparts — always present, in both modes.
R_PHASE_ENTITY_IDS = [
    "sensor.inverter_phase_r_voltage",
    "sensor.inverter_phase_r_current",
    "sensor.inverter_phase_r_frequency",
    "sensor.inverter_phase_r_power",
    "sensor.inverter_phase_r_reactive_power",
    "sensor.inverter_phase_r_apparent_power",
    "sensor.meter_power_r",
    "sensor.meter_voltage_r",
    "sensor.meter_current_r",
    "sensor.meter_power_factor_r",
]


def _entry_entity_ids(hass, entry) -> set[str]:
    ent_reg = er.async_get(hass)
    return {
        e.entity_id
        for e in ent_reg.entities.values()
        if e.config_entry_id == entry.entry_id
    }


class TestSinglePhaseMode:
    """A single-phase entry creates zero S/T entities; R survives."""

    async def test_single_mode_creates_zero_st_entities(self, hass, dongle):
        entry = await setup_entry(hass, dongle, phase_system=PHASE_SYSTEM_SINGLE)
        entity_ids = _entry_entity_ids(hass, entry)
        for entity_id in SINGLE_PHASE_ENTITY_IDS:
            assert entity_id not in entity_ids, entity_id
            assert hass.states.get(entity_id) is None, entity_id

    async def test_single_mode_keeps_all_phase_r_entities(self, hass, dongle):
        entry = await setup_entry(hass, dongle, phase_system=PHASE_SYSTEM_SINGLE)
        entity_ids = _entry_entity_ids(hass, entry)
        for entity_id in R_PHASE_ENTITY_IDS:
            assert entity_id in entity_ids, entity_id

    async def test_single_mode_total_is_three_mode_minus_20(self, hass, dongle):
        three = await setup_entry(hass, dongle)
        three_count = len(_entry_entity_ids(hass, three))
        single = await setup_entry(hass, dongle, phase_system=PHASE_SYSTEM_SINGLE)
        single_count = len(_entry_entity_ids(hass, single))
        assert single_count == three_count - 20


class TestThreePhaseMode:
    """Three mode (explicit or defaulted) creates all 20 S/T entities."""

    async def test_explicit_three_mode_creates_all_st_entities(self, hass, dongle):
        entry = await setup_entry(hass, dongle, phase_system=PHASE_SYSTEM_THREE)
        entity_ids = _entry_entity_ids(hass, entry)
        for entity_id in SINGLE_PHASE_ENTITY_IDS:
            assert entity_id in entity_ids, entity_id

    async def test_entry_without_key_defaults_to_three(self, hass, dongle):
        """Pre-#43 entries carry no phase_system key: all entities exist."""
        entry = await setup_entry(hass, dongle)
        assert CONF_PHASE_SYSTEM not in entry.data
        entity_ids = _entry_entity_ids(hass, entry)
        for entity_id in SINGLE_PHASE_ENTITY_IDS:
            assert entity_id in entity_ids, entity_id


class TestConfigFlowAsksPhaseSystem:
    """The setup form asks single/three; the choice lands in entry data."""

    async def test_setup_form_defaults_to_three(self, hass):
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
        assert defaults[CONF_PHASE_SYSTEM] == DEFAULT_PHASE_SYSTEM == "three"

    async def test_setup_stores_the_chosen_phase_system(self, dongle, hass):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_HOST: dongle.host,
                CONF_PORT: dongle.port,
                CONF_UNIT_ID: 247,
                CONF_PHASE_SYSTEM: PHASE_SYSTEM_SINGLE,
            },
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["data"][CONF_PHASE_SYSTEM] == PHASE_SYSTEM_SINGLE

    async def test_setup_without_a_choice_stores_the_default(self, dongle, hass):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_HOST: dongle.host, CONF_PORT: dongle.port, CONF_UNIT_ID: 247},
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["data"][CONF_PHASE_SYSTEM] == DEFAULT_PHASE_SYSTEM

    async def test_reconfigure_can_flip_single_back_to_three(self, hass, dongle):
        """Reversibility: the toggle is not one-way."""
        entry = await setup_entry(hass, dongle, phase_system=PHASE_SYSTEM_SINGLE)
        assert "sensor.meter_power_s" not in _entry_entity_ids(hass, entry)

        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_HOST: dongle.host,
                CONF_PORT: dongle.port,
                CONF_UNIT_ID: 247,
                CONF_PHASE_SYSTEM: PHASE_SYSTEM_THREE,
            },
        )
        await hass.async_block_till_done()
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reconfigure_successful"
        assert entry.data[CONF_PHASE_SYSTEM] == PHASE_SYSTEM_THREE
        entity_ids = _entry_entity_ids(hass, entry)
        for entity_id in SINGLE_PHASE_ENTITY_IDS:
            assert entity_id in entity_ids, entity_id
