"""Two-tier coordinators for the GoodWe EHA G20 local integration.

Fast tier (~2 s, ``GoodWeFastCoordinator``): second-scale-changing
power-flow values only — battery power/current/mode, PV power, inverter
power, grid exchange — read as exact-address FC03 batches (ADR-0002:
no block walks, FC04 dead).

Slow tier (~10 s, independently configurable, ``GoodWeSlowCoordinator``):
state of charge (re-tiered from fast by the ticket #2 amendment — SOC
moves on the order of percent per minute) and inverter work mode. This
tier is the mechanism tickets #4/#5 will fill.

Fail-safe (per tier): after ``MAX_CONSECUTIVE_FAILURES`` (3) consecutive
read failures the tier goes unavailable and reconnects with backoff.
Stale values are never served as fresh — ``serveable_data`` is None
while unavailable. Each tier keeps its own failure budget.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .const import (
    BACKUP_LOAD_POWER_ADDRESS,
    BATTERY_BLOCK_ADDRESS,
    BATTERY_BLOCK_COUNT,
    BATTERY_CURRENT_ADDRESS,
    BATTERY_CURRENT_SCALE,
    BATTERY_MODES,
    BATTERY_MODE_ADDRESS,
    BATTERY_POWER_ADDRESS,
    BMS_BLOCK_ADDRESS,
    BMS_BLOCK_COUNT,
    BMS_MAX_CHARGE_CURRENT_ADDRESS,
    BMS_MAX_DISCHARGE_CURRENT_ADDRESS,
    BMS_POWER_ADDRESS,
    BMS_RATED_CAPACITY_ADDRESS,
    BMS_SOH_ADDRESS,
    DOMAIN,
    CURRENT_SCALE,
    FAST_SCAN_INTERVAL,
    FREQUENCY_SCALE,
    GRID_EXCHANGE_ADDRESS,
    INVERTER_POWER_ADDRESS,
    LOAD_BLOCK_ADDRESS,
    LOAD_BLOCK_COUNT,
    MAX_CONSECUTIVE_FAILURES,
    METER_BLOCK_ADDRESS,
    METER_BLOCK_COUNT,
    METER_ENERGY_BUY_ADDRESS,
    METER_ENERGY_SELL_ADDRESS,
    METER_POWER_R_ADDRESS,
    METER_POWER_S_ADDRESS,
    METER_POWER_T_ADDRESS,
    METER_POWER_TOTAL_ADDRESS,
    METER_CURRENT_R_ADDRESS,
    METER_CURRENT_S_ADDRESS,
    METER_CURRENT_T_ADDRESS,
    METER_VOLTAGE_R_ADDRESS,
    METER_VOLTAGE_S_ADDRESS,
    METER_VOLTAGE_T_ADDRESS,
    METER_VI_BLOCK_ADDRESS,
    METER_VI_BLOCK_COUNT,
    MPPT1_POWER_ADDRESS,
    MPPT2_POWER_ADDRESS,
    MPPT3_POWER_ADDRESS,
    MPPT4_POWER_ADDRESS,
    PER_PHASE_BLOCK_ADDRESS,
    PER_PHASE_BLOCK_COUNT,
    PV1_CURRENT_ADDRESS,
    PV1_VOLTAGE_ADDRESS,
    PV2_CURRENT_ADDRESS,
    PV2_VOLTAGE_ADDRESS,
    PV3_CURRENT_ADDRESS,
    PV3_VOLTAGE_ADDRESS,
    PV4_CURRENT_ADDRESS,
    PV4_VOLTAGE_ADDRESS,
    PV_BLOCK_ADDRESS,
    PV_BLOCK_COUNT,
    PV_POWER_ADDRESS,
    RATED_POWER_ADDRESS,
    R_PHASE_CURRENT_ADDRESS,
    R_PHASE_FREQUENCY_ADDRESS,
    R_PHASE_POWER_ADDRESS,
    R_PHASE_VOLTAGE_ADDRESS,
    RECONNECT_BACKOFF_BASE_SECONDS,
    RECONNECT_BACKOFF_MAX_SECONDS,
    SLOW_SCAN_INTERVAL,
    SOC_ADDRESS,
    SOC_MAX_PERCENT,
    SOC_MIN_PERCENT,
    S_PHASE_CURRENT_ADDRESS,
    S_PHASE_FREQUENCY_ADDRESS,
    S_PHASE_POWER_ADDRESS,
    S_PHASE_VOLTAGE_ADDRESS,
    TOTAL_LOAD_POWER_ADDRESS,
    T_PHASE_CURRENT_ADDRESS,
    T_PHASE_FREQUENCY_ADDRESS,
    T_PHASE_POWER_ADDRESS,
    T_PHASE_VOLTAGE_ADDRESS,
    VOLTAGE_SCALE,
    WORK_MODES,
    WORK_MODE_ADDRESS,
)
from .decode import (
    enum_label,
    float32,
    int16_scaled,
    int32_signed,
    raw_value,
    uint32,
)
from .modbus import GoodWeModbusClient, GoodWeModbusError

_LOGGER = logging.getLogger(__name__)

# Data keys — the sensor platform maps these to entities.
DATA_KEY_BATTERY_POWER = "battery_power"
DATA_KEY_BATTERY_CURRENT = "battery_current"
DATA_KEY_BATTERY_MODE = "battery_mode"
DATA_KEY_PV_POWER = "pv_power"
DATA_KEY_INVERTER_POWER = "inverter_power"
DATA_KEY_GRID_EXCHANGE = "grid_exchange"
DATA_KEY_SOC = "soc"
DATA_KEY_WORK_MODE = "work_mode"

# Ticket #4 slow-tier telemetry keys. Raw-only registers carry the
# "_raw" suffix (GLOSSARY: raw integers, no guessed scaling).
DATA_KEY_RATED_POWER_RAW = "rated_power_raw"
DATA_KEY_PV1_VOLTAGE = "pv1_voltage"
DATA_KEY_PV1_CURRENT = "pv1_current"
DATA_KEY_PV2_VOLTAGE = "pv2_voltage"
DATA_KEY_PV2_CURRENT = "pv2_current"
DATA_KEY_PV3_VOLTAGE = "pv3_voltage"
DATA_KEY_PV3_CURRENT = "pv3_current"
DATA_KEY_PV4_VOLTAGE = "pv4_voltage"
DATA_KEY_PV4_CURRENT = "pv4_current"
DATA_KEY_MPPT1_POWER = "mppt1_power"
DATA_KEY_MPPT2_POWER = "mppt2_power"
DATA_KEY_MPPT3_POWER = "mppt3_power"
DATA_KEY_MPPT4_POWER = "mppt4_power"
DATA_KEY_PER_PHASE_VOLTAGE_R = "phase_r_voltage"
DATA_KEY_PER_PHASE_CURRENT_R = "phase_r_current"
DATA_KEY_PER_PHASE_FREQUENCY_R = "phase_r_frequency"
DATA_KEY_PER_PHASE_POWER_R = "phase_r_power"
DATA_KEY_PER_PHASE_VOLTAGE_S = "phase_s_voltage"
DATA_KEY_PER_PHASE_CURRENT_S = "phase_s_current"
DATA_KEY_PER_PHASE_FREQUENCY_S = "phase_s_frequency"
DATA_KEY_PER_PHASE_POWER_S = "phase_s_power"
DATA_KEY_PER_PHASE_VOLTAGE_T = "phase_t_voltage"
DATA_KEY_PER_PHASE_CURRENT_T = "phase_t_current"
DATA_KEY_PER_PHASE_FREQUENCY_T = "phase_t_frequency"
DATA_KEY_PER_PHASE_POWER_T = "phase_t_power"
DATA_KEY_LOAD_BACKUP_RAW = "load_backup_power_raw"
DATA_KEY_LOAD_TOTAL_RAW = "load_total_power_raw"
DATA_KEY_METER_ENERGY_SELL = "meter_energy_sell"
DATA_KEY_METER_ENERGY_BUY = "meter_energy_buy"
DATA_KEY_METER_POWER_R = "meter_power_r"
DATA_KEY_METER_POWER_S = "meter_power_s"
DATA_KEY_METER_POWER_T = "meter_power_t"
DATA_KEY_METER_POWER_TOTAL = "meter_power_total"
DATA_KEY_METER_VOLTAGE_R = "meter_voltage_r"
DATA_KEY_METER_VOLTAGE_S = "meter_voltage_s"
DATA_KEY_METER_VOLTAGE_T = "meter_voltage_t"
DATA_KEY_METER_CURRENT_R = "meter_current_r"
DATA_KEY_METER_CURRENT_S = "meter_current_s"
DATA_KEY_METER_CURRENT_T = "meter_current_t"
DATA_KEY_BMS_SOH = "bms_soh"
DATA_KEY_BMS_MAX_CHARGE_CURRENT_RAW = "bms_max_charge_current_raw"
DATA_KEY_BMS_MAX_DISCHARGE_CURRENT_RAW = "bms_max_discharge_current_raw"
DATA_KEY_BMS_RATED_CAPACITY_RAW = "bms_rated_capacity_raw"
DATA_KEY_BMS_POWER_RAW = "bms_power_raw"


class GoodWeTierCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Shared tier machinery: fail-safe budget, backoff, never-stale-as-fresh.

    Subclasses implement ``_async_read_tier`` (exact-address FC03 reads +
    decode); the base owns the failure accounting and the availability
    guard so both tiers behave identically under dongle outages.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        client: GoodWeModbusClient,
        config_entry: ConfigEntry | None = None,
        scan_interval: int = FAST_SCAN_INTERVAL,
        backoff_base: float = RECONNECT_BACKOFF_BASE_SECONDS,
        backoff_max: float = RECONNECT_BACKOFF_MAX_SECONDS,
    ) -> None:
        """Set up a tier coordinator with fail-safe reconnect tuning."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=config_entry,
            update_interval=timedelta(seconds=scan_interval),
        )
        self._client = client
        self._backoff_base = backoff_base
        self._backoff_max = backoff_max
        self._backoff = backoff_base
        self.consecutive_failures = 0

    @property
    def is_available(self) -> bool:
        """False once MAX_CONSECUTIVE_FAILURES reads failed in a row."""
        return self.consecutive_failures < MAX_CONSECUTIVE_FAILURES

    @property
    def serveable_data(self) -> dict[str, Any] | None:
        """Data allowed to be served as fresh; None while unavailable.

        This is the never-stale-as-fresh guard: once the failure budget is
        spent, the last good reading must not keep flowing to entities.
        """
        if not self.is_available:
            return None
        return self.data

    async def _async_read_tier(self) -> dict[str, Any]:
        """Read and decode this tier's registers. Subclasses implement.

        Raise GoodWeModbusError on any read/decode failure; the base
        applies the failure budget.
        """
        raise NotImplementedError

    async def _async_update_data(self) -> dict[str, Any]:
        """One tier poll: read, decode, or run the fail-safe."""
        try:
            data = await self._async_read_tier()
        except GoodWeModbusError as err:
            self.consecutive_failures += 1
            _LOGGER.warning(
                "dongle read failed (%d consecutive): %s",
                self.consecutive_failures,
                err,
            )
            retry_after: float | None = None
            if self.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                # Both tiers share one transport; close() is idempotent and
                # the client reconnects lazily on the next read, so either
                # tier may trigger the close.
                await self._client.close()
                retry_after = self._backoff
                self._backoff = min(self._backoff * 2, self._backoff_max)
                _LOGGER.debug(
                    "dongle unavailable; next reconnect attempt in %.1fs",
                    retry_after,
                )
            raise UpdateFailed(
                f"read failed ({self.consecutive_failures} consecutive): {err}",
                retry_after=retry_after,
            ) from err

        self.consecutive_failures = 0
        self._backoff = self._backoff_base
        return data

    async def async_shutdown(self) -> None:
        """Stop coordinator scheduling and close the transport."""
        await super().async_shutdown()
        await self._client.close()

    @callback
    def _async_refresh_finished(self) -> None:
        """Notify listeners once on the transition into unavailable.

        DataUpdateCoordinator skips listener notification when both the
        previous and current update failed. Without this, the transition
        into "unavailable" (3rd consecutive failure) would never reach
        the entities and the last good value would keep being served.
        """
        if self.consecutive_failures == MAX_CONSECUTIVE_FAILURES:
            self.async_update_listeners()


class GoodWeFastCoordinator(GoodWeTierCoordinator):
    """Fast tier (~2 s): power-flow values, exact-address FC03 batches.

    Read plan (three batches per cycle, no block walks):
      * 35181 x4 — battery current (int16 x0.1 A), battery power
        (int32 W, high word first), battery mode (enum)
      * 35137 x4 — inverter power (int32 W), grid exchange (int32 W)
      * 35301 x2 — PV total power (uint32 W)
    """

    def __init__(
        self,
        hass: HomeAssistant,
        client: GoodWeModbusClient,
        config_entry: ConfigEntry | None = None,
        **kwargs: Any,
    ) -> None:
        """Fast tier polls at FAST_SCAN_INTERVAL unless overridden."""
        kwargs.setdefault("scan_interval", FAST_SCAN_INTERVAL)
        super().__init__(hass, client, config_entry=config_entry, **kwargs)

    async def _async_read_tier(self) -> dict[str, Any]:
        """Read the three fast-tier batches and decode every value."""
        # The client guarantees exact payload lengths (short reads raise),
        # so plain offset slicing below is safe.
        #
        # AC block: inverter power (35137, int32) through grid exchange
        # (35139, int32) — 35137..35140 inclusive, derived from the
        # addresses so the read plan can never drift from the constants.
        ac_count = (GRID_EXCHANGE_ADDRESS - INVERTER_POWER_ADDRESS) + 2
        battery = await self._client.read_holding_registers(
            BATTERY_BLOCK_ADDRESS, BATTERY_BLOCK_COUNT
        )
        ac = await self._client.read_holding_registers(
            INVERTER_POWER_ADDRESS, ac_count
        )
        pv = await self._client.read_holding_registers(PV_POWER_ADDRESS, 2)

        # Offsets within the battery block 35181..35184:
        #   +0 current (int16 x0.1 A), +1..+2 power (int32 W), +3 mode.
        current_off = BATTERY_CURRENT_ADDRESS - BATTERY_BLOCK_ADDRESS
        power_off = BATTERY_POWER_ADDRESS - BATTERY_BLOCK_ADDRESS
        mode_off = BATTERY_MODE_ADDRESS - BATTERY_BLOCK_ADDRESS
        # Offset of grid exchange within the AC block 35137..35140.
        grid_off = GRID_EXCHANGE_ADDRESS - INVERTER_POWER_ADDRESS
        return {
            DATA_KEY_BATTERY_CURRENT: int16_scaled(
                battery[current_off : current_off + 1], BATTERY_CURRENT_SCALE
            ),
            DATA_KEY_BATTERY_POWER: int32_signed(
                battery[power_off : power_off + 2]
            ),
            DATA_KEY_BATTERY_MODE: enum_label(battery[mode_off], BATTERY_MODES),
            # AC block 35137..35140: inverter power (int32) then grid
            # exchange (int32).
            DATA_KEY_INVERTER_POWER: int32_signed(ac[0:grid_off]),
            DATA_KEY_GRID_EXCHANGE: int32_signed(ac[grid_off : grid_off + 2]),
            DATA_KEY_PV_POWER: uint32(pv),
        }


class GoodWeSlowCoordinator(GoodWeTierCoordinator):
    """Slow tier (~10 s, independently configurable).

    Carries SOC, work mode and (ticket #4) the remaining telemetry:
    PV strings + MPPT powers, per-phase V/I/freq/power, load powers
    (raw-only), meter energy/power/V/I and BMS detail. Every group is
    one exact-address FC03 batch (ADR-0002: no block walks, FC04
    dead); block spans derive from the address constants so the read
    plan cannot drift.

    Read plan (one cycle, in order):
      * 35001 x1   — rated power (RAW-ONLY uint16)
      * 35103 x16  — PV block: PV1-4 V/I (x0.1), MPPT1-4 power (uint32 W)
      * 35121 x15  — per-phase block: R/S/T V (x0.1), I (x0.1),
                     freq (x0.01), power (int32 W)
      * 35169 x4   — backup + total load power (RAW-ONLY int32)
      * 35187 x1   — inverter work mode (enum)
      * 36015 x12  — meter block: energy sell/buy (float32), power
                     R/S/T/total (int32 W)
      * 36052 x6   — meter V/I R/S/T (x0.1)
      * 37004 x5   — BMS block: max charge/discharge current (RAW-ONLY),
                     SOC (validated 0..100), SOH (%)
      * 37076 x1   — BMS rated capacity (RAW-ONLY uint16)
      * 37080 x2   — BMS power (RAW-ONLY)

    SOC validation is unchanged: an out-of-range SOC (e.g. the 0xFFFF
    fill sentinel) raises GoodWeModbusError and spends the tier's
    failure budget like any read failure.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        client: GoodWeModbusClient,
        config_entry: ConfigEntry | None = None,
        **kwargs: Any,
    ) -> None:
        """Slow tier polls at SLOW_SCAN_INTERVAL unless overridden."""
        kwargs.setdefault("scan_interval", SLOW_SCAN_INTERVAL)
        super().__init__(hass, client, config_entry=config_entry, **kwargs)

    async def _async_read_tier(self) -> dict[str, Any]:
        """Read every slow-tier batch and decode all values."""
        # The client guarantees exact payload lengths (short reads
        # raise), so plain offset slicing below is safe. Offsets within
        # each block derive from the address constants.
        rated = await self._client.read_holding_registers(
            RATED_POWER_ADDRESS, 1
        )
        pv = await self._client.read_holding_registers(
            PV_BLOCK_ADDRESS, PV_BLOCK_COUNT
        )
        phase = await self._client.read_holding_registers(
            PER_PHASE_BLOCK_ADDRESS, PER_PHASE_BLOCK_COUNT
        )
        load = await self._client.read_holding_registers(
            LOAD_BLOCK_ADDRESS, LOAD_BLOCK_COUNT
        )
        mode = await self._client.read_holding_registers(
            WORK_MODE_ADDRESS, 1
        )
        meter = await self._client.read_holding_registers(
            METER_BLOCK_ADDRESS, METER_BLOCK_COUNT
        )
        meter_vi = await self._client.read_holding_registers(
            METER_VI_BLOCK_ADDRESS, METER_VI_BLOCK_COUNT
        )
        bms = await self._client.read_holding_registers(
            BMS_BLOCK_ADDRESS, BMS_BLOCK_COUNT
        )
        capacity = await self._client.read_holding_registers(
            BMS_RATED_CAPACITY_ADDRESS, 1
        )
        bms_power = await self._client.read_holding_registers(
            BMS_POWER_ADDRESS, 2
        )

        def off(addr: int, block_addr: int) -> int:
            """Offset of `addr` within the block starting at block_addr."""
            return addr - block_addr

        # PV block 35103..35118: V/I are U16 x0.1 (verified scales;
        # int16_scaled's signed reading is equivalent for the values
        # these registers can physically hold), MPPT powers U32 W.
        def pv_at(addr: int, width: int = 1) -> list[int]:
            p_off = off(addr, PV_BLOCK_ADDRESS)
            return pv[p_off : p_off + width]

        pv_data = {
            DATA_KEY_PV1_VOLTAGE: int16_scaled(
                pv_at(PV1_VOLTAGE_ADDRESS), VOLTAGE_SCALE
            ),
            DATA_KEY_PV1_CURRENT: int16_scaled(
                pv_at(PV1_CURRENT_ADDRESS), CURRENT_SCALE
            ),
            DATA_KEY_MPPT1_POWER: uint32(pv_at(MPPT1_POWER_ADDRESS, 2)),
            DATA_KEY_PV2_VOLTAGE: int16_scaled(
                pv_at(PV2_VOLTAGE_ADDRESS), VOLTAGE_SCALE
            ),
            DATA_KEY_PV2_CURRENT: int16_scaled(
                pv_at(PV2_CURRENT_ADDRESS), CURRENT_SCALE
            ),
            DATA_KEY_MPPT2_POWER: uint32(pv_at(MPPT2_POWER_ADDRESS, 2)),
            DATA_KEY_PV3_VOLTAGE: int16_scaled(
                pv_at(PV3_VOLTAGE_ADDRESS), VOLTAGE_SCALE
            ),
            DATA_KEY_PV3_CURRENT: int16_scaled(
                pv_at(PV3_CURRENT_ADDRESS), CURRENT_SCALE
            ),
            DATA_KEY_MPPT3_POWER: uint32(pv_at(MPPT3_POWER_ADDRESS, 2)),
            DATA_KEY_PV4_VOLTAGE: int16_scaled(
                pv_at(PV4_VOLTAGE_ADDRESS), VOLTAGE_SCALE
            ),
            DATA_KEY_PV4_CURRENT: int16_scaled(
                pv_at(PV4_CURRENT_ADDRESS), CURRENT_SCALE
            ),
            DATA_KEY_MPPT4_POWER: uint32(pv_at(MPPT4_POWER_ADDRESS, 2)),
        }

        # Per-phase block 35121..35135: V/I x0.1, freq x0.01, power
        # int32 W. Single-phase install: S/T read 0 and stay 0.
        phase_data = {}
        for phase_key, v_addr, i_addr, f_addr, p_addr in (
            ("r", R_PHASE_VOLTAGE_ADDRESS, R_PHASE_CURRENT_ADDRESS,
             R_PHASE_FREQUENCY_ADDRESS, R_PHASE_POWER_ADDRESS),
            ("s", S_PHASE_VOLTAGE_ADDRESS, S_PHASE_CURRENT_ADDRESS,
             S_PHASE_FREQUENCY_ADDRESS, S_PHASE_POWER_ADDRESS),
            ("t", T_PHASE_VOLTAGE_ADDRESS, T_PHASE_CURRENT_ADDRESS,
             T_PHASE_FREQUENCY_ADDRESS, T_PHASE_POWER_ADDRESS),
        ):
            v_off = off(v_addr, PER_PHASE_BLOCK_ADDRESS)
            phase_data[f"phase_{phase_key}_voltage"] = int16_scaled(
                phase[v_off : v_off + 1], VOLTAGE_SCALE
            )
            i_off = off(i_addr, PER_PHASE_BLOCK_ADDRESS)
            phase_data[f"phase_{phase_key}_current"] = int16_scaled(
                phase[i_off : i_off + 1], CURRENT_SCALE
            )
            f_off = off(f_addr, PER_PHASE_BLOCK_ADDRESS)
            phase_data[f"phase_{phase_key}_frequency"] = int16_scaled(
                phase[f_off : f_off + 1], FREQUENCY_SCALE
            )
            p_off = off(p_addr, PER_PHASE_BLOCK_ADDRESS)
            phase_data[f"phase_{phase_key}_power"] = int32_signed(
                phase[p_off : p_off + 2]
            )

        # Load block 35169..35172: RAW-ONLY (conventions contradict the
        # power balance); official S32 signedness is a protocol fact.
        backup_off = off(BACKUP_LOAD_POWER_ADDRESS, LOAD_BLOCK_ADDRESS)
        total_off = off(TOTAL_LOAD_POWER_ADDRESS, LOAD_BLOCK_ADDRESS)

        # Meter block 36015..36026: energy totals float32 (anomaly:
        # observed 0.0/0.0 not accumulating — flagged in the entity
        # description), powers int32 W.
        sell_off = off(METER_ENERGY_SELL_ADDRESS, METER_BLOCK_ADDRESS)
        buy_off = off(METER_ENERGY_BUY_ADDRESS, METER_BLOCK_ADDRESS)
        meter_power_offs = {
            DATA_KEY_METER_POWER_R: off(METER_POWER_R_ADDRESS, METER_BLOCK_ADDRESS),
            DATA_KEY_METER_POWER_S: off(METER_POWER_S_ADDRESS, METER_BLOCK_ADDRESS),
            DATA_KEY_METER_POWER_T: off(METER_POWER_T_ADDRESS, METER_BLOCK_ADDRESS),
            DATA_KEY_METER_POWER_TOTAL: off(
                METER_POWER_TOTAL_ADDRESS, METER_BLOCK_ADDRESS
            ),
        }

        # Meter V/I block 36052..36057: U16 x0.1.
        def vi_at(addr: int) -> list[int]:
            v_off = off(addr, METER_VI_BLOCK_ADDRESS)
            return meter_vi[v_off : v_off + 1]

        meter_vi_data = {
            DATA_KEY_METER_VOLTAGE_R: int16_scaled(
                vi_at(METER_VOLTAGE_R_ADDRESS), VOLTAGE_SCALE
            ),
            DATA_KEY_METER_VOLTAGE_S: int16_scaled(
                vi_at(METER_VOLTAGE_S_ADDRESS), VOLTAGE_SCALE
            ),
            DATA_KEY_METER_VOLTAGE_T: int16_scaled(
                vi_at(METER_VOLTAGE_T_ADDRESS), VOLTAGE_SCALE
            ),
            DATA_KEY_METER_CURRENT_R: int16_scaled(
                vi_at(METER_CURRENT_R_ADDRESS), CURRENT_SCALE
            ),
            DATA_KEY_METER_CURRENT_S: int16_scaled(
                vi_at(METER_CURRENT_S_ADDRESS), CURRENT_SCALE
            ),
            DATA_KEY_METER_CURRENT_T: int16_scaled(
                vi_at(METER_CURRENT_T_ADDRESS), CURRENT_SCALE
            ),
        }

        # BMS block 37004..37008: max currents RAW-ONLY (official U16
        # scale 1 A is implausible at the observed 471/489), SOC rides
        # the block (unchanged 0..100 validation), SOH plain percent.
        def bms_at(addr: int) -> list[int]:
            b_off = off(addr, BMS_BLOCK_ADDRESS)
            return bms[b_off : b_off + 1]

        soc = bms[off(SOC_ADDRESS, BMS_BLOCK_ADDRESS)]
        if not SOC_MIN_PERCENT <= soc <= SOC_MAX_PERCENT:
            raise GoodWeModbusError(f"SOC @{SOC_ADDRESS} out of range: {soc}")

        return {
            DATA_KEY_RATED_POWER_RAW: raw_value(rated),
            **pv_data,
            **phase_data,
            DATA_KEY_LOAD_BACKUP_RAW: raw_value(
                load[backup_off : backup_off + 2], signed=True
            ),
            DATA_KEY_LOAD_TOTAL_RAW: raw_value(
                load[total_off : total_off + 2], signed=True
            ),
            DATA_KEY_SOC: soc,
            DATA_KEY_WORK_MODE: enum_label(mode[0], WORK_MODES),
            DATA_KEY_METER_ENERGY_SELL: float32(
                meter[sell_off : sell_off + 2]
            ),
            DATA_KEY_METER_ENERGY_BUY: float32(meter[buy_off : buy_off + 2]),
            **{
                key: int32_signed(meter[p_off : p_off + 2])
                for key, p_off in meter_power_offs.items()
            },
            **meter_vi_data,
            DATA_KEY_BMS_MAX_CHARGE_CURRENT_RAW: raw_value(
                bms_at(BMS_MAX_CHARGE_CURRENT_ADDRESS)
            ),
            DATA_KEY_BMS_MAX_DISCHARGE_CURRENT_RAW: raw_value(
                bms_at(BMS_MAX_DISCHARGE_CURRENT_ADDRESS)
            ),
            DATA_KEY_BMS_SOH: bms[off(BMS_SOH_ADDRESS, BMS_BLOCK_ADDRESS)],
            DATA_KEY_BMS_RATED_CAPACITY_RAW: raw_value(capacity),
            # RAW-ONLY: official type U32 kept (unsigned); the signed
            # reading of the observed words is plausible but the
            # official map contradicts it — unconfirmed, ships raw.
            DATA_KEY_BMS_POWER_RAW: raw_value(bms_power),
        }


# Backwards-compatible alias: ticket #1 called the single coordinator
# "GoodWeEhaCoordinator". SOC now lives on the slow tier.
GoodWeEhaCoordinator = GoodWeSlowCoordinator


@dataclass
class GoodWeEhaRuntimeData:
    """What the config entry carries at runtime: one client, two tiers.

    Both tiers share ONE Modbus TCP client (a single connection to the
    dongle; the client serializes reads with its lock).
    """

    client: GoodWeModbusClient
    fast: GoodWeFastCoordinator
    slow: GoodWeSlowCoordinator

    async def async_shutdown(self) -> None:
        """Stop both tiers and close the shared transport."""
        await self.fast.async_shutdown()
        await self.slow.async_shutdown()
        await self.client.close()


type GoodWeEhaConfigEntry = ConfigEntry[GoodWeEhaRuntimeData]