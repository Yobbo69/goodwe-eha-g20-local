"""Coordinator tests for the two-tier polling architecture (fake-slave level).

Covers ticket #2 (amended): the fast tier (~2 s) carries only
second-scale-changing values (battery power, PV power, grid exchange,
house load) read as exact-address FC03 batches; the slow tier (~10 s,
independently configurable) carries SOC, work mode, battery current/mode
and inverter power. Fail-safe applies per tier, and protocol errors never
close the shared TCP socket.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import pytest

from custom_components.goodwe_eha.const import (
    BATTERY_POWER_ADDRESS,
    BMS_BLOCK_ADDRESS,
    BMS_BLOCK_COUNT,
    DEFAULT_UNIT_ID,
    FAST_SCAN_INTERVAL,
    GRID_EXCHANGE_ADDRESS,
    LOAD_BLOCK_ADDRESS,
    LOAD_BLOCK_COUNT,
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


class TestFastTierCoordinator:
    """Fast tier (~2 s): power-flow values only, exact-address batches."""

    async def test_cadence_is_two_seconds(self, dongle, hass):
        coord = GoodWeFastCoordinator(hass, dongle.client(), config_entry=dongle.entry())
        try:
            assert coord.name == "goodwe_eha_fast"
            assert coord.update_interval == timedelta(seconds=FAST_SCAN_INTERVAL)
            assert FAST_SCAN_INTERVAL == 2
        finally:
            await coord.async_shutdown()

    async def test_reads_exact_address_batches_only(self, dongle, hass):
        """One cycle = four exact-address FC03 batches; no block walks."""
        coord = GoodWeFastCoordinator(hass, dongle.client(), config_entry=dongle.entry())
        try:
            await coord.async_config_entry_first_refresh()
            assert dongle.slave.received_requests == [
                (DEFAULT_UNIT_ID, BATTERY_POWER_ADDRESS, 2),  # 35182..35183
                (DEFAULT_UNIT_ID, GRID_EXCHANGE_ADDRESS, 2),  # 35139..35140
                (DEFAULT_UNIT_ID, PV_POWER_ADDRESS, 2),  # 35301..35302
                (DEFAULT_UNIT_ID, LOAD_BLOCK_ADDRESS, LOAD_BLOCK_COUNT),  # 35169..35170
            ]
        finally:
            await coord.async_shutdown()

    async def test_decodes_field_verified_values(self, dongle, hass):
        """Seeds decode end-to-end: battery power -504 W, PV 2435 W,
        grid +33 W, house load 891 W."""
        coord = GoodWeFastCoordinator(hass, dongle.client(), config_entry=dongle.entry())
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            assert data["battery_power"] == -504
            assert data["pv_power"] == 2435
            assert data["grid_exchange"] == 33
            # House load re-tiered onto the fast tier 2026-12-24.
            assert data["house_load"] == 891
        finally:
            await coord.async_shutdown()

    async def test_negative_int32_survives_full_path(self, dongle, hass):
        """A large negative battery power (-713 W) decodes end-to-end."""
        dongle.slave.registers[35182] = 0xFFFF
        dongle.slave.registers[35183] = 0xFD37
        coord = GoodWeFastCoordinator(hass, dongle.client(), config_entry=dongle.entry())
        try:
            await coord.async_config_entry_first_refresh()
            assert coord.data["battery_power"] == -713
        finally:
            await coord.async_shutdown()

    async def test_soc_and_work_mode_not_read_on_fast_tier(self, dongle, hass):
        """Amendment: SOC and work mode are NOT fast-tier values."""
        coord = GoodWeFastCoordinator(hass, dongle.client(), config_entry=dongle.entry())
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
        coord = GoodWeFastCoordinator(hass, dongle.client(), config_entry=dongle.entry())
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
        coord = GoodWeSlowCoordinator(hass, dongle.client(), config_entry=dongle.entry())
        try:
            assert coord.name == "goodwe_eha_slow"
            assert coord.update_interval == timedelta(seconds=SLOW_SCAN_INTERVAL)
            assert SLOW_SCAN_INTERVAL == 10
        finally:
            await coord.async_shutdown()

    async def test_interval_independently_configurable(self, dongle, hass):
        """The slow-tier interval is a constructor parameter."""
        coord = GoodWeSlowCoordinator(
            hass, dongle.client(), config_entry=dongle.entry(), scan_interval=15
        )
        try:
            assert coord.update_interval == timedelta(seconds=15)
        finally:
            await coord.async_shutdown()

    async def test_reads_soc_and_work_mode_exact_addresses(self, dongle, hass):
        """SOC rides the 37007..37008 BMS block (SOC + SOH); work mode stays 35187 x1."""
        coord = GoodWeSlowCoordinator(
            hass, dongle.client(), config_entry=dongle.entry()
        )
        try:
            await coord.async_config_entry_first_refresh()
            addrs = {
                (addr, count) for _unit, addr, count in dongle.slave.received_requests
            }
            assert (BMS_BLOCK_ADDRESS, BMS_BLOCK_COUNT) in addrs
            assert (WORK_MODE_ADDRESS, 1) in addrs
        finally:
            await coord.async_shutdown()

    async def test_decodes_soc_and_work_mode(self, dongle, hass):
        coord = GoodWeSlowCoordinator(hass, dongle.client(), config_entry=dongle.entry())
        try:
            await coord.async_config_entry_first_refresh()
            assert coord.data["soc"] == 49
            assert coord.data["work_mode"] == "on-grid"
        finally:
            await coord.async_shutdown()

    async def test_soc_range_validation_still_applies(self, dongle, hass):
        """The 0xFFFF sentinel on SOC still counts as a read failure."""
        coord = GoodWeSlowCoordinator(hass, dongle.client(), config_entry=dongle.entry())
        try:
            await coord.async_config_entry_first_refresh()
            dongle.slave.registers[SOC_ADDRESS] = 0xFFFF
            for _ in range(MAX_CONSECUTIVE_FAILURES):
                await coord.async_refresh()
            assert coord.is_available is False
            assert coord.serveable_data is None
        finally:
            await coord.async_shutdown()

    async def test_fail_safe_per_tier_independent_on_shared_client(
        self, dongle, hass, caplog
    ):
        """Slow-tier protocol errors do NOT close the shared socket or hurt fast tier."""
        shared = dongle.client()
        fast = GoodWeFastCoordinator(
            hass, shared, config_entry=dongle.entry(), owns_client=False
        )
        slow = GoodWeSlowCoordinator(
            hass, shared, config_entry=dongle.entry(), owns_client=False
        )
        try:
            await fast.async_config_entry_first_refresh()
            await slow.async_config_entry_first_refresh()
            assert shared.connected is True

            # Remove only a slow-tier register so its exact-address read answers EXC2.
            del dongle.slave.registers[WORK_MODE_ADDRESS]
            with caplog.at_level(
                logging.WARNING, logger="custom_components.goodwe_eha.coordinator"
            ):
                for _ in range(MAX_CONSECUTIVE_FAILURES):
                    await slow.async_refresh()

            assert slow.is_available is False
            assert slow.serveable_data is None
            assert "goodwe_eha_slow" in caplog.text
            # Shared socket MUST remain open on protocol errors.
            assert shared.connected is True

            # Refreshing fast tier after slow fails must succeed on the live socket.
            await fast.async_refresh()
            assert fast.is_available is True
            assert fast.serveable_data is not None
            assert fast.serveable_data["battery_power"] == -504
        finally:
            await fast.async_shutdown()
            await slow.async_shutdown()
            await shared.close()

    async def test_distinct_tier_names_in_warning_logs(self, dongle, hass, caplog):
        """Warning logs identify which tier failed."""
        shared = dongle.client()
        fast = GoodWeFastCoordinator(
            hass, shared, config_entry=dongle.entry(), owns_client=False
        )
        slow = GoodWeSlowCoordinator(
            hass, shared, config_entry=dongle.entry(), owns_client=False
        )
        try:
            await fast.async_config_entry_first_refresh()
            await slow.async_config_entry_first_refresh()
            dongle.slave.mode = "exc"
            with caplog.at_level(
                logging.WARNING, logger="custom_components.goodwe_eha.coordinator"
            ):
                await fast.async_refresh()
                await slow.async_refresh()
            assert "goodwe_eha_fast:" in caplog.text
            assert "goodwe_eha_slow:" in caplog.text
        finally:
            await fast.async_shutdown()
            await slow.async_shutdown()
            await shared.close()

    async def test_concurrent_polling_over_shared_client(self, dongle, hass):
        """Fast and slow refreshes serialize cleanly over one shared client lock."""
        shared = dongle.client()
        fast = GoodWeFastCoordinator(
            hass, shared, config_entry=dongle.entry(), owns_client=False
        )
        slow = GoodWeSlowCoordinator(
            hass, shared, config_entry=dongle.entry(), owns_client=False
        )
        try:
            await fast.async_config_entry_first_refresh()
            await slow.async_config_entry_first_refresh()
            await asyncio.gather(
                fast.async_refresh(),
                slow.async_refresh(),
                fast.async_refresh(),
                slow.async_refresh(),
            )
            assert fast.is_available is True
            assert slow.is_available is True
            assert fast.data["pv_power"] == 2435
            assert slow.data["soc"] == 49
        finally:
            await fast.async_shutdown()
            await slow.async_shutdown()
            await shared.close()