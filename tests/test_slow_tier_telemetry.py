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
    AC_APPARENT_POWER_ADDRESS,
    AC_REACTIVE_POWER_ADDRESS,
    BATTERY1_VOLTAGE_ADDRESS,
    BATTERY_BLOCK_ADDRESS,
    BATTERY_BLOCK_COUNT,
    BATTERY_CURRENT_ADDRESS,
    BATTERY_MODE_ADDRESS,
    BATTERY_POWER_ADDRESS,
    GRID_EXCHANGE_ADDRESS,
    BATTERY_MIN_SOC_CONFIG_ADDRESS,
    BMS_BLOCK_ADDRESS,
    BMS_BLOCK_COUNT,
    BMS_SOH_ADDRESS,
    DEFAULT_UNIT_ID,
    EMS_FALLBACK_MODE_ADDRESS,
    EMS_MODE_A_ADDRESS,
    ENERGY_COUNTER_BLOCK_ADDRESS,
    ENERGY_COUNTER_BLOCK_COUNT,
    EXPORT_LIMIT_ENABLE_A_ADDRESS,
    EXPORT_LIMIT_ENABLE_B_ADDRESS,
    FAST_CHARGE_ENABLE_ADDRESS,
    INVERTER_AIR_TEMPERATURE_ADDRESS,
    INVERTER_POWER_ADDRESS,
    INVERTER_TEMP_BLOCK_ADDRESS,
    INVERTER_TEMP_BLOCK_COUNT,
    LOAD_BLOCK_ADDRESS,
    LOAD_BLOCK_COUNT,
    MAX_CONSECUTIVE_FAILURES,
    MAX_GRID_CHARGE_POWER_ADDRESS,
    MAX_PV_POWER_ADDRESS,
    METER_BLOCK_ADDRESS,
    METER_BLOCK_COUNT,
    METER_FREQUENCY_ADDRESS,
    METER_POWER_FACTOR_BLOCK_ADDRESS,
    METER_TOTAL_APPARENT_ADDRESS,
    METER_TOTAL_REACTIVE_ADDRESS,
    METER_VI_BLOCK_ADDRESS,
    METER_VI_BLOCK_COUNT,
    MPPT_CURRENT_BLOCK_ADDRESS,
    PARALLEL_STRONG_CHARGE_ADDRESS,
    PER_PHASE_BLOCK_ADDRESS,
    PER_PHASE_BLOCK_COUNT,
    PHASE_VAR_BLOCK_ADDRESS,
    PV1_VOLTAGE_ADDRESS,
    PV_BLOCK_ADDRESS,
    PV_BLOCK_COUNT,
    PV_ENERGY_BLOCK_ADDRESS,
    PV_ENERGY_BLOCK_COUNT,
    PV_POWER_ADDRESS,
    SLOW_SCAN_INTERVAL,
    TOU_MASTER_SWITCH_ADDRESS,
    TOU_SLOT_TABLE_ADDRESS,
    TOU_TABLE_READ_COUNT,
    WARNING_CODE_ADDRESS,
    WORK_MODE_ADDRESS,
    WORK_MODE_SETTING_ADDRESS,
)
from custom_components.goodwe_eha.coordinator import (
    DATA_KEY_AC_APPARENT_POWER,
    DATA_KEY_AC_REACTIVE_POWER,
    DATA_KEY_BATTERY1_VOLTAGE,
    DATA_KEY_BATTERY_CURRENT,
    DATA_KEY_BATTERY_MODE,
    DATA_KEY_BATTERY_CHARGE_ENERGY_DAY,
    DATA_KEY_BATTERY_CHARGE_ENERGY_TOTAL,
    DATA_KEY_BATTERY_DISCHARGE_ENERGY_DAY,
    DATA_KEY_BATTERY_DISCHARGE_ENERGY_TOTAL,
    DATA_KEY_BMS_POWER,
    DATA_KEY_BMS_SOH,
    DATA_KEY_HOUR_TOTAL,
    DATA_KEY_INVERTER_AIR_TEMPERATURE,
    DATA_KEY_INVERTER_APPARENT_POWER_R,
    DATA_KEY_INVERTER_APPARENT_POWER_S,
    DATA_KEY_INVERTER_APPARENT_POWER_T,
    DATA_KEY_INVERTER_HEATSINK_TEMPERATURE,
    DATA_KEY_INVERTER_MODULE_TEMPERATURE,
    DATA_KEY_INVERTER_POWER,
    DATA_KEY_INVERTER_REACTIVE_POWER_R,
    DATA_KEY_INVERTER_REACTIVE_POWER_S,
    DATA_KEY_INVERTER_REACTIVE_POWER_T,
    DATA_KEY_HOUSE_LOAD,
    DATA_KEY_LOAD_ENERGY_DAY,
    DATA_KEY_LOAD_ENERGY_TOTAL,
    DATA_KEY_MAX_PV_POWER,
    DATA_KEY_METER_CURRENT_R,
    DATA_KEY_METER_CURRENT_S,
    DATA_KEY_METER_CURRENT_T,
    DATA_KEY_METER_FREQUENCY,
    DATA_KEY_METER_POWER_FACTOR_R,
    DATA_KEY_METER_POWER_FACTOR_S,
    DATA_KEY_METER_POWER_FACTOR_T,
    DATA_KEY_METER_POWER_FACTOR_TOTAL,
    DATA_KEY_METER_POWER_R,
    DATA_KEY_METER_POWER_S,
    DATA_KEY_METER_POWER_T,
    DATA_KEY_METER_POWER_TOTAL,
    DATA_KEY_METER_TOTAL_APPARENT_POWER,
    DATA_KEY_METER_TOTAL_REACTIVE_POWER,
    DATA_KEY_METER_VOLTAGE_R,
    DATA_KEY_METER_VOLTAGE_S,
    DATA_KEY_METER_VOLTAGE_T,
    DATA_KEY_MPPT1_CURRENT,
    DATA_KEY_MPPT1_POWER,
    DATA_KEY_MPPT2_CURRENT,
    DATA_KEY_MPPT2_POWER,
    DATA_KEY_MPPT3_CURRENT,
    DATA_KEY_MPPT3_POWER,
    DATA_KEY_MPPT4_CURRENT,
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
    DATA_KEY_SOC,
    DATA_KEY_WARNING_CODE_RAW,
    DATA_KEY_WORK_MODE,
    GoodWeFastCoordinator,
    GoodWeSlowCoordinator,
)

EXPECTED_READ_PLAN = [
    (DEFAULT_UNIT_ID, PV_BLOCK_ADDRESS, PV_BLOCK_COUNT),  # 35103 x16
    (DEFAULT_UNIT_ID, PV_ENERGY_BLOCK_ADDRESS, PV_ENERGY_BLOCK_COUNT),  # 35191 x8 (ticket #34, widened for #36 hour-total)
    # Ticket #36 (T15): expanded read-only telemetry batches.
    (DEFAULT_UNIT_ID, MAX_PV_POWER_ADDRESS, 2),  # 33006 x2
    (DEFAULT_UNIT_ID, AC_REACTIVE_POWER_ADDRESS, 4),  # 35141 x4 (var + VA)
    (DEFAULT_UNIT_ID, BATTERY1_VOLTAGE_ADDRESS, 1),  # 35180
    # Re-tiered fast -> slow 2026-12-24: battery current, mode, inverter power.
    (DEFAULT_UNIT_ID, BATTERY_CURRENT_ADDRESS, 1),  # 35181
    (DEFAULT_UNIT_ID, BATTERY_MODE_ADDRESS, 1),  # 35184
    (DEFAULT_UNIT_ID, INVERTER_POWER_ADDRESS, 2),  # 35137..35138
    (DEFAULT_UNIT_ID, WARNING_CODE_ADDRESS, 1),  # 35185 warning code (safety country retired)
    (DEFAULT_UNIT_ID, MPPT_CURRENT_BLOCK_ADDRESS, 4),  # 35345 x4
    (DEFAULT_UNIT_ID, PHASE_VAR_BLOCK_ADDRESS, 12),  # 35353 x12 (var + VA R/S/T)
    (DEFAULT_UNIT_ID, METER_POWER_FACTOR_BLOCK_ADDRESS, 4),  # 36010 x4
    (DEFAULT_UNIT_ID, METER_FREQUENCY_ADDRESS, 1),  # 36014
    (DEFAULT_UNIT_ID, METER_TOTAL_REACTIVE_ADDRESS, 2),  # 36033
    (DEFAULT_UNIT_ID, METER_TOTAL_APPARENT_ADDRESS, 2),  # 36041
    # Ticket #39 (T16) energy-counter family + Ticket #40 (T17) temps.
    (DEFAULT_UNIT_ID, ENERGY_COUNTER_BLOCK_ADDRESS, ENERGY_COUNTER_BLOCK_COUNT),  # 35199 x13
    (DEFAULT_UNIT_ID, INVERTER_TEMP_BLOCK_ADDRESS, INVERTER_TEMP_BLOCK_COUNT),  # 35174 x3
    (DEFAULT_UNIT_ID, PER_PHASE_BLOCK_ADDRESS, PER_PHASE_BLOCK_COUNT),  # 35121 x15
    (DEFAULT_UNIT_ID, WORK_MODE_ADDRESS, 1),  # 35187 unchanged
    (DEFAULT_UNIT_ID, METER_BLOCK_ADDRESS, METER_BLOCK_COUNT),  # 36015 x12
    (DEFAULT_UNIT_ID, METER_VI_BLOCK_ADDRESS, METER_VI_BLOCK_COUNT),  # 36052 x6
    (DEFAULT_UNIT_ID, BMS_BLOCK_ADDRESS, BMS_BLOCK_COUNT),  # 37007 x2 (SOC + SOH)
    (DEFAULT_UNIT_ID, 37080, 2),  # BMS power (S32 W, promoted 2026-12-22)
    # Ticket #5 config/status batches (read-only; exact addresses only).
    (DEFAULT_UNIT_ID, EMS_MODE_A_ADDRESS, 3),  # 42000 EMS mode A + setpoint A
    (DEFAULT_UNIT_ID, EXPORT_LIMIT_ENABLE_A_ADDRESS, 3),  # 42003 enable + limit A
    (DEFAULT_UNIT_ID, WORK_MODE_SETTING_ADDRESS, 1),  # 47000 work-mode setting
    (DEFAULT_UNIT_ID, EMS_FALLBACK_MODE_ADDRESS, 1),  # 47505 EMS fallback mode
    (DEFAULT_UNIT_ID, EXPORT_LIMIT_ENABLE_B_ADDRESS, 4),  # 47509..47512 export/EMS B
    (DEFAULT_UNIT_ID, FAST_CHARGE_ENABLE_ADDRESS, 2),  # 47545 enable + stop SOC
    (DEFAULT_UNIT_ID, TOU_MASTER_SWITCH_ADDRESS, 1),  # 47612 TOU master switch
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
        """The fast tier reads battery power, grid exchange, PV and house load."""
        coord = GoodWeFastCoordinator(
            hass, dongle.client(), config_entry=dongle.entry()
        )
        try:
            await coord.async_config_entry_first_refresh()
            assert dongle.slave.received_requests == [
                (DEFAULT_UNIT_ID, BATTERY_POWER_ADDRESS, 2),
                (DEFAULT_UNIT_ID, GRID_EXCHANGE_ADDRESS, 2),
                (DEFAULT_UNIT_ID, PV_POWER_ADDRESS, 2),
                (DEFAULT_UNIT_ID, LOAD_BLOCK_ADDRESS, LOAD_BLOCK_COUNT),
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

    async def test_t15_expanded_telemetry_decoded(self, dongle, hass):
        """Ticket #36: probe-verified seeds decode per the 2026-12-23 verdicts."""
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            assert data[DATA_KEY_MAX_PV_POWER] == 20000
            assert data[DATA_KEY_AC_REACTIVE_POWER] == -537
            assert data[DATA_KEY_AC_APPARENT_POWER] == 2541
            assert data[DATA_KEY_BATTERY1_VOLTAGE] == pytest.approx(382.3)
            assert data[DATA_KEY_HOUR_TOTAL] == 1156
            assert data[DATA_KEY_MPPT1_CURRENT] == pytest.approx(4.5)
            assert data[DATA_KEY_MPPT2_CURRENT] == pytest.approx(4.6)
            assert data[DATA_KEY_MPPT3_CURRENT] == pytest.approx(5.1)
            assert data[DATA_KEY_MPPT4_CURRENT] == pytest.approx(0.0)
            # single-phase install: S/T phase registers stay zero
            assert data[DATA_KEY_INVERTER_REACTIVE_POWER_R] == -537
            assert data[DATA_KEY_INVERTER_REACTIVE_POWER_S] == 0
            assert data[DATA_KEY_INVERTER_REACTIVE_POWER_T] == 0
            assert data[DATA_KEY_INVERTER_APPARENT_POWER_R] == 2570
            assert data[DATA_KEY_INVERTER_APPARENT_POWER_S] == 0
            assert data[DATA_KEY_INVERTER_APPARENT_POWER_T] == 0
            # 36003 connect-status read retired 2026-12-23 (#33
            # amended scope): the key must never appear again.
            assert "meter_connect_status" not in data
            assert data[DATA_KEY_METER_POWER_FACTOR_R] == pytest.approx(0.083)
            assert data[DATA_KEY_METER_POWER_FACTOR_S] == pytest.approx(1.0)
            assert data[DATA_KEY_METER_POWER_FACTOR_T] == pytest.approx(1.0)
            assert data[DATA_KEY_METER_POWER_FACTOR_TOTAL] == pytest.approx(0.083)
            assert data[DATA_KEY_METER_FREQUENCY] == pytest.approx(50.01)
            assert data[DATA_KEY_METER_TOTAL_REACTIVE_POWER] == -540
            assert data[DATA_KEY_METER_TOTAL_APPARENT_POWER] == 733
        finally:
            await coord.async_shutdown()

    async def test_t15_raw_only_registers_pass_through(self, dongle, hass):
        """Ticket #36: the surviving raw-only register passes through
        untouched; the registers retired 2026-12-23 (safety country,
        ISO, RSSI, charge/discharge allowance) must never appear again."""
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            assert data[DATA_KEY_WARNING_CODE_RAW] == 0
            assert "safety_country_raw" not in data
            assert "iso_value_raw" not in data
            assert "rssi_raw" not in data
            assert "battery_charge_allowance_raw" not in data
            assert "battery_discharge_allowance_raw" not in data
            # 35368 BMS temperature read retired 2026-12-23 (#33).
            assert "bms_temperature_raw" not in data
        finally:
            await coord.async_shutdown()

    async def test_t16_energy_counters_decoded(self, dongle, hass):
        """Ticket #39: probe-verified seeds decode per the 2026-12-23
        verdicts; day-sell/day-buy (35199/35202) retired 2026-12-23
        (#33 amended scope) — the batch is still read, never decoded.
        """
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            assert "energy_day_sell" not in data
            assert "energy_day_buy" not in data
            assert data[DATA_KEY_LOAD_ENERGY_TOTAL] == pytest.approx(1379.4)
            assert data[DATA_KEY_LOAD_ENERGY_DAY] == pytest.approx(26.7)
            assert data[DATA_KEY_BATTERY_CHARGE_ENERGY_TOTAL] == pytest.approx(898.9)
            assert data[DATA_KEY_BATTERY_CHARGE_ENERGY_DAY] == pytest.approx(26.6)
            assert data[DATA_KEY_BATTERY_DISCHARGE_ENERGY_TOTAL] == pytest.approx(872.7)
            assert data[DATA_KEY_BATTERY_DISCHARGE_ENERGY_DAY] == pytest.approx(6.7)
        finally:
            await coord.async_shutdown()

    async def test_t17_temperatures_decode_signed(self, dongle, hass):
        """Ticket #40: S16 temps decode signed x0.1 C from the probe seeds."""
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            assert data[DATA_KEY_INVERTER_AIR_TEMPERATURE] == pytest.approx(33.6)
            assert data[DATA_KEY_INVERTER_MODULE_TEMPERATURE] == pytest.approx(50.9)
            assert data[DATA_KEY_INVERTER_HEATSINK_TEMPERATURE] == pytest.approx(42.3)
        finally:
            await coord.async_shutdown()

    async def test_t17_negative_temperature_survives(self, dongle, hass):
        """Winter check: 0xFF06 (-250 raw) decodes to -25.0 C, not 6552.6."""
        dongle.slave.registers[INVERTER_AIR_TEMPERATURE_ADDRESS] = 0xFF06
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            assert coord.data[DATA_KEY_INVERTER_AIR_TEMPERATURE] == pytest.approx(-25.0)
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
            # House load re-tiered onto the fast tier 2026-12-24 — no
            # longer decoded on the slow tier.
            assert DATA_KEY_HOUSE_LOAD not in data
            # 35171 total load retired 2026-12-23 (owner decision).
            assert "load_total_power_raw" not in data
        finally:
            await coord.async_shutdown()

    async def test_retiered_battery_and_inverter_values(self, dongle, hass):
        """Battery current/mode and inverter power re-tiered onto slow."""
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            assert data[DATA_KEY_BATTERY_CURRENT] == pytest.approx(-4.1)
            assert data[DATA_KEY_BATTERY_MODE] == "charging"
            assert data[DATA_KEY_INVERTER_POWER] == 1496
        finally:
            await coord.async_shutdown()

    async def test_meter_detail(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            # 36015/36017 float32 totals are dead on this firmware
            # and their decode was retired 2026-12-23 (#33 amended
            # scope): the block is read for powers, never decoded
            # as energy.
            assert "meter_energy_sell" not in data
            assert "meter_energy_buy" not in data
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
            # Max currents / rated capacity retired 2026-12-23 (owner decision).
            assert "bms_max_charge_current_raw" not in data
            assert "bms_max_discharge_current_raw" not in data
            assert "bms_rated_capacity_raw" not in data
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
            PV_BLOCK_ADDRESS,
            PER_PHASE_BLOCK_ADDRESS,
            METER_BLOCK_ADDRESS,
            METER_VI_BLOCK_ADDRESS,
            BMS_BLOCK_ADDRESS,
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

    async def test_retired_meter_energy_registers_are_inert(self, dongle, hass):
        """0xFFFF words on the retired 36015/36017 totals must NOT trip
        the slow fail-safe: those registers are never decoded anymore
        (#33 amended scope, 2026-12-23). Before the retirement this
        payload tripped fail-safe via float32; now it is inert.
        """
        shared = dongle.client()
        coord = _seeded_slow(dongle, hass, client=shared, owns_client=False)
        try:
            await coord.async_config_entry_first_refresh()
            dongle.slave.registers[36015] = 0xFFFF
            dongle.slave.registers[36016] = 0xFFFF
            dongle.slave.registers[36017] = 0xFFFF
            dongle.slave.registers[36018] = 0xFFFF
            for _ in range(MAX_CONSECUTIVE_FAILURES):
                await coord.async_refresh()
            assert coord.is_available is True
            assert coord.serveable_data is not None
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