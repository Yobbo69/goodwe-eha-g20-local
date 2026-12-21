"""RED: slow-tier read plan + decodes for the ticket #4 telemetry groups.

Seam: GoodWeSlowCoordinator against the fake dongle (fake-slave level),
the same seam ticket #2 established. Covers the ticket's acceptance
criteria at this level:

- All listed register groups exposed, decoded per the confirmed EMS map
  (official GoodWe "Modbus Protocol Hybrid" V1.2 PDF + voltrus.id
  transcription, CC BY 4.0; field-verified seeds 2026-12-21).
- Exact-address FC03 batches only (ADR-0002): the read plan is a fixed
  list of (address, count) pairs, no block walks, no FC04.
- Cadence unchanged (~10 s, independently configurable); fast tier
  untouched (its read plan and data keys stay exactly as ticket #2).
- Fail-safe extends to the new reads: any new-group read failure
  spends the slow tier's 3-failure budget like any other.

Read plan under test (derived from address constants in const.py):
  35001 x1   rated power (RAW-ONLY uint16)
  35103 x16  PV strings + MPPT powers (35103..35118)
  35121 x15  per-phase V/I/freq/power R/S/T (35121..35135)
  35169 x4   load powers RAW-ONLY (35169..35172)
  35187 x1   work mode (unchanged)
  36015 x12  meter energy + power (36015..36026)
  36052 x6   meter V/I (36052..36057)
  37004 x5   BMS block (37004..37008: max currents RAW, SOC, SOH)
  37076 x1   BMS rated capacity (RAW-ONLY)
  37080 x2   BMS power (RAW-ONLY)
"""

from __future__ import annotations

import pytest
from homeassistant.config_entries import ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.goodwe_eha.const import (
    BMS_BLOCK_ADDRESS,
    BMS_BLOCK_COUNT,
    CONF_HOST,
    CONF_PORT,
    CONF_UNIT_ID,
    DEFAULT_UNIT_ID,
    DOMAIN,
    LOAD_BLOCK_ADDRESS,
    LOAD_BLOCK_COUNT,
    METER_BLOCK_ADDRESS,
    METER_BLOCK_COUNT,
    METER_VI_BLOCK_ADDRESS,
    METER_VI_BLOCK_COUNT,
    MAX_CONSECUTIVE_FAILURES,
    PER_PHASE_BLOCK_ADDRESS,
    PER_PHASE_BLOCK_COUNT,
    PV_BLOCK_ADDRESS,
    PV_BLOCK_COUNT,
    RATED_POWER_ADDRESS,
    SLOW_SCAN_INTERVAL,
    SOC_ADDRESS,
    WORK_MODE_ADDRESS,
)
from custom_components.goodwe_eha.coordinator import (
    DATA_KEY_BMS_MAX_CHARGE_CURRENT_RAW,
    DATA_KEY_BMS_MAX_DISCHARGE_CURRENT_RAW,
    DATA_KEY_BMS_POWER_RAW,
    DATA_KEY_BMS_RATED_CAPACITY_RAW,
    DATA_KEY_BMS_SOH,
    DATA_KEY_BATTERY_POWER,
    DATA_KEY_GRID_EXCHANGE,
    DATA_KEY_INVERTER_POWER,
    DATA_KEY_LOAD_BACKUP_RAW,
    DATA_KEY_LOAD_TOTAL_RAW,
    DATA_KEY_METER_ENERGY_BUY,
    DATA_KEY_METER_ENERGY_SELL,
    DATA_KEY_METER_POWER_R,
    DATA_KEY_METER_POWER_S,
    DATA_KEY_METER_POWER_T,
    DATA_KEY_METER_POWER_TOTAL,
    DATA_KEY_METER_VOLTAGE_R,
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
    DATA_KEY_MPPT1_POWER,
    DATA_KEY_MPPT2_POWER,
    DATA_KEY_MPPT3_POWER,
    DATA_KEY_MPPT4_POWER,
    DATA_KEY_RATED_POWER_RAW,
    DATA_KEY_SOC,
    DATA_KEY_WORK_MODE,
    GoodWeFastCoordinator,
    GoodWeSlowCoordinator,
)

from .test_coordinator import Dongle

EXPECTED_READ_PLAN = [
    (DEFAULT_UNIT_ID, RATED_POWER_ADDRESS, 1),  # 35001 raw
    (DEFAULT_UNIT_ID, PV_BLOCK_ADDRESS, PV_BLOCK_COUNT),  # 35103 x16
    (DEFAULT_UNIT_ID, PER_PHASE_BLOCK_ADDRESS, PER_PHASE_BLOCK_COUNT),  # 35121 x15
    (DEFAULT_UNIT_ID, LOAD_BLOCK_ADDRESS, LOAD_BLOCK_COUNT),  # 35169 x4 raw
    (DEFAULT_UNIT_ID, WORK_MODE_ADDRESS, 1),  # 35187 unchanged
    (DEFAULT_UNIT_ID, METER_BLOCK_ADDRESS, METER_BLOCK_COUNT),  # 36015 x12
    (DEFAULT_UNIT_ID, METER_VI_BLOCK_ADDRESS, METER_VI_BLOCK_COUNT),  # 36052 x6
    (DEFAULT_UNIT_ID, BMS_BLOCK_ADDRESS, BMS_BLOCK_COUNT),  # 37004 x5
    (DEFAULT_UNIT_ID, 37076, 1),  # rated capacity raw
    (DEFAULT_UNIT_ID, 37080, 2),  # BMS power raw
]

# The fake slave's default seed (FIELD_VERIFIED_REGISTERS) already
# carries the ticket #4 field-verified values for every read-plan
# address (2026-12-21 probe: PV1 89.6 V / 4.3 A, PV2 343.8 V / 4.7 A;
# MPPT 400/1659/543/0 W; per-phase R 242.5 V / 49.97 Hz, S/T zero;
# meter total 0..79 W, meter R 244.0 V / 1.1 A; energy totals 0.0/0.0;
# BMS SOH 100, max currents raw 471/489, capacity raw 942, BMS power
# raw FFFFF996; loads raw 891/137; rated power raw 16384).
#
# A few addresses have no recorded field observation (R-phase
# current/power); the seed keeps them 0. These plausible non-zero
# overrides exercise the offset decodes without claiming field data.
PLAUSIBLE_R_PHASE_OVERRIDES: dict[int, int] = {
    35122: 80,  # R phase current 8.0 A (x0.1)
    35124: 0x0000,  # R phase power 1945 W, high word
    35125: 0x0799,  # R phase power 1945 W, low word
}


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


def _seeded_slow(dongle, hass) -> GoodWeSlowCoordinator:
    """Slow coordinator over a slave seeded with the ticket #4 fields.

    The default fake-slave seed already covers the read plan; the R-phase
    overrides exercise non-zero current/power offsets.
    """
    dongle.slave.registers.update(PLAUSIBLE_R_PHASE_OVERRIDES)
    return GoodWeSlowCoordinator(
        hass, dongle.client(), config_entry=_entry(dongle)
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
        from custom_components.goodwe_eha.const import (
            BATTERY_BLOCK_ADDRESS,
            BATTERY_BLOCK_COUNT,
            INVERTER_POWER_ADDRESS,
            PV_POWER_ADDRESS,
        )

        coord = GoodWeFastCoordinator(
            hass, dongle.client(), config_entry=_entry(dongle)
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

    async def test_per_phase_values(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            assert data[DATA_KEY_PER_PHASE_VOLTAGE_R] == pytest.approx(242.5)
            assert data[DATA_KEY_PER_PHASE_CURRENT_R] == pytest.approx(8.0)
            assert data[DATA_KEY_PER_PHASE_FREQUENCY_R] == pytest.approx(49.97)
            assert data[DATA_KEY_PER_PHASE_POWER_R] == 1945
            # Single-phase install: S/T entities exist and read 0.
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

    async def test_load_powers_raw_only(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            # RAW-ONLY: raw integers 891 / 137, no scaling applied.
            assert data[DATA_KEY_LOAD_BACKUP_RAW] == 891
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
            # Energy totals: float32 decode of the seeded 0.0 words.
            # ANOMALY (field 2026-12-21): observed 0.0/0.0 and NOT
            # accumulating — flagged in the entity description.
            assert data[DATA_KEY_METER_ENERGY_SELL] == 0.0
            assert data[DATA_KEY_METER_ENERGY_BUY] == 0.0
            assert data[DATA_KEY_METER_POWER_TOTAL] == 79
            assert data[DATA_KEY_METER_POWER_R] == 0
            assert data[DATA_KEY_METER_POWER_S] == 0
            assert data[DATA_KEY_METER_POWER_T] == 0
            assert data[DATA_KEY_METER_VOLTAGE_R] == pytest.approx(244.0)
        finally:
            await coord.async_shutdown()

    async def test_bms_detail(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            assert data[DATA_KEY_BMS_SOH] == 100
            # RAW-ONLY: observed 471/489; x0.1 plausible but unconfirmed.
            assert data[DATA_KEY_BMS_MAX_CHARGE_CURRENT_RAW] == 471
            assert data[DATA_KEY_BMS_MAX_DISCHARGE_CURRENT_RAW] == 489
            # RAW-ONLY: observed 942; 9.42 vs 94.2 kWh unresolved.
            assert data[DATA_KEY_BMS_RATED_CAPACITY_RAW] == 942
            # RAW-ONLY: observed FFFFF996; signed reading -1642 W
            # plausible but the official map says U32 — unconfirmed.
            assert data[DATA_KEY_BMS_POWER_RAW] == 0xFFFF_F996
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
        """Removing one group's registers makes every cycle fail; after 3
        consecutive failures the slow tier is unavailable and serves
        nothing stale — while the fast tier keeps working."""
        coord = _seeded_slow(dongle, hass)
        fast = GoodWeFastCoordinator(
            hass, dongle.client(), config_entry=_entry(dongle)
        )
        try:
            await coord.async_config_entry_first_refresh()
            await fast.async_config_entry_first_refresh()
            assert coord.is_available is True

            # Remove every register the broken group's batch touches.
            count = next(
                c for u, a, c in EXPECTED_READ_PLAN if a == break_addr
            )
            for addr in range(break_addr, break_addr + count):
                dongle.slave.registers.pop(addr, None)

            for _ in range(MAX_CONSECUTIVE_FAILURES):
                await coord.async_refresh()
            assert coord.is_available is False
            assert coord.serveable_data is None
            # Fast tier untouched.
            assert fast.is_available is True
            assert fast.serveable_data is not None
        finally:
            await coord.async_shutdown()
            await fast.async_shutdown()

    async def test_new_group_recovery_restores_availability(
        self, dongle, hass
    ):
        """After the budget is spent, a successful full read restores the
        slow tier and all new values flow again."""
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            dongle.slave.registers.pop(PV_BLOCK_ADDRESS + 5)  # break one
            for _ in range(MAX_CONSECUTIVE_FAILURES):
                await coord.async_refresh()
            assert coord.is_available is False

            dongle.slave.registers[PV_BLOCK_ADDRESS + 5] = 0  # heal
            await coord.async_refresh()
            assert coord.is_available is True
            assert coord.data[DATA_KEY_PV1_VOLTAGE] == pytest.approx(89.6)
        finally:
            await coord.async_shutdown()