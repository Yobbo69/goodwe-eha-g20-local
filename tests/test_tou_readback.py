"""Ticket #16 — slow-tier read-back seam (fake-slave, HA-free coordinator).

The slow tier reads the FULL 8-group TOU slot table (47547 x48) plus the
two raw config registers (47606, 47616) every ~10 s cycle and decodes
them into the data dict. This seam catches read-plan drift and decode
regressions end-to-end through the fake slave seeded with the vault's
field-verified live values (groups 1-2 configured, 3-8 empty).

The exact-address read-plan assertion lives in
``test_slow_tier_telemetry.py`` (EXPECTED_READ_PLAN); here we assert the
decoded payloads.
"""

from __future__ import annotations

import pytest

from custom_components.goodwe_eha.const import (
    DEFAULT_UNIT_ID,
    MAX_GRID_CHARGE_POWER_ADDRESS,
    PARALLEL_STRONG_CHARGE_ADDRESS,
    TOU_SLOT_TABLE_ADDRESS,
    TOU_TABLE_READ_COUNT,
)
from custom_components.goodwe_eha.coordinator import (
    DATA_KEY_MAX_GRID_CHARGE_POWER_RAW,
    DATA_KEY_PARALLEL_STRONG_CHARGE_RAW,
    DATA_KEY_TOU_SLOTS,
    GoodWeSlowCoordinator,
)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable loading of the custom integration under test."""
    del enable_custom_integrations


async def _seeded_slow(dongle, hass) -> GoodWeSlowCoordinator:
    """Slow coordinator over the field-verified slave seed."""
    return GoodWeSlowCoordinator(
        hass, dongle.client(), config_entry=dongle.entry(), owns_client=True
    )


class TestSlowTierReadsFullTable:
    """The three ticket-#16 batches ride every slow-tier cycle."""

    async def test_read_plan_includes_table_and_raw_registers(self, dongle, hass):
        coord = await _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            assert (
                DEFAULT_UNIT_ID,
                TOU_SLOT_TABLE_ADDRESS,
                TOU_TABLE_READ_COUNT,
            ) in dongle.slave.received_requests
            assert (
                DEFAULT_UNIT_ID,
                MAX_GRID_CHARGE_POWER_ADDRESS,
                1,
            ) in dongle.slave.received_requests
            assert (
                DEFAULT_UNIT_ID,
                PARALLEL_STRONG_CHARGE_ADDRESS,
                1,
            ) in dongle.slave.received_requests
        finally:
            await coord.async_shutdown()


class TestSlotTableDecodes:
    """48 raw words -> 8 SlotGroups in the slow-tier data dict."""

    async def test_eight_groups_field_verified(self, dongle, hass):
        coord = await _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            groups = coord.data[DATA_KEY_TOU_SLOTS]
            assert len(groups) == 8
            assert [g.number for g in groups] == [1, 2, 3, 4, 5, 6, 7, 8]
            # Groups 1-2 configured (vault live values); 3-8 empty.
            assert [g.configured for g in groups] == [
                True, True, False, False, False, False, False, False
            ]
        finally:
            await coord.async_shutdown()

    async def test_group1_summary_state(self, dongle, hass):
        coord = await _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            g1 = coord.data[DATA_KEY_TOU_SLOTS][0]
            assert g1.start == "18:31"
            assert g1.end == "21:00"
            assert g1.days_label == "daily"
            assert g1.armed is True
            assert g1.direction == "discharge"
            assert g1.param1_pct == pytest.approx(85.0)
            assert g1.param2 == 40
            assert g1.months_mask == 0x1FFF
            assert g1.summary == "ON · 18:31–21:00 · daily · discharge 85% · floor 40%"
        finally:
            await coord.async_shutdown()

    async def test_group2_charge_direction(self, dongle, hass):
        coord = await _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            g2 = coord.data[DATA_KEY_TOU_SLOTS][1]
            assert g2.start == "11:01"
            assert g2.end == "15:59"
            assert g2.direction == "charge"
            assert g2.param1_pct == pytest.approx(-100.0)
            assert g2.param2 == 100
        finally:
            await coord.async_shutdown()

    async def test_slots_survive_a_second_refresh(self, dongle, hass):
        """Steady state: repeated cycles keep decoding identically."""
        coord = await _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            first = coord.data[DATA_KEY_TOU_SLOTS]
            await coord.async_refresh()
            second = coord.data[DATA_KEY_TOU_SLOTS]
            assert [g.registers for g in first] == [g.registers for g in second]
        finally:
            await coord.async_shutdown()


class TestRawConfigRegisters:
    """47606/47616 ride raw-only (ticket #16 kill criteria)."""

    async def test_raw_values_pass_through(self, dongle, hass):
        coord = await _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            assert coord.data[DATA_KEY_MAX_GRID_CHARGE_POWER_RAW] == 0
            assert coord.data[DATA_KEY_PARALLEL_STRONG_CHARGE_RAW] == 500
        finally:
            await coord.async_shutdown()

    async def test_raw_values_track_register_changes(self, dongle, hass):
        """Raw-only means NO scaling: a register change passes through 1:1."""
        dongle.slave.registers[PARALLEL_STRONG_CHARGE_ADDRESS] = 750
        coord = await _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            assert coord.data[DATA_KEY_PARALLEL_STRONG_CHARGE_RAW] == 750
        finally:
            await coord.async_shutdown()