"""Platform tests for the ticket #34 PV energy sensors (35191/35193).

Seam: the sensor platform under PHACC (HA-level), the same seam ticket #2
established. Covers:
- Both entities exist on the Inverter device; unique_ids follow the
  {entry_id}-{role}-{key} convention.
- ENERGY device class, kWh unit, total_increasing state class.
- Field-probe seeds (2026-12-23) reach entity states: 2199.5 / 41.0 kWh.
- The day entity carries the midnight-reset caveat in its note attribute.
"""

from __future__ import annotations

from homeassistant.helpers import entity_registry as er

from .helpers import setup_entry

PV_ENERGY_ENTITIES: list[tuple[str, str]] = [
    ("sensor.inverter_pv_energy_total", "pv_energy_total"),
    ("sensor.inverter_pv_energy_day", "pv_energy_day"),
]


class TestPvEnergyEntities:
    """Existence, attributes, and values for the PV energy pair."""

    async def test_entities_exist_on_inverter_device(
        self, hass, dongle
    ):
        entry = await setup_entry(hass, dongle)
        ent_reg = er.async_get(hass)
        for entity_id, key in PV_ENERGY_ENTITIES:
            entity = ent_reg.async_get(entity_id)
            assert entity is not None, entity_id
            assert entity.config_entry_id == entry.entry_id
            assert entity.unique_id == f"{entry.entry_id}-inverter-{key}"

    async def test_energy_class_unit_and_state_class(self, hass, dongle):
        await setup_entry(hass, dongle)
        for entity_id, _key in PV_ENERGY_ENTITIES:
            state = hass.states.get(entity_id)
            assert state is not None, entity_id
            attrs = state.attributes
            assert attrs["device_class"] == "energy", entity_id
            assert attrs["unit_of_measurement"] == "kWh", entity_id
            assert attrs["state_class"] == "total_increasing", entity_id

    async def test_field_probe_values_reach_entities(self, hass, dongle):
        await setup_entry(hass, dongle)
        total = hass.states.get("sensor.inverter_pv_energy_total")
        day = hass.states.get("sensor.inverter_pv_energy_day")
        assert float(total.state) == 2199.5
        assert float(day.state) == 41.0

    async def test_day_entity_documents_midnight_reset_caveat(
        self, hass, dongle
    ):
        await setup_entry(hass, dongle)
        day = hass.states.get("sensor.inverter_pv_energy_day")
        assert "midnight" in day.attributes.get("note", "").lower()

    async def test_register_attribute_provenance(self, hass, dongle):
        await setup_entry(hass, dongle)
        total = hass.states.get("sensor.inverter_pv_energy_total")
        day = hass.states.get("sensor.inverter_pv_energy_day")
        assert total.attributes["register"] == 35191
        assert day.attributes["register"] == 35193
