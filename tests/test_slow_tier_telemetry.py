"""Slow-tier read plan + decodes for the ticket #4 telemetry groups.

Seam: GoodWeSlowCoordinator against the fake dongle (fake-slave level),
the same seam ticket #2 established. Covers:

- All listed register groups exposed, decoded per the confirmed EMS map
  (official GoodWe "Modbus Protocol Hybrid" V1.2 PDF + voltrus.id
  transcription, CC BY 4.0; field-verified seeds 2026-12-21).
- Exact-address FC03 batches only (ADR-0002): fixed list of (address, count)
  pairs, no block walks, no FC04.
- Cadence unchanged (~10 s, independently configurable); fast tier untouched.
- Fail-safe extends to every new batch over a shared client without closing
  the socket on register-level protocol errors.
- Sentinel/anomaly guards: non-finite float32 (NaN), out-of-range BMS SOH,
  and unsigned U16 0xFFFF decoding cleanly as 6553.5.
"""

from __future__ import annotations

import pytest

from custom_components.goodwe_eha.const import (
    BATTERY_BLOCK_ADDRESS,
    BATTERY_BLOCK_COUNT,
    BATTERY_CAPACITY_CONFIG_ADDRESS,
    BATTERY_MIN_SOC_CONFIG_ADDRESS,
    BMS_BLOCK_ADDRESS,
    BMS_BLOCK_COUNT,
    BMS_SOH_ADDRESS,
    DEFAULT_UNIT_ID,
    EMS_FALLBACK_MODE_ADDRESS,
    EMS_MODE_A_ADDRESS,
    EXPORT_LIMIT_ENABLE_A_ADDRESS,
    EXPORT_LIMIT_ENABLE_B_ADDRESS,
    FAST_CHARGE_ENABLE_ADDRESS,
    INVERTER_POWER_ADDRESS,
    LOAD_BLOCK_ADDRESS,
    LOAD_BLOCK_COUNT,
    MAX_CONSECUTIVE_FAILURES,
    MAX_GRID_CHARGE_POWER_ADDRESS,
    METER_BLOCK_ADDRESS,
    METER_BLOCK_COUNT,
    METER_ENERGY_SELL_ADDRESS,
    METER_VI_BLOCK_ADDRESS,
    METER_VI_BLOCK_COUNT,
    PARALLEL_STRONG_CHARGE_ADDRESS,
    PER_PHASE_BLOCK_ADDRESS,
    PER_PHASE_BLOCK_COUNT,
    PV1_VOLTAGE_ADDRESS,
    PV_BLOCK_ADDRESS,
    PV_BLOCK_COUNT,
    PV_ENERGY_BLOCK_ADDRESS,
    PV_ENERGY_BLOCK_COUNT,
    PV_POWER_ADDRESS,
    RATED_POWER_ADDRESS,
    SLOW_SCAN_INTERVAL,
    TOU_MASTER_SWITCH_ADDRESS,
    TOU_SLOT_TABLE_ADDRESS,
    TOU_TABLE_READ_COUNT,
    WORK_MODE_ADDRESS,
    WORK_MODE_SETTING_ADDRESS,
)
from custom_components.goodwe_eha.coordinator import (
    DATA_KEY_BMS_MAX_CHARGE_CURRENT_RAW,
    DATA_KEY_BMS_MAX_DISCHARGE_CURRENT_RAW,
    DATA_KEY_BMS_POWER,
    DATA_KEY_BMS_RATED_CAPACITY_RAW,
    DATA_KEY_BMS_SOH,
    DATA_KEY_LOAD_BACKUP_POWER,
    DATA_KEY_LOAD_TOTAL_RAW,
    DATA_KEY_METER_CURRENT_R,
    DATA_KEY_METER_CURRENT_S,
    DATA_KEY_METER_CURRENT_T,
    DATA_KEY_METER_ENERGY_BUY,
    DATA_KEY_METER_ENERGY_SELL,
    DATA_KEY_METER_POWER_R,
    DATA_KEY_METER_POWER_S,
    DATA_KEY_METER_POWER_T,
    DATA_KEY_METER_POWER_TOTAL,
    DATA_KEY_METER_VOLTAGE_R,
    DATA_KEY_METER_VOLTAGE_S,
    DATA_KEY_METER_VOLTAGE_T,
    DATA_KEY_MPPT1_POWER,
    DATA_KEY_MPPT2_POWER,
    DATA_KEY_MPPT3_POWER,
    DATA_KEY_MPPT4_POWER,
    DATA_KEY_PER_PHASE_CURRENT_R,
    DATA_KEY_PER_PHASE_CURRENT_S,
    DATA_KEY_PER_PHASE_CURRENT_T,
    DATA_KEY_PER_PHASE_FREQUENCY_R,
    DATA_KEY_PER_PHASE_FREQUENCY_S,
    DATA_KEY_PER_PHASE_FREQUENCY_T,
    DATA_KEY_PER_PHASE_POWER_R,
    DATA_KEY_PER_PHASE_POWER_S,
    DATA_KEY_PER_PHASE_POWER_T,
    DATA_KEY_PER_PHASE_VOLTAGE_R,
    DATA_KEY_PER_PHASE_VOLTAGE_S,
    DATA_KEY_PER_PHASE_VOLTAGE_T,
    DATA_KEY_PV1_CURRENT,
    DATA_KEY_PV1_VOLTAGE,
    DATA_KEY_PV2_CURRENT,
    DATA_KEY_PV2_VOLTAGE,
    DATA_KEY_PV3_CURRENT,
    DATA_KEY_PV3_VOLTAGE,
    DATA_KEY_PV4_CURRENT,
    DATA_KEY_PV4_VOLTAGE,
    DATA_KEY_PV_ENERGY_DAY,
    DATA_KEY_PV_ENERGY_TOTAL,
    DATA_KEY_RATED_POWER_RAW,
    DATA_KEY_SOC,
    DATA_KEY_WORK_MODE,
    GoodWeFastCoordinator,
    GoodWeSlowCoordinator,
)

EXPECTED_READ_PLAN = [
    (DEFAULT_UNIT_ID, RATED_POWER_ADDRESS, 1),  # 35001 raw
    (DEFAULT_UNIT_ID, PV_BLOCK_ADDRESS, PV_BLOCK_COUNT),  # 35103 x16
    (DEFAULT_UNIT_ID, PV_ENERGY_BLOCK_ADDRESS, PV_ENERGY_BLOCK_COUNT),  # 35191 x4 (ticket #34)
    (DEFAULT_UNIT_ID, PER_PHASE_BLOCK_ADDRESS, PER_PHASE_BLOCK_COUNT),  # 35121 x15
    (DEFAULT_UNIT_ID, LOAD_BLOCK_ADDRESS, LOAD_BLOCK_COUNT),  # 35169 x4 raw
    (DEFAULT_UNIT_ID, WORK_MODE_ADDRESS, 1),  # 35187 unchanged
    (DEFAULT_UNIT_ID, METER_BLOCK_ADDRESS, METER_BLOCK_COUNT),  # 36015 x12
    (DEFAULT_UNIT_ID, METER_VI_BLOCK_ADDRESS, METER_VI_BLOCK_COUNT),  # 36052 x6
    (DEFAULT_UNIT_ID, BMS_BLOCK_ADDRESS, BMS_BLOCK_COUNT),  # 37004 x5
    (DEFAULT_UNIT_ID, 37076, 1),  # rated capacity raw
    (DEFAULT_UNIT_ID, 37080, 2),  # BMS power (S32 W, promoted 2026-12-22)
    # Ticket #5 config/status batches (read-only; exact addresses only).
    (DEFAULT_UNIT_ID, EMS_MODE_A_ADDRESS, 3),  # 42000 EMS mode A + setpoint A
    (DEFAULT_UNIT_ID, EXPORT_LIMIT_ENABLE_A_ADDRESS, 3),  # 42003 enable + limit A
    (DEFAULT_UNIT_ID, WORK_MODE_SETTING_ADDRESS, 1),  # 47000 work-mode setting
    (DEFAULT_UNIT_ID, EMS_FALLBACK_MODE_ADDRESS, 1),  # 47505 EMS fallback mode
    (DEFAULT_UNIT_ID, EXPORT_LIMIT_ENABLE_B_ADDRESS, 4),  # 47509..47512 export/EMS B
    (DEFAULT_UNIT_ID, FAST_CHARGE_ENABLE_ADDRESS, 2),  # 47545 enable + stop SOC
    (DEFAULT_UNIT_ID, TOU_MASTER_SWITCH_ADDRESS, 1),  # 47612 TOU master switch
    (DEFAULT_UNIT_ID, BATTERY_CAPACITY_CONFIG_ADDRESS, 1),  # 45350 raw-only
    (DEFAULT_UNIT_ID, BATTERY_MIN_SOC_CONFIG_ADDRESS, 1),  # 45356 min SOC
    # Ticket #16 read-back batches (unconditional; exact addresses only).
    (DEFAULT_UNIT_ID, TOU_SLOT_TABLE_ADDRESS, TOU_TABLE_READ_COUNT),  # 47547 x48 full TOU table
    (DEFAULT_UNIT_ID, MAX_GRID_CHARGE_POWER_ADDRESS, 1),  # 47606 RAW-only
    (DEFAULT_UNIT_ID, PARALLEL_STRONG_CHARGE_ADDRESS, 1),  # 47616 RAW-only
]

# Plausible non-zero overrides for R-phase current/power (no morning observation).
PLAUSIBLE_R_PHASE_OVERRIDES: dict[int, int] = {
    35122: 80,  # R phase current 8.0 A (x0.1)
    35124: 0x0000,  # R phase power 1945 W, high word
    35125: 0x0799,  # R phase power 1945 W, low word
}


def _seeded_slow(dongle, hass, client=None, *, owns_client=True) -> GoodWeSlowCoordinator:
    """Slow coordinator over a slave seeded with the ticket #4 fields."""
    dongle.slave.registers.update(PLAUSIBLE_R_PHASE_OVERRIDES)
    return GoodWeSlowCoordinator(
        hass,
        client if client is not None else dongle.client(),
        config_entry=dongle.entry(),
        owns_client=owns_client,
    )


class TestSlowTierReadPlan:
    """The extended slow tier reads exact-address batches only."""

    async def test_read_plan_is_exact_address_batches(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            assert dongle.slave.received_requests == EXPECTED_READ_PLAN
        finally:
            await coord.async_shutdown()

    async def test_cadence_unchanged_ten_seconds(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            assert coord.update_interval.total_seconds() == SLOW_SCAN_INTERVAL
            assert SLOW_SCAN_INTERVAL == 10
        finally:
            await coord.async_shutdown()

    async def test_fast_tier_read_plan_untouched(self, dongle, hass):
        """Ticket #4 does not touch the fast tier: same three batches."""
        coord = GoodWeFastCoordinator(
            hass, dongle.client(), config_entry=dongle.entry()
        )
        try:
            await coord.async_config_entry_first_refresh()
            assert dongle.slave.received_requests == [
                (DEFAULT_UNIT_ID, BATTERY_BLOCK_ADDRESS, BATTERY_BLOCK_COUNT),
                (DEFAULT_UNIT_ID, INVERTER_POWER_ADDRESS, 4),
                (DEFAULT_UNIT_ID, PV_POWER_ADDRESS, 2),
            ]
        finally:
            await coord.async_shutdown()


class TestSlowTierDecodes:
    """Field-verified seeds decode end-to-end through the slow tier."""

    async def test_pv_strings_and_mppt_powers(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            assert data[DATA_KEY_PV1_VOLTAGE] == pytest.approx(89.6)
            assert data[DATA_KEY_PV1_CURRENT] == pytest.approx(4.3)
            assert data[DATA_KEY_PV2_VOLTAGE] == pytest.approx(343.8)
            assert data[DATA_KEY_PV2_CURRENT] == pytest.approx(4.7)
            assert data[DATA_KEY_PV3_VOLTAGE] == pytest.approx(0.0)
            assert data[DATA_KEY_PV3_CURRENT] == pytest.approx(0.0)
            assert data[DATA_KEY_PV4_VOLTAGE] == pytest.approx(0.0)
            assert data[DATA_KEY_PV4_CURRENT] == pytest.approx(0.0)
            assert data[DATA_KEY_MPPT1_POWER] == 400
            assert data[DATA_KEY_MPPT2_POWER] == 1659
            assert data[DATA_KEY_MPPT3_POWER] == 543
            assert data[DATA_KEY_MPPT4_POWER] == 0
        finally:
            await coord.async_shutdown()

    async def test_pv_energy_totals(self, dongle, hass):
        """Ticket #34: 35191 x4 batch decodes E-Total + E-Day (U32 x0.1 kWh).

        Seeds are the 2026-12-23 field probe: raw 21995 -> 2199.5 kWh,
        raw 410 -> 41.0 kWh.
        """
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            assert data[DATA_KEY_PV_ENERGY_TOTAL] == pytest.approx(2199.5)
            assert data[DATA_KEY_PV_ENERGY_DAY] == pytest.approx(41.0)
        finally:
            await coord.async_shutdown()

    async def test_u16_sentinel_stays_positive(self, dongle, hass):
        """0xFFFF on a U16 scaled register decodes as 6553.5, not -0.1."""
        dongle.slave.registers[PV1_VOLTAGE_ADDRESS] = 0xFFFF
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            assert coord.data[DATA_KEY_PV1_VOLTAGE] == pytest.approx(6553.5)
        finally:
            await coord.async_shutdown()

    async def test_per_phase_values(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            assert data[DATA_KEY_PER_PHASE_VOLTAGE_R] == pytest.approx(242.5)
            assert data[DATA_KEY_PER_PHASE_CURRENT_R] == pytest.approx(8.0)
            assert data[DATA_KEY_PER_PHASE_FREQUENCY_R] == pytest.approx(49.97)
            assert data[DATA_KEY_PER_PHASE_POWER_R] == 1945
            assert data[DATA_KEY_PER_PHASE_VOLTAGE_S] == 0.0
            assert data[DATA_KEY_PER_PHASE_CURRENT_S] == 0.0
            assert data[DATA_KEY_PER_PHASE_FREQUENCY_S] == 0.0
            assert data[DATA_KEY_PER_PHASE_POWER_S] == 0
            assert data[DATA_KEY_PER_PHASE_VOLTAGE_T] == 0.0
            assert data[DATA_KEY_PER_PHASE_CURRENT_T] == 0.0
            assert data[DATA_KEY_PER_PHASE_FREQUENCY_T] == 0.0
            assert data[DATA_KEY_PER_PHASE_POWER_T] == 0
        finally:
            await coord.async_shutdown()

    async def test_load_powers(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            # Promoted 2026-12-22: 35169 decodes as scaled S32 W.
            assert data[DATA_KEY_LOAD_BACKUP_POWER] == 891
            assert data[DATA_KEY_LOAD_TOTAL_RAW] == 137
        finally:
            await coord.async_shutdown()

    async def test_rated_power_raw_only(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            assert coord.data[DATA_KEY_RATED_POWER_RAW] == 16384
        finally:
            await coord.async_shutdown()

    async def test_meter_detail(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            assert data[DATA_KEY_METER_ENERGY_SELL] == 0.0
            assert data[DATA_KEY_METER_ENERGY_BUY] == 0.0
            assert data[DATA_KEY_METER_POWER_TOTAL] == 79
            assert data[DATA_KEY_METER_POWER_R] == 0
            assert data[DATA_KEY_METER_POWER_S] == 0
            assert data[DATA_KEY_METER_POWER_T] == 0
            assert data[DATA_KEY_METER_VOLTAGE_R] == pytest.approx(244.0)
            assert data[DATA_KEY_METER_VOLTAGE_S] == pytest.approx(0.0)
            assert data[DATA_KEY_METER_VOLTAGE_T] == pytest.approx(0.0)
            assert data[DATA_KEY_METER_CURRENT_R] == pytest.approx(1.1)
            assert data[DATA_KEY_METER_CURRENT_S] == pytest.approx(0.0)
            assert data[DATA_KEY_METER_CURRENT_T] == pytest.approx(0.0)
        finally:
            await coord.async_shutdown()

    async def test_bms_detail(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            assert data[DATA_KEY_BMS_SOH] == 100
            assert data[DATA_KEY_BMS_MAX_CHARGE_CURRENT_RAW] == 471
            assert data[DATA_KEY_BMS_MAX_DISCHARGE_CURRENT_RAW] == 489
            assert data[DATA_KEY_BMS_RATED_CAPACITY_RAW] == 942
            # Promoted 2026-12-22: 37080 decodes S32 W (seed FFFFF996 = -1642)
            assert data[DATA_KEY_BMS_POWER] == -1642
        finally:
            await coord.async_shutdown()

    async def test_soc_and_work_mode_still_decode(self, dongle, hass):
        """The ticket #2 slow-tier values survive the read-plan change."""
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            assert coord.data[DATA_KEY_SOC] == 49
            assert coord.data[DATA_KEY_WORK_MODE] == "on-grid"
        finally:
            await coord.async_shutdown()


class TestSlowTierFailSafeExtended:
    """The per-tier fail-safe covers every new register group."""

    @pytest.mark.parametrize(
        "break_addr",
        [
            RATED_POWER_ADDRESS,
            PV_BLOCK_ADDRESS,
            PER_PHASE_BLOCK_ADDRESS,
            LOAD_BLOCK_ADDRESS,
            METER_BLOCK_ADDRESS,
            METER_VI_BLOCK_ADDRESS,
            BMS_BLOCK_ADDRESS,
            37076,
            37080,
        ],
    )
    async def test_any_group_failure_spends_budget(
        self, dongle, hass, break_addr
    ):
        """Removing one group's registers makes slow unavailable without
        closing the shared client or disturbing the fast tier."""
        shared = dongle.client()
        coord = _seeded_slow(dongle, hass, client=shared, owns_client=False)
        fast = GoodWeFastCoordinator(
            hass, shared, config_entry=dongle.entry(), owns_client=False
        )
        try:
            await coord.async_config_entry_first_refresh()
            await fast.async_config_entry_first_refresh()
            assert coord.is_available is True

            count = next(
                c for u, a, c in EXPECTED_READ_PLAN if a == break_addr
            )
            for addr in range(break_addr, break_addr + count):
                dongle.slave.registers.pop(addr, None)

            for _ in range(MAX_CONSECUTIVE_FAILURES):
                await coord.async_refresh()
            assert coord.is_available is False
            assert coord.serveable_data is None
            assert shared.connected is True

            await fast.async_refresh()
            assert fast.is_available is True
            assert fast.serveable_data is not None
        finally:
            await coord.async_shutdown()
            await fast.async_shutdown()
            await shared.close()

    async def test_non_finite_float32_trips_fail_safe(self, dongle, hass):
        """0xFFFF_FFFF (NaN) on meter energy totals trips slow fail-safe."""
        shared = dongle.client()
        coord = _seeded_slow(dongle, hass, client=shared, owns_client=False)
        try:
            await coord.async_config_entry_first_refresh()
            dongle.slave.registers[METER_ENERGY_SELL_ADDRESS] = 0xFFFF
            dongle.slave.registers[METER_ENERGY_SELL_ADDRESS + 1] = 0xFFFF
            for _ in range(MAX_CONSECUTIVE_FAILURES):
                await coord.async_refresh()
            assert coord.is_available is False
            assert coord.serveable_data is None
            assert shared.connected is True
        finally:
            await coord.async_shutdown()
            await shared.close()

    async def test_out_of_range_soh_trips_fail_safe(self, dongle, hass):
        """0xFFFF sentinel on BMS SOH trips slow fail-safe."""
        shared = dongle.client()
        coord = _seeded_slow(dongle, hass, client=shared, owns_client=False)
        try:
            await coord.async_config_entry_first_refresh()
            dongle.slave.registers[BMS_SOH_ADDRESS] = 0xFFFF
            for _ in range(MAX_CONSECUTIVE_FAILURES):
                await coord.async_refresh()
            assert coord.is_available is False
            assert coord.serveable_data is None
            assert shared.connected is True
        finally:
            await coord.async_shutdown()
            await shared.close()

    async def test_new_group_recovery_restores_availability(
        self, dongle, hass
    ):
        """After the budget is spent, a successful full read restores the
        slow tier and all new values flow again."""
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            dongle.slave.registers.pop(PV_BLOCK_ADDRESS + 5)
            for _ in range(MAX_CONSECUTIVE_FAILURES):
                await coord.async_refresh()
            assert coord.is_available is False

            dongle.slave.registers[PV_BLOCK_ADDRESS + 5] = 0
            await coord.async_refresh()
            assert coord.is_available is True
            assert coord.data[DATA_KEY_PV1_VOLTAGE] == pytest.approx(89.6)
        finally:
            await coord.async_shutdown()