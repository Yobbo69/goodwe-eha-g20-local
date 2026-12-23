"""Ticket #5 — config/status registers on the slow tier (fake-slave seam).

Seam: GoodWeSlowCoordinator against the fake dongle (fake-slave level),
the same seam tickets #2/#4 established. Covers:

- The config/status read batches are exact-address FC03 reads (ADR-0002:
  no block walks, no FC04) and every address in them answered the
  2026-12-21 field scan / documented-map probe.
- Field-observed values (vault Appendix A.2/A.4, 2026-12-21) decode with
  enum labels where the map defines them (mbmap.nobrega.me hybrid-ems
  rev 4 — tested on identical firmware — plus the voltrus.id V1.1.1
  transcription, CC BY 4.0).
- 45350 "Battery capacity" stays RAW-ONLY: the evening correction flags
  it as suspect-mislabelled (same 942 as 37076, raw drifted 942->9420,
  "Ah" absurd for a ~9 kWh pack) — GLOSSARY raw-only rule, no guessed
  scaling.
- Read-only guarantee: config registers are decoded to plain values;
  nothing in v1 writes to the device.
"""

from __future__ import annotations

import pytest

from custom_components.goodwe_eha.const import (
    BATTERY_CAPACITY_CONFIG_ADDRESS,
    BATTERY_MIN_SOC_CONFIG_ADDRESS,
    DEFAULT_UNIT_ID,
    EMS_FALLBACK_MODE_ADDRESS,
    EMS_MODE_A_ADDRESS,
    EMS_MODE_B_ADDRESS,
    EMS_POWER_SET_A_ADDRESS,
    EMS_POWER_SET_B_ADDRESS,
    EXPORT_LIMIT_A_ADDRESS,
    EXPORT_LIMIT_B_ADDRESS,
    EXPORT_LIMIT_ENABLE_A_ADDRESS,
    EXPORT_LIMIT_ENABLE_B_ADDRESS,
    FAST_CHARGE_ENABLE_ADDRESS,
    FAST_CHARGE_STOP_SOC_ADDRESS,
    MAX_CONSECUTIVE_FAILURES,
    TOU_MASTER_SWITCH_ADDRESS,
    WORK_MODE_SETTING_ADDRESS,
)
from custom_components.goodwe_eha.coordinator import (
    DATA_KEY_BATTERY_CAPACITY_CONFIG_RAW,
    DATA_KEY_BATTERY_MIN_SOC_CONFIG,
    DATA_KEY_EMS_FALLBACK_MODE,
    DATA_KEY_EMS_MODE_A,
    DATA_KEY_EMS_MODE_B,
    DATA_KEY_EMS_POWER_SET_A,
    DATA_KEY_EMS_POWER_SET_B,
    DATA_KEY_EXPORT_LIMIT_A,
    DATA_KEY_EXPORT_LIMIT_B,
    DATA_KEY_EXPORT_LIMIT_ENABLE_A,
    DATA_KEY_EXPORT_LIMIT_ENABLE_B,
    DATA_KEY_FAST_CHARGE_ENABLE,
    DATA_KEY_FAST_CHARGE_ENABLE_RAW,
    DATA_KEY_FAST_CHARGE_STOP_SOC,
    DATA_KEY_TOU_MASTER_SWITCH,
    DATA_KEY_WORK_MODE_SETTING,
    GoodWeFastCoordinator,
    GoodWeSlowCoordinator,
)

# (address, count) — exact-address batches, in read-plan order. Derived
# from the address constants so the plan cannot drift from the code.
EXPECTED_CONFIG_BATCHES = [
    (EMS_MODE_A_ADDRESS, 3),  # 42000 mode A + 42001..42002 setpoint A (U32)
    (EXPORT_LIMIT_ENABLE_A_ADDRESS, 3),  # 42003 enable + 42004..42005 limit (int32)
    (WORK_MODE_SETTING_ADDRESS, 1),  # 47000 work-mode setting
    (EMS_FALLBACK_MODE_ADDRESS, 1),  # 47505 EMS fallback mode
    (EXPORT_LIMIT_ENABLE_B_ADDRESS, 4),  # 47509..47512 export B + EMS mode/set B
    (FAST_CHARGE_ENABLE_ADDRESS, 2),  # 47545 enable + 47546 stop SOC
    (TOU_MASTER_SWITCH_ADDRESS, 1),  # 47612 TOU master switch
    (BATTERY_CAPACITY_CONFIG_ADDRESS, 1),  # 45350 capacity config (RAW-ONLY)
    (BATTERY_MIN_SOC_CONFIG_ADDRESS, 1),  # 45356 min SOC config
]


def _config_seen(dongle) -> list[tuple[int, int]]:
    """The config batches observed on the wire, in order."""
    return [
        (addr, count)
        for _unit, addr, count in dongle.slave.received_requests
        if (addr, count) in EXPECTED_CONFIG_BATCHES
    ]


def _seeded_slow(dongle, hass, client=None, *, owns_client=True) -> GoodWeSlowCoordinator:
    return GoodWeSlowCoordinator(
        hass,
        client if client is not None else dongle.client(),
        config_entry=dongle.entry(),
        owns_client=owns_client,
    )


class TestConfigReadPlan:
    """The config registers ride the slow tier as exact-address batches."""

    async def test_config_batches_are_exact_address_reads(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            assert _config_seen(dongle) == EXPECTED_CONFIG_BATCHES
        finally:
            await coord.async_shutdown()

    async def test_no_config_address_is_read_on_the_fast_tier(self, dongle, hass):
        """Ticket #5 does not touch the fast tier's three batches."""
        fast = GoodWeFastCoordinator(
            hass, dongle.client(), config_entry=dongle.entry()
        )
        try:
            await fast.async_config_entry_first_refresh()
            addrs = {addr for _unit, addr, _count in dongle.slave.received_requests}
            for base, _count in EXPECTED_CONFIG_BATCHES:
                assert base not in addrs
        finally:
            await fast.async_shutdown()


class TestConfigDecodes:
    """Field-observed config values decode end-to-end (vault A.2/A.4)."""

    async def test_ems_mode_and_setpoints_decode(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            # 42000/42001: EMS mode A / setpoint A — observed 1 / 0.
            assert data[DATA_KEY_EMS_MODE_A] == "Auto (self-use)"
            assert data[DATA_KEY_EMS_POWER_SET_A] == 0
            # 47511/47512: EMS mode B / setpoint B — observed 1 / 0.
            assert data[DATA_KEY_EMS_MODE_B] == "Auto (self-use)"
            assert data[DATA_KEY_EMS_POWER_SET_B] == 0
        finally:
            await coord.async_shutdown()

    async def test_ems_mode_unknown_code_falls_back_visibly(self, dongle, hass):
        """Firmware drift: an unknown mode code stays visible, not silent."""
        dongle.slave.registers[EMS_MODE_A_ADDRESS] = 99
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            assert coord.data[DATA_KEY_EMS_MODE_A] == "unknown (99)"
        finally:
            await coord.async_shutdown()

    async def test_export_limits_decode(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            # 42003/42004: export limit enable / param A — observed 1 / 6000 W.
            assert data[DATA_KEY_EXPORT_LIMIT_ENABLE_A] == "Enabled"
            assert data[DATA_KEY_EXPORT_LIMIT_A] == 6000
            # 47509/47510: export limit enable / value B — observed 1 / 6000 W.
            assert data[DATA_KEY_EXPORT_LIMIT_ENABLE_B] == "Enabled"
            assert data[DATA_KEY_EXPORT_LIMIT_B] == 6000
        finally:
            await coord.async_shutdown()

    async def test_export_limit_b_is_signed_int16(self, dongle, hass):
        """47510 is S16 W: a negative limit must decode negative."""
        dongle.slave.registers[EXPORT_LIMIT_B_ADDRESS] = (-6000) & 0xFFFF
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            assert coord.data[DATA_KEY_EXPORT_LIMIT_B] == -6000
        finally:
            await coord.async_shutdown()

    async def test_fast_charge_and_tou_switches_decode(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            # 47545/47546: fast charge enable / stop SOC — observed 0 / 100.
            assert data[DATA_KEY_FAST_CHARGE_ENABLE] == "Disabled"
            assert data[DATA_KEY_FAST_CHARGE_STOP_SOC] == 100
            # 47612: TOU master switch — observed 1 (On).
            assert data[DATA_KEY_TOU_MASTER_SWITCH] == "On"
        finally:
            await coord.async_shutdown()

    async def test_fast_charge_enable_raw_key_tracks_register(self, dongle, hass):
        """Ticket #30 (T12): the lever switch consumes the RAW 47545 value.

        Entity state must not depend on translation strings (the label key
        stays sensor-facing); the raw key mirrors the register 1:1.
        """
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            assert coord.data[DATA_KEY_FAST_CHARGE_ENABLE_RAW] == 0
            # Field-proven state from the 2026-12-23 session: enable=1.
            dongle.slave.registers[FAST_CHARGE_ENABLE_ADDRESS] = 1
            await coord.async_refresh()
            assert coord.data[DATA_KEY_FAST_CHARGE_ENABLE_RAW] == 1
            assert coord.data[DATA_KEY_FAST_CHARGE_ENABLE] == "Enabled"
        finally:
            await coord.async_shutdown()

    async def test_fallback_and_work_mode_settings_decode(self, dongle, hass):
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            # 47505: EMS fallback mode — observed 10 (keep last mode).
            assert data[DATA_KEY_EMS_FALLBACK_MODE] == "Keep last mode"
            # 47000: work-mode setting — observed 0 (General/self-use).
            assert data[DATA_KEY_WORK_MODE_SETTING] == "General (self-use)"
        finally:
            await coord.async_shutdown()

    async def test_battery_config_raw_and_percent(self, dongle, hass):
        """45350 ships raw (suspect mislabel); 45356 is plain percent."""
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            assert data[DATA_KEY_BATTERY_CAPACITY_CONFIG_RAW] == 942
            assert data[DATA_KEY_BATTERY_MIN_SOC_CONFIG] == 5
        finally:
            await coord.async_shutdown()


class TestConfigFailSafe:
    """A config-batch failure spends the slow tier's budget like any group."""

    async def test_config_batch_failure_spends_budget(self, dongle, hass):
        shared = dongle.client()
        coord = _seeded_slow(dongle, hass, client=shared, owns_client=False)
        fast = GoodWeFastCoordinator(
            hass, shared, config_entry=dongle.entry(), owns_client=False
        )
        try:
            await coord.async_config_entry_first_refresh()
            await fast.async_config_entry_first_refresh()
            assert coord.is_available is True

            # Remove the 42000..42002 batch: its read answers EXC2.
            for addr in range(EMS_MODE_A_ADDRESS, EMS_MODE_A_ADDRESS + 3):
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

    async def test_config_recovery_restores_values(self, dongle, hass):
        """After the budget is spent, a successful read restores the tier."""
        coord = _seeded_slow(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            dongle.slave.registers.pop(TOU_MASTER_SWITCH_ADDRESS)
            for _ in range(MAX_CONSECUTIVE_FAILURES):
                await coord.async_refresh()
            assert coord.is_available is False

            dongle.slave.registers[TOU_MASTER_SWITCH_ADDRESS] = 1
            await coord.async_refresh()
            assert coord.is_available is True
            assert coord.data[DATA_KEY_TOU_MASTER_SWITCH] == "On"
        finally:
            await coord.async_shutdown()
