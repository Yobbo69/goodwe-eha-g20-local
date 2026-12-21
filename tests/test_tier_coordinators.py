"""Coordinator tests for the two-tier polling architecture (fake-slave level).

Covers ticket #2 (amended): the fast tier (~2 s) carries only
second-scale-changing values (battery power/current/mode, PV power,
inverter power, grid exchange) read as exact-address FC03 batches; the
slow tier (~10 s, independently configurable) carries SOC (re-tiered from
fast per the amendment) and work mode. Fail-safe applies per tier.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.config_entries import ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.goodwe_eha.const import (
    BATTERY_BLOCK_ADDRESS,
    BATTERY_BLOCK_COUNT,
    CONF_HOST,
    CONF_PORT,
    CONF_UNIT_ID,
    DEFAULT_UNIT_ID,
    DOMAIN,
    FAST_SCAN_INTERVAL,
    INVERTER_POWER_ADDRESS,
    MAX_CONSECUTIVE_FAILURES,
    PV_POWER_ADDRESS,
    SLOW_SCAN_INTERVAL,
    SOC_ADDRESS,
    WORK_MODE_ADDRESS,
)
from custom_components.goodwe_eha.coordinator import (
    GoodWeFastCoordinator,
    GoodWeSlowCoordinator,
)

from .test_coordinator import Dongle


@pytest.fixture
async def dongle():
    d = Dongle()
    await d.start()
    yield d
    await d.close()


def _entry(dongle) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: dongle.host,
            CONF_PORT: dongle.port,
            CONF_UNIT_ID: DEFAULT_UNIT_ID,
        },
        state=ConfigEntryState.SETUP_IN_PROGRESS,
    )


class TestFastTierCoordinator:
    """Fast tier (~2 s): power-flow values only, exact-address batches."""

    async def test_cadence_is_two_seconds(self, dongle, hass):
        coord = GoodWeFastCoordinator(hass, dongle.client(), config_entry=_entry(dongle))
        try:
            assert coord.update_interval == timedelta(seconds=FAST_SCAN_INTERVAL)
            assert FAST_SCAN_INTERVAL == 2
        finally:
            await coord.async_shutdown()

    async def test_reads_exact_address_batches_only(self, dongle, hass):
        """One cycle = three exact-address FC03 batches; no block walks."""
        coord = GoodWeFastCoordinator(hass, dongle.client(), config_entry=_entry(dongle))
        try:
            await coord.async_config_entry_first_refresh()
            assert dongle.slave.received_requests == [
                (DEFAULT_UNIT_ID, BATTERY_BLOCK_ADDRESS, BATTERY_BLOCK_COUNT),
                (DEFAULT_UNIT_ID, INVERTER_POWER_ADDRESS, 4),  # 35137..35140
                (DEFAULT_UNIT_ID, PV_POWER_ADDRESS, 2),  # 35301..35302
            ]
        finally:
            await coord.async_shutdown()

    async def test_decodes_field_verified_values(self, dongle, hass):
        """Seeds decode end-to-end: power -504 W, current -4.1 A, mode
        charging, PV 2435 W, inverter 1496 W, grid +33 W."""
        coord = GoodWeFastCoordinator(hass, dongle.client(), config_entry=_entry(dongle))
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            assert data["battery_power"] == -504
            assert data["battery_current"] == pytest.approx(-4.1)
            assert data["battery_mode"] == "charging"
            assert data["pv_power"] == 2435
            assert data["inverter_power"] == 1496
            assert data["grid_exchange"] == 33
        finally:
            await coord.async_shutdown()

    async def test_negative_int32_survives_full_path(self, dongle, hass):
        """A large negative battery power (-713 W) decodes end-to-end."""
        dongle.slave.registers[35182] = 0xFFFF
        dongle.slave.registers[35183] = 0xFD37
        coord = GoodWeFastCoordinator(hass, dongle.client(), config_entry=_entry(dongle))
        try:
            await coord.async_config_entry_first_refresh()
            assert coord.data["battery_power"] == -713
        finally:
            await coord.async_shutdown()

    async def test_soc_and_work_mode_not_read_on_fast_tier(self, dongle, hass):
        """Amendment: SOC and work mode are NOT fast-tier values."""
        coord = GoodWeFastCoordinator(hass, dongle.client(), config_entry=_entry(dongle))
        try:
            await coord.async_config_entry_first_refresh()
            addrs = {addr for _unit, addr, _count in dongle.slave.received_requests}
            assert SOC_ADDRESS not in addrs
            assert WORK_MODE_ADDRESS not in addrs
            assert "soc" not in coord.data
            assert "work_mode" not in coord.data
        finally:
            await coord.async_shutdown()

    async def test_fail_safe_per_tier(self, dongle, hass):
        """3 consecutive failures -> fast tier unavailable, never stale."""
        coord = GoodWeFastCoordinator(hass, dongle.client(), config_entry=_entry(dongle))
        try:
            await coord.async_config_entry_first_refresh()
            assert coord.is_available is True
            dongle.slave.mode = "silent"
            for _ in range(MAX_CONSECUTIVE_FAILURES):
                await coord.async_refresh()
            assert coord.is_available is False
            assert coord.serveable_data is None
        finally:
            await coord.async_shutdown()


class TestSlowTierCoordinator:
    """Slow tier (~10 s): SOC + work mode, independently configurable."""

    async def test_cadence_is_ten_seconds(self, dongle, hass):
        coord = GoodWeSlowCoordinator(hass, dongle.client(), config_entry=_entry(dongle))
        try:
            assert coord.update_interval == timedelta(seconds=SLOW_SCAN_INTERVAL)
            assert SLOW_SCAN_INTERVAL == 10
        finally:
            await coord.async_shutdown()

    async def test_interval_independently_configurable(self, dongle, hass):
        """The slow-tier interval is a constructor parameter, not coupled
        to the fast tier (ticket: 'independently configurable')."""
        coord = GoodWeSlowCoordinator(
            hass, dongle.client(), config_entry=_entry(dongle), scan_interval=15
        )
        try:
            assert coord.update_interval == timedelta(seconds=15)
        finally:
            await coord.async_shutdown()

    async def test_reads_soc_and_work_mode_exact_addresses(self, dongle, hass):
        """SOC + work mode keep their exact-address reads inside the
        extended ticket #4 read plan: SOC rides the 37004..37008 BMS
        block, work mode stays a 35187 single read."""
        from custom_components.goodwe_eha.const import BMS_BLOCK_ADDRESS

        coord = GoodWeSlowCoordinator(
            hass, dongle.client(), config_entry=_entry(dongle)
        )
        try:
            await coord.async_config_entry_first_refresh()
            addrs = {
                (addr, count) for _unit, addr, count in
                dongle.slave.received_requests
            }
            assert (BMS_BLOCK_ADDRESS, 5) in addrs  # 37004..37008 (SOC +3)
            assert (WORK_MODE_ADDRESS, 1) in addrs
        finally:
            await coord.async_shutdown()

    async def test_decodes_soc_and_work_mode(self, dongle, hass):
        coord = GoodWeSlowCoordinator(hass, dongle.client(), config_entry=_entry(dongle))
        try:
            await coord.async_config_entry_first_refresh()
            assert coord.data["soc"] == 49
            assert coord.data["work_mode"] == "on-grid"
        finally:
            await coord.async_shutdown()

    async def test_soc_range_validation_still_applies(self, dongle, hass):
        """The 0xFFFF sentinel on SOC still counts as a read failure."""
        coord = GoodWeSlowCoordinator(hass, dongle.client(), config_entry=_entry(dongle))
        try:
            await coord.async_config_entry_first_refresh()
            dongle.slave.registers[SOC_ADDRESS] = 0xFFFF
            for _ in range(MAX_CONSECUTIVE_FAILURES):
                await coord.async_refresh()
            assert coord.is_available is False
            assert coord.serveable_data is None
        finally:
            await coord.async_shutdown()

    async def test_fail_safe_per_tier_independent(self, dongle, hass):
        """Slow-tier failures do not drag the fast tier down: each tier
        keeps its own failure budget and serveable data."""
        fast = GoodWeFastCoordinator(hass, dongle.client(), config_entry=_entry(dongle))
        slow = GoodWeSlowCoordinator(hass, dongle.client(), config_entry=_entry(dongle))
        try:
            await fast.async_config_entry_first_refresh()
            await slow.async_config_entry_first_refresh()

            # Make only the slow tier's reads fail: remove the work-mode
            # register so its exact-address read answers EXC2.
            del dongle.slave.registers[WORK_MODE_ADDRESS]
            for _ in range(MAX_CONSECUTIVE_FAILURES):
                await slow.async_refresh()
            assert slow.is_available is False
            assert slow.serveable_data is None
            # Fast tier untouched: still available with serveable data.
            assert fast.is_available is True
            assert fast.serveable_data is not None
        finally:
            await fast.async_shutdown()
            await slow.async_shutdown()