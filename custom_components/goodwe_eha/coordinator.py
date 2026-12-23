"""Two-tier coordinators for the GoodWe EHA G20 local integration.

Fast tier (~2 s, ``GoodWeFastCoordinator``): second-scale-changing
power-flow values only — battery power/current/mode, PV power, inverter
power, grid exchange — read as exact-address FC03 batches (ADR-0002:
no block walks, FC04 dead).

Slow tier (~10 s, independently configurable, ``GoodWeSlowCoordinator``):
state of charge (re-tiered from fast by the ticket #2 amendment — SOC
moves on the order of percent per minute), inverter work mode, the
ticket #4 telemetry groups (PV strings/MPPT, per-phase, loads, meter
detail, BMS detail), and the ticket #5 config/status registers.

Diagnostic tier (``GoodWeDiagnosticCoordinator``, ticket #5): the
undocumented regions 48901–49014 / 60001–60255, exposed as exactly the
35 addresses that moved during the 2026-12-21 multi-sample capture. It
is isolated from the slow tier's failure budget (per the ticket #5 note
below, now implemented) so firmware drift in unverified regions never
blanks core telemetry or SOC. Same ~10 s cadence as the slow tier; its
entities are disabled by default.

Fail-safe (per tier): after ``MAX_CONSECUTIVE_FAILURES`` (3) consecutive
read failures the tier goes unavailable and backs off. Only transport
errors (connect/timeout/short payload) close the shared client — a
register-level protocol error on one tier never tears down the other
tier's live TCP socket. Stale values are never served as fresh —
``serveable_data`` is None while unavailable. Each tier keeps its own
failure budget and distinct logger/coordinator name.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .control import ControlWritePath
from .const import (
    BACKUP_LOAD_POWER_ADDRESS,
    BATTERY_BLOCK_ADDRESS,
    BATTERY_BLOCK_COUNT,
    BATTERY_CAPACITY_CONFIG_ADDRESS,
    BATTERY_CURRENT_ADDRESS,
    BATTERY_CURRENT_SCALE,
    BATTERY_MIN_SOC_CONFIG_ADDRESS,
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
    DIAGNOSTIC_READ_PLAN,
    EMS_FALLBACK_MODE_ADDRESS,
    EMS_FALLBACK_MODES,
    EMS_MODES,
    EMS_MODE_A_ADDRESS,
    EMS_MODE_B_ADDRESS,
    EMS_POWER_SET_A_ADDRESS,
    EMS_POWER_SET_B_ADDRESS,
    ENABLED_DISABLED,
    EXPORT_LIMIT_A_ADDRESS,
    EXPORT_LIMIT_B_ADDRESS,
    EXPORT_LIMIT_ENABLE_A_ADDRESS,
    EXPORT_LIMIT_ENABLE_B_ADDRESS,
    FAST_CHARGE_ENABLE_ADDRESS,
    FAST_CHARGE_STOP_SOC_ADDRESS,
    FAST_SCAN_INTERVAL,
    FREQUENCY_SCALE,
    GRID_EXCHANGE_ADDRESS,
    INVERTER_POWER_ADDRESS,
    LOAD_BLOCK_ADDRESS,
    LOAD_BLOCK_COUNT,
    MAX_CONSECUTIVE_FAILURES,
    MAX_GRID_CHARGE_POWER_ADDRESS,
    METER_BLOCK_ADDRESS,
    METER_BLOCK_COUNT,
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
    ON_OFF,
    PARALLEL_STRONG_CHARGE_ADDRESS,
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
    PV_ENERGY_BLOCK_ADDRESS,
    PV_ENERGY_BLOCK_COUNT,
    # Ticket #36 (T15) expanded telemetry
    AC_APPARENT_POWER_ADDRESS,
    AC_REACTIVE_POWER_ADDRESS,
    BATTERY1_VOLTAGE_ADDRESS,
    BATTERY_ALLOW_WH_BLOCK_ADDRESS,
    # Ticket #39 (T16) energy-counter family + Ticket #40 (T17) temps
    # (35199/35202 day-sell/day-buy retired 2026-12-23, #33 amended
    # scope — the batch is still read for 35203..35211 only)
    ENERGY_CHARGE_DAY_ADDRESS,
    ENERGY_CHARGE_TOTAL_ADDRESS,
    ENERGY_COUNTER_BLOCK_ADDRESS,
    ENERGY_COUNTER_BLOCK_COUNT,
    ENERGY_DISCHARGE_DAY_ADDRESS,
    ENERGY_DISCHARGE_TOTAL_ADDRESS,
    ENERGY_LOAD_DAY_ADDRESS,
    ENERGY_LOAD_TOTAL_ADDRESS,
    INVERTER_AIR_TEMPERATURE_ADDRESS,
    INVERTER_HEATSINK_TEMPERATURE_ADDRESS,
    INVERTER_MODULE_TEMPERATURE_ADDRESS,
    INVERTER_TEMP_BLOCK_ADDRESS,
    INVERTER_TEMP_BLOCK_COUNT,
    HOUR_TOTAL_ADDRESS,
    ISO_VALUE_ADDRESS,
    MAX_PV_POWER_ADDRESS,
    METER_FREQUENCY_ADDRESS,
    METER_POWER_FACTOR_BLOCK_ADDRESS,
    METER_TOTAL_APPARENT_ADDRESS,
    METER_TOTAL_REACTIVE_ADDRESS,
    MPPT_CURRENT_BLOCK_ADDRESS,
    PHASE_VAR_BLOCK_ADDRESS,
    RSSI_ADDRESS,
    SAFETY_COUNTRY_ADDRESS,
    WARNING_CODE_ADDRESS,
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
    SOH_MAX_PERCENT,
    SOH_MIN_PERCENT,
    S_PHASE_CURRENT_ADDRESS,
    S_PHASE_FREQUENCY_ADDRESS,
    S_PHASE_POWER_ADDRESS,
    S_PHASE_VOLTAGE_ADDRESS,
    TOU_MASTER_SWITCH_ADDRESS,
    TOU_SLOT_TABLE_ADDRESS,
    TOU_TABLE_READ_COUNT,
    TOTAL_LOAD_POWER_ADDRESS,
    T_PHASE_CURRENT_ADDRESS,
    T_PHASE_FREQUENCY_ADDRESS,
    T_PHASE_POWER_ADDRESS,
    T_PHASE_VOLTAGE_ADDRESS,
    PV_ENERGY_SCALE,
    ENERGY_COUNTER_SCALE,
    POWER_FACTOR_SCALE,
    TEMPERATURE_SCALE,
    VOLTAGE_SCALE,
    WORK_MODES,
    WORK_MODE_ADDRESS,
    WORK_MODE_SETTING_ADDRESS,
    WORK_MODE_SETTINGS,
)
from .decode import (
    enum_label,
    int16_scaled,
    int16_signed,
    int32_signed,
    raw_value,
    uint16,
    uint16_scaled,
    uint32,
    uint32_scaled,
)
from .grid_energy import GridEnergyIntegrator
from .modbus import (
    GoodWeModbusClient,
    GoodWeModbusError,
    GoodWeProtocolError,
    GoodWeTransportError,
)
from .tou import decode_slot_table

if TYPE_CHECKING:  # pragma: no cover — cycle-free: sensor/switch/watchdog import coordinator, never the reverse
    from .sensor import TouSensorManager
    from .switch import TouSwitchManager
    from .watchdog import TouWatchdogBridge

_LOGGER = logging.getLogger(__name__)

# Data keys — the sensor platform maps these to entities.
DATA_KEY_BATTERY_POWER = "battery_power"
DATA_KEY_BATTERY_CURRENT = "battery_current"
DATA_KEY_BATTERY_MODE = "battery_mode"
DATA_KEY_PV_POWER = "pv_power"
# Ticket #34: PV energy counters (35191 E-Total / 35193 E-Day, U32 x0.1 kWh)
DATA_KEY_PV_ENERGY_TOTAL = "pv_energy_total"
DATA_KEY_PV_ENERGY_DAY = "pv_energy_day"
# Ticket #36 (T15): expanded read-only telemetry data keys
DATA_KEY_MAX_PV_POWER = "max_pv_power"
DATA_KEY_AC_REACTIVE_POWER = "ac_reactive_power"
DATA_KEY_AC_APPARENT_POWER = "ac_apparent_power"
DATA_KEY_BATTERY1_VOLTAGE = "battery1_voltage"
DATA_KEY_WARNING_CODE_RAW = "warning_code_raw"
DATA_KEY_SAFETY_COUNTRY_RAW = "safety_country_raw"
DATA_KEY_HOUR_TOTAL = "hour_total"
DATA_KEY_MPPT1_CURRENT = "mppt1_current"
DATA_KEY_MPPT2_CURRENT = "mppt2_current"
DATA_KEY_MPPT3_CURRENT = "mppt3_current"
DATA_KEY_MPPT4_CURRENT = "mppt4_current"
DATA_KEY_INVERTER_REACTIVE_POWER_R = "inverter_reactive_power_r"
DATA_KEY_INVERTER_REACTIVE_POWER_S = "inverter_reactive_power_s"
DATA_KEY_INVERTER_REACTIVE_POWER_T = "inverter_reactive_power_t"
DATA_KEY_INVERTER_APPARENT_POWER_R = "inverter_apparent_power_r"
DATA_KEY_INVERTER_APPARENT_POWER_S = "inverter_apparent_power_s"
DATA_KEY_INVERTER_APPARENT_POWER_T = "inverter_apparent_power_t"
DATA_KEY_ISO_VALUE_RAW = "iso_value_raw"
DATA_KEY_RSSI_RAW = "rssi_raw"
DATA_KEY_METER_POWER_FACTOR_R = "meter_power_factor_r"
DATA_KEY_METER_POWER_FACTOR_S = "meter_power_factor_s"
DATA_KEY_METER_POWER_FACTOR_T = "meter_power_factor_t"
DATA_KEY_METER_POWER_FACTOR_TOTAL = "meter_power_factor_total"
DATA_KEY_METER_FREQUENCY = "meter_frequency"
DATA_KEY_METER_TOTAL_REACTIVE_POWER = "meter_total_reactive_power"
DATA_KEY_METER_TOTAL_APPARENT_POWER = "meter_total_apparent_power"
DATA_KEY_BATTERY_CHARGE_ALLOWANCE_RAW = "battery_charge_allowance_raw"
DATA_KEY_BATTERY_DISCHARGE_ALLOWANCE_RAW = "battery_discharge_allowance_raw"
# Ticket #39 (T16): energy-counter family 35199..35211 (x0.1 kWh).
# Day-sell/day-buy (35199/35202) retired 2026-12-23 (#33 amended
# scope) — wrong vs the GoodWe app; grid totals are derived instead.
DATA_KEY_LOAD_ENERGY_TOTAL = "load_energy_total"
DATA_KEY_LOAD_ENERGY_DAY = "load_energy_day"
DATA_KEY_BATTERY_CHARGE_ENERGY_TOTAL = "battery_charge_energy_total"
DATA_KEY_BATTERY_CHARGE_ENERGY_DAY = "battery_charge_energy_day"
DATA_KEY_BATTERY_DISCHARGE_ENERGY_TOTAL = "battery_discharge_energy_total"
DATA_KEY_BATTERY_DISCHARGE_ENERGY_DAY = "battery_discharge_energy_day"
# Ticket #40 (T17): inverter temperatures (S16 x0.1 C, 35174..35176)
DATA_KEY_INVERTER_AIR_TEMPERATURE = "inverter_air_temperature"
DATA_KEY_INVERTER_MODULE_TEMPERATURE = "inverter_module_temperature"
DATA_KEY_INVERTER_HEATSINK_TEMPERATURE = "inverter_heatsink_temperature"
DATA_KEY_INVERTER_POWER = "inverter_power"
DATA_KEY_GRID_EXCHANGE = "grid_exchange"
# Ticket #33 amended scope: DERIVED cumulative grid totals (kWh),
# integrated from DATA_KEY_GRID_EXCHANGE every fast cycle
# (grid_energy.py). Not register-backed.
DATA_KEY_GRID_EXPORT_TOTAL = "grid_export_total"
DATA_KEY_GRID_IMPORT_TOTAL = "grid_import_total"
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
DATA_KEY_LOAD_BACKUP_POWER = "load_backup_power"
DATA_KEY_LOAD_TOTAL_RAW = "load_total_power_raw"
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
DATA_KEY_BMS_POWER = "bms_power"

# Ticket #5 config/status keys (slow tier, read-only sensors; observed
# values 2026-12-21, vault Appendix A.2/A.4). The raw-only register
# carries the "_raw" suffix (GLOSSARY); every other config key decodes
# per confirmed official-map type/unit.
DATA_KEY_EMS_MODE_A = "ems_mode_a"
DATA_KEY_EMS_POWER_SET_A = "ems_power_set_a"
DATA_KEY_EXPORT_LIMIT_ENABLE_A = "export_limit_enable_a"
DATA_KEY_EXPORT_LIMIT_A = "export_limit_a"
DATA_KEY_WORK_MODE_SETTING = "work_mode_setting"
DATA_KEY_EMS_FALLBACK_MODE = "ems_fallback_mode"
DATA_KEY_EXPORT_LIMIT_ENABLE_B = "export_limit_enable_b"
DATA_KEY_EXPORT_LIMIT_B = "export_limit_b"
DATA_KEY_EMS_MODE_B = "ems_mode_b"
DATA_KEY_EMS_POWER_SET_B = "ems_power_set_b"
DATA_KEY_FAST_CHARGE_ENABLE = "fast_charge_enable"
DATA_KEY_FAST_CHARGE_ENABLE_RAW = "fast_c..._raw"
DATA_KEY_FAST_CHARGE_STOP_SOC = "fast_charge_stop_soc"
DATA_KEY_TOU_MASTER_SWITCH = "tou_master_switch"
# Ticket #16 read-back: the decoded 8-group TOU slot table plus the two
# raw-only config registers (47606/47616 — per-mille scale claimed by
# sources but never field-cross-checked; GLOSSARY raw-only rule).
DATA_KEY_TOU_SLOTS = "tou_slots"
DATA_KEY_MAX_GRID_CHARGE_POWER_RAW = "max_grid_charge_power_raw"
DATA_KEY_PARALLEL_STRONG_CHARGE_RAW = "parallel_strong_charge_raw"
DATA_KEY_BATTERY_CAPACITY_CONFIG_RAW = "battery_capacity_config_raw"
DATA_KEY_BATTERY_MIN_SOC_CONFIG = "battery_min_soc_config"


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
        name: str = DOMAIN,
        owns_client: bool = True,
    ) -> None:
        """Set up a tier coordinator with fail-safe reconnect tuning."""
        super().__init__(
            hass,
            _LOGGER,
            name=name,
            config_entry=config_entry,
            update_interval=timedelta(seconds=scan_interval),
        )
        self._client = client
        self._owns_client = owns_client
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
        except Exception as err:
            self.consecutive_failures += 1
            if isinstance(err, GoodWeModbusError):
                _LOGGER.warning(
                    "%s: dongle read failed (%d consecutive): %s",
                    self.name,
                    self.consecutive_failures,
                    err,
                )
            else:
                _LOGGER.exception(
                    "%s: unexpected error reading dongle (%d consecutive)",
                    self.name,
                    self.consecutive_failures,
                )
            retry_after: float | None = None
            if self.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                # Only transport failures indicate a broken/desynced TCP
                # stream; register-level protocol errors must not tear
                # down the socket shared with the other tier.
                if isinstance(err, GoodWeTransportError):
                    await self._client.close()
                retry_after = self._backoff
                self._backoff = min(self._backoff * 2, self._backoff_max)
                _LOGGER.debug(
                    "%s: dongle unavailable; next reconnect attempt in %.1fs",
                    self.name,
                    retry_after,
                )
            raise UpdateFailed(
                f"{self.name}: read failed ({self.consecutive_failures} consecutive): {err}",
                retry_after=retry_after,
            ) from err

        self.consecutive_failures = 0
        self._backoff = self._backoff_base
        return data

    async def async_shutdown(self) -> None:
        """Stop coordinator scheduling and close the transport if owned."""
        await super().async_shutdown()
        if self._owns_client:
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

    Ticket #33 amended scope: when a ``GridEnergyIntegrator`` is wired
    (grid_energy.py), every successful cycle also feeds the decoded
    grid-exchange watts into it and injects the two DERIVED cumulative
    totals (``grid_export_total`` / ``grid_import_total``, kWh) into
    the tier data. A failed cycle never feeds — the integrator's gap
    rule covers outages honestly.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        client: GoodWeModbusClient,
        config_entry: ConfigEntry | None = None,
        grid_integrator: GridEnergyIntegrator | None = None,
        **kwargs: Any,
    ) -> None:
        """Fast tier polls at FAST_SCAN_INTERVAL unless overridden."""
        kwargs.setdefault("name", f"{DOMAIN}_fast")
        kwargs.setdefault("scan_interval", FAST_SCAN_INTERVAL)
        super().__init__(hass, client, config_entry=config_entry, **kwargs)
        self._grid_integrator = grid_integrator

    async def _async_read_tier(self) -> dict[str, Any]:
        """Read the three fast-tier batches and decode every value."""
        # The client guarantees exact payload lengths (short reads raise),
        # so plain offset slicing below is safe.
        #
        # AC block: inverter power (35137, int32) through grid exchange
        # (35139, int32) — 35137..35140 inclusive, derived from the
        # addresses so the read plan can never drift from the constants.
        ac_count = (GRID_EXCHANGE_ADDRESS - INVERTER_POWER_ADDRESS) + 2
        try:
            battery = await self._client.read_holding_registers(
                BATTERY_BLOCK_ADDRESS, BATTERY_BLOCK_COUNT
            )
            ac = await self._client.read_holding_registers(
                INVERTER_POWER_ADDRESS, ac_count
            )
            pv = await self._client.read_holding_registers(PV_POWER_ADDRESS, 2)
        except Exception:
            # Ticket #33 amended scope: a failed cycle saw UNKNOWN power —
            # drop the integrator's delta-time reference so the next
            # successful feed baselines instead of integrating across
            # the failure window. Re-raise untouched: the base class
            # applies the failure budget.
            if self._grid_integrator is not None:
                self._grid_integrator.rebaseline()
            raise

        # Offsets within the battery block 35181..35184:
        #   +0 current (int16 x0.1 A), +1..+2 power (int32 W), +3 mode.
        current_off = BATTERY_CURRENT_ADDRESS - BATTERY_BLOCK_ADDRESS
        power_off = BATTERY_POWER_ADDRESS - BATTERY_BLOCK_ADDRESS
        mode_off = BATTERY_MODE_ADDRESS - BATTERY_BLOCK_ADDRESS
        # Offset of grid exchange within the AC block 35137..35140.
        grid_off = GRID_EXCHANGE_ADDRESS - INVERTER_POWER_ADDRESS
        data = {
            DATA_KEY_BATTERY_CURRENT: int16_scaled(
                battery[current_off : current_off + 1], BATTERY_CURRENT_SCALE
            ),
            DATA_KEY_BATTERY_POWER: int32_signed(
                battery[power_off : power_off + 2]
            ),
            DATA_KEY_BATTERY_MODE: enum_label(battery[mode_off], BATTERY_MODES),
            # AC block 35137..35140: inverter power (int32) then grid
            # exchange (int32).
            DATA_KEY_INVERTER_POWER: int32_signed(ac[0:2]),
            DATA_KEY_GRID_EXCHANGE: int32_signed(ac[grid_off : grid_off + 2]),
            DATA_KEY_PV_POWER: uint32(pv),
        }

        # Ticket #33 amended scope: derive the cumulative grid totals.
        # Feed ONLY on a successful decode (unreachable on a read
        # failure — the exception propagates first and the integrator
        # has already rebaselined), so tier outages become honest
        # baselines, never fabricated energy.
        if self._grid_integrator is not None:
            integrator = self._grid_integrator
            integrator.feed(int(data[DATA_KEY_GRID_EXCHANGE]))
            await integrator.async_maybe_save()
            data[DATA_KEY_GRID_EXPORT_TOTAL] = integrator.export_kwh
            data[DATA_KEY_GRID_IMPORT_TOTAL] = integrator.import_kwh
        return data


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
      * 35169 x4   — backup load power (S32 W, promoted) + total load power (RAW-ONLY int32)
      * 35187 x1   — inverter work mode (enum)
      * 36015 x12  — meter block: power R/S/T/total (int32 W); the
                     float32 energy totals 36015/36017 are dead on this
                     firmware and retired (#33) — never decoded
      * 36052 x6   — meter V/I R/S/T (x0.1)
      * 37004 x5   — BMS block: max charge/discharge current (RAW-ONLY),
                     SOC (validated 0..100), SOH (%)
      * 37076 x1   — BMS rated capacity (RAW-ONLY uint16)
      * 37080 x2   — BMS power (S32 W, promoted)

    Ticket #5 config/status batches (read-only; exact addresses only,
    every address answered the 2026-12-21 field scan or documented-map
    probe):
      * 42000 x3   — EMS mode A (enum) + EMS setpoint A (uint32 W)
      * 42003 x3   — export limit enable A (enum) + limit A (int32 W)
      * 47000 x1   — work-mode setting (enum)
      * 47505 x1   — EMS fallback mode (enum)
      * 47509 x4   — export limit enable/value B + EMS mode/setpoint B
      * 47545 x2   — fast-charge enable (enum) + stop SOC (uint16 %)
      * 47612 x1   — TOU master switch (enum)
      * 45350 x1   — battery capacity config (RAW-ONLY)
      * 45356 x1   — battery min-SOC config (uint16 %)
      * 47547 x48  — TOU slot table, 8 groups x 6 (ticket #16 read-back;
                     decoded to SlotGroup list — summary sensors + watchdog)
      * 47606 x1   — max grid-charge power (RAW-ONLY, ticket #16)
      * 47616 x1   — parallel strong-charge (RAW-ONLY, ticket #16)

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
        kwargs.setdefault("name", f"{DOMAIN}_slow")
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
        pv_energy = await self._client.read_holding_registers(
            PV_ENERGY_BLOCK_ADDRESS, PV_ENERGY_BLOCK_COUNT
        )
        # Ticket #36 (T15): expanded read-only telemetry batches.
        max_pv = await self._client.read_holding_registers(
            MAX_PV_POWER_ADDRESS, 2
        )
        ac_var = await self._client.read_holding_registers(
            AC_REACTIVE_POWER_ADDRESS, 4
        )
        batt_v = await self._client.read_holding_registers(
            BATTERY1_VOLTAGE_ADDRESS, 1
        )
        warn = await self._client.read_holding_registers(
            WARNING_CODE_ADDRESS, 2
        )
        mppt_i = await self._client.read_holding_registers(
            MPPT_CURRENT_BLOCK_ADDRESS, 4
        )
        phase_var = await self._client.read_holding_registers(
            PHASE_VAR_BLOCK_ADDRESS, 12
        )
        iso = await self._client.read_holding_registers(
            ISO_VALUE_ADDRESS, 1
        )
        # 35368 BMS temperature + 36003 meter connect status reads
        # REMOVED 2026-12-23 (#33 amended scope, owner decision).
        rssi = await self._client.read_holding_registers(
            RSSI_ADDRESS, 1
        )
        meter_pf = await self._client.read_holding_registers(
            METER_POWER_FACTOR_BLOCK_ADDRESS, 4
        )
        meter_f = await self._client.read_holding_registers(
            METER_FREQUENCY_ADDRESS, 1
        )
        meter_var = await self._client.read_holding_registers(
            METER_TOTAL_REACTIVE_ADDRESS, 2
        )
        meter_va = await self._client.read_holding_registers(
            METER_TOTAL_APPARENT_ADDRESS, 2
        )
        batt_allow = await self._client.read_holding_registers(
            BATTERY_ALLOW_WH_BLOCK_ADDRESS, 4
        )
        # Ticket #39 (T16) + Ticket #40 (T17): energy-counter family
        # 35199..35211 and inverter temps 35174..35176 — both field-
        # probed 2026-12-23 (read-only, unit 247).
        energy_counters = await self._client.read_holding_registers(
            ENERGY_COUNTER_BLOCK_ADDRESS, ENERGY_COUNTER_BLOCK_COUNT
        )
        temps = await self._client.read_holding_registers(
            INVERTER_TEMP_BLOCK_ADDRESS, INVERTER_TEMP_BLOCK_COUNT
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

        # Ticket #5 config/status batches — read-only, exact addresses,
        # every address answered the 2026-12-21 field scan or
        # documented-map probe (ADR-0002: no block walks, no FC04).
        ems_a = await self._client.read_holding_registers(
            EMS_MODE_A_ADDRESS, 3
        )  # 42000 mode A + 42001..42002 setpoint A (U32 W)
        export_a = await self._client.read_holding_registers(
            EXPORT_LIMIT_ENABLE_A_ADDRESS, 3
        )  # 42003 enable + 42004..42005 limit (S32 W)
        work_setting = await self._client.read_holding_registers(
            WORK_MODE_SETTING_ADDRESS, 1
        )  # 47000 work-mode setting
        fallback = await self._client.read_holding_registers(
            EMS_FALLBACK_MODE_ADDRESS, 1
        )  # 47505 EMS fallback mode
        export_b = await self._client.read_holding_registers(
            EXPORT_LIMIT_ENABLE_B_ADDRESS, 4
        )  # 47509..47512 export B + EMS mode/setpoint B
        fast_charge = await self._client.read_holding_registers(
            FAST_CHARGE_ENABLE_ADDRESS, 2
        )  # 47545 enable + 47546 stop SOC
        tou = await self._client.read_holding_registers(
            TOU_MASTER_SWITCH_ADDRESS, 1
        )  # 47612 TOU master switch
        capacity_cfg = await self._client.read_holding_registers(
            BATTERY_CAPACITY_CONFIG_ADDRESS, 1
        )  # 45350 capacity config (RAW-ONLY)
        min_soc_cfg = await self._client.read_holding_registers(
            BATTERY_MIN_SOC_CONFIG_ADDRESS, 1
        )  # 45356 min-SOC config

        # Ticket #16 read-back batches — unconditional, exact addresses:
        # the FULL 8-group TOU slot table (the summary sensors and the
        # discovery watchdog consume it) plus the two raw-only config
        # registers 47606/47616 (per-mille scale never field-cross-
        # checked; GLOSSARY raw-only rule — ship raw integers).
        tou_table = await self._client.read_holding_registers(
            TOU_SLOT_TABLE_ADDRESS, TOU_TABLE_READ_COUNT
        )  # 47547 x48: groups 1-8, six registers each
        max_grid_charge = await self._client.read_holding_registers(
            MAX_GRID_CHARGE_POWER_ADDRESS, 1
        )  # 47606 max grid-charge power (RAW-ONLY)
        parallel_strong = await self._client.read_holding_registers(
            PARALLEL_STRONG_CHARGE_ADDRESS, 1
        )  # 47616 parallel strong-charge (RAW-ONLY)

        def off(addr: int, block_addr: int) -> int:
            """Offset of `addr` within the block starting at block_addr."""
            return addr - block_addr

        # PV block 35103..35118: V/I are U16 x0.1 (unsigned so 0xFFFF
        # yields 6553.5 instead of -0.1), MPPT powers U32 W.
        def pv_at(addr: int, width: int = 1) -> list[int]:
            p_off = off(addr, PV_BLOCK_ADDRESS)
            return pv[p_off : p_off + width]

        pv_data = {
            DATA_KEY_PV1_VOLTAGE: uint16_scaled(
                pv_at(PV1_VOLTAGE_ADDRESS), VOLTAGE_SCALE
            ),
            DATA_KEY_PV1_CURRENT: uint16_scaled(
                pv_at(PV1_CURRENT_ADDRESS), CURRENT_SCALE
            ),
            DATA_KEY_MPPT1_POWER: uint32(pv_at(MPPT1_POWER_ADDRESS, 2)),
            DATA_KEY_PV2_VOLTAGE: uint16_scaled(
                pv_at(PV2_VOLTAGE_ADDRESS), VOLTAGE_SCALE
            ),
            DATA_KEY_PV2_CURRENT: uint16_scaled(
                pv_at(PV2_CURRENT_ADDRESS), CURRENT_SCALE
            ),
            DATA_KEY_MPPT2_POWER: uint32(pv_at(MPPT2_POWER_ADDRESS, 2)),
            DATA_KEY_PV3_VOLTAGE: uint16_scaled(
                pv_at(PV3_VOLTAGE_ADDRESS), VOLTAGE_SCALE
            ),
            DATA_KEY_PV3_CURRENT: uint16_scaled(
                pv_at(PV3_CURRENT_ADDRESS), CURRENT_SCALE
            ),
            DATA_KEY_MPPT3_POWER: uint32(pv_at(MPPT3_POWER_ADDRESS, 2)),
            DATA_KEY_PV4_VOLTAGE: uint16_scaled(
                pv_at(PV4_VOLTAGE_ADDRESS), VOLTAGE_SCALE
            ),
            DATA_KEY_PV4_CURRENT: uint16_scaled(
                pv_at(PV4_CURRENT_ADDRESS), CURRENT_SCALE
            ),
            DATA_KEY_MPPT4_POWER: uint32(pv_at(MPPT4_POWER_ADDRESS, 2)),
        }

        # Ticket #34: PV energy block 35191..35194 — E-Total pair,
        # E-Day pair; U32 x0.1 kWh (official map V1.2, field probe
        # 2026-12-23).
        pv_energy_data = {
            DATA_KEY_PV_ENERGY_TOTAL: uint32_scaled(
                pv_energy[0:2], PV_ENERGY_SCALE
            ),
            DATA_KEY_PV_ENERGY_DAY: uint32_scaled(
                pv_energy[2:4], PV_ENERGY_SCALE
            ),
            # Hour-Total rides the widened 35191 x8 batch (ticket #36).
            DATA_KEY_HOUR_TOTAL: uint32(pv_energy[6:8]),
        }

        # Ticket #36 (T15): expanded read-only telemetry. Decoded where
        # the 2026-12-23 probe cross-checked the scale; raw_value where
        # it did not (raw-only entities — see docs/registers.md).
        expanded_data = {
            DATA_KEY_MAX_PV_POWER: uint32(max_pv),
            DATA_KEY_AC_REACTIVE_POWER: int32_signed(ac_var[0:2]),
            DATA_KEY_AC_APPARENT_POWER: int32_signed(ac_var[2:4]),
            DATA_KEY_BATTERY1_VOLTAGE: uint16_scaled(
                batt_v[0:1], VOLTAGE_SCALE
            ),
            DATA_KEY_WARNING_CODE_RAW: raw_value(warn[0:1]),
            DATA_KEY_SAFETY_COUNTRY_RAW: raw_value(warn[1:2]),
            DATA_KEY_MPPT1_CURRENT: uint16_scaled(
                mppt_i[0:1], CURRENT_SCALE
            ),
            DATA_KEY_MPPT2_CURRENT: uint16_scaled(
                mppt_i[1:2], CURRENT_SCALE
            ),
            DATA_KEY_MPPT3_CURRENT: uint16_scaled(
                mppt_i[2:3], CURRENT_SCALE
            ),
            DATA_KEY_MPPT4_CURRENT: uint16_scaled(
                mppt_i[3:4], CURRENT_SCALE
            ),
            DATA_KEY_INVERTER_REACTIVE_POWER_R: int32_signed(
                phase_var[0:2]
            ),
            DATA_KEY_INVERTER_REACTIVE_POWER_S: int32_signed(
                phase_var[2:4]
            ),
            DATA_KEY_INVERTER_REACTIVE_POWER_T: int32_signed(
                phase_var[4:6]
            ),
            DATA_KEY_INVERTER_APPARENT_POWER_R: int32_signed(
                phase_var[6:8]
            ),
            DATA_KEY_INVERTER_APPARENT_POWER_S: int32_signed(
                phase_var[8:10]
            ),
            DATA_KEY_INVERTER_APPARENT_POWER_T: int32_signed(
                phase_var[10:12]
            ),
            DATA_KEY_ISO_VALUE_RAW: raw_value(iso),
            DATA_KEY_RSSI_RAW: raw_value(rssi),
            DATA_KEY_METER_POWER_FACTOR_R: int16_scaled(
                meter_pf[0:1], POWER_FACTOR_SCALE
            ),
            DATA_KEY_METER_POWER_FACTOR_S: int16_scaled(
                meter_pf[1:2], POWER_FACTOR_SCALE
            ),
            DATA_KEY_METER_POWER_FACTOR_T: int16_scaled(
                meter_pf[2:3], POWER_FACTOR_SCALE
            ),
            DATA_KEY_METER_POWER_FACTOR_TOTAL: int16_scaled(
                meter_pf[3:4], POWER_FACTOR_SCALE
            ),
            DATA_KEY_METER_FREQUENCY: uint16_scaled(
                meter_f[0:1], FREQUENCY_SCALE
            ),
            DATA_KEY_METER_TOTAL_REACTIVE_POWER: int32_signed(
                meter_var[0:2]
            ),
            DATA_KEY_METER_TOTAL_APPARENT_POWER: int32_signed(
                meter_va[0:2]
            ),
            DATA_KEY_BATTERY_CHARGE_ALLOWANCE_RAW: raw_value(
                batt_allow[0:2]
            ),
            DATA_KEY_BATTERY_DISCHARGE_ALLOWANCE_RAW: raw_value(
                batt_allow[2:4]
            ),
        }

        # Ticket #39 (T16): energy-counter family 35199..35211. Offsets
        # derive from the block address; gaps 35200/35201 AND the
        # retired day-sell/day-buy (35199/35202 — wrong vs the GoodWe
        # app, #33 amended scope 2026-12-23) are read but never
        # decoded. Totals U32 high-word-first, day counters U16, all
        # x0.1 kWh.
        def ec_at(addr: int, width: int = 1) -> list[int]:
            e_off = off(addr, ENERGY_COUNTER_BLOCK_ADDRESS)
            return energy_counters[e_off : e_off + width]

        energy_counter_data = {
            DATA_KEY_LOAD_ENERGY_TOTAL: uint32_scaled(
                ec_at(ENERGY_LOAD_TOTAL_ADDRESS, 2), ENERGY_COUNTER_SCALE
            ),
            DATA_KEY_LOAD_ENERGY_DAY: uint16_scaled(
                ec_at(ENERGY_LOAD_DAY_ADDRESS), ENERGY_COUNTER_SCALE
            ),
            DATA_KEY_BATTERY_CHARGE_ENERGY_TOTAL: uint32_scaled(
                ec_at(ENERGY_CHARGE_TOTAL_ADDRESS, 2), ENERGY_COUNTER_SCALE
            ),
            DATA_KEY_BATTERY_CHARGE_ENERGY_DAY: uint16_scaled(
                ec_at(ENERGY_CHARGE_DAY_ADDRESS), ENERGY_COUNTER_SCALE
            ),
            DATA_KEY_BATTERY_DISCHARGE_ENERGY_TOTAL: uint32_scaled(
                ec_at(ENERGY_DISCHARGE_TOTAL_ADDRESS, 2), ENERGY_COUNTER_SCALE
            ),
            DATA_KEY_BATTERY_DISCHARGE_ENERGY_DAY: uint16_scaled(
                ec_at(ENERGY_DISCHARGE_DAY_ADDRESS), ENERGY_COUNTER_SCALE
            ),
        }

        # Ticket #40 (T17): inverter temperatures — S16 signed x0.1 C.
        def temp_at(addr: int) -> list[int]:
            t_off = off(addr, INVERTER_TEMP_BLOCK_ADDRESS)
            return temps[t_off : t_off + 1]

        temperature_data = {
            DATA_KEY_INVERTER_AIR_TEMPERATURE: int16_scaled(
                temp_at(INVERTER_AIR_TEMPERATURE_ADDRESS), TEMPERATURE_SCALE
            ),
            DATA_KEY_INVERTER_MODULE_TEMPERATURE: int16_scaled(
                temp_at(INVERTER_MODULE_TEMPERATURE_ADDRESS), TEMPERATURE_SCALE
            ),
            DATA_KEY_INVERTER_HEATSINK_TEMPERATURE: int16_scaled(
                temp_at(INVERTER_HEATSINK_TEMPERATURE_ADDRESS), TEMPERATURE_SCALE
            ),
        }

        # Per-phase block 35121..35135: V/I U16 x0.1, freq U16 x0.01,
        # power int32 W. Single-phase install: S/T read 0 and stay 0.
        phase_data = {}
        for (
            v_key, v_addr,
            i_key, i_addr,
            f_key, f_addr,
            p_key, p_addr,
        ) in (
            (
                DATA_KEY_PER_PHASE_VOLTAGE_R, R_PHASE_VOLTAGE_ADDRESS,
                DATA_KEY_PER_PHASE_CURRENT_R, R_PHASE_CURRENT_ADDRESS,
                DATA_KEY_PER_PHASE_FREQUENCY_R, R_PHASE_FREQUENCY_ADDRESS,
                DATA_KEY_PER_PHASE_POWER_R, R_PHASE_POWER_ADDRESS,
            ),
            (
                DATA_KEY_PER_PHASE_VOLTAGE_S, S_PHASE_VOLTAGE_ADDRESS,
                DATA_KEY_PER_PHASE_CURRENT_S, S_PHASE_CURRENT_ADDRESS,
                DATA_KEY_PER_PHASE_FREQUENCY_S, S_PHASE_FREQUENCY_ADDRESS,
                DATA_KEY_PER_PHASE_POWER_S, S_PHASE_POWER_ADDRESS,
            ),
            (
                DATA_KEY_PER_PHASE_VOLTAGE_T, T_PHASE_VOLTAGE_ADDRESS,
                DATA_KEY_PER_PHASE_CURRENT_T, T_PHASE_CURRENT_ADDRESS,
                DATA_KEY_PER_PHASE_FREQUENCY_T, T_PHASE_FREQUENCY_ADDRESS,
                DATA_KEY_PER_PHASE_POWER_T, T_PHASE_POWER_ADDRESS,
            ),
        ):
            v_off = off(v_addr, PER_PHASE_BLOCK_ADDRESS)
            phase_data[v_key] = uint16_scaled(
                phase[v_off : v_off + 1], VOLTAGE_SCALE
            )
            i_off = off(i_addr, PER_PHASE_BLOCK_ADDRESS)
            phase_data[i_key] = uint16_scaled(
                phase[i_off : i_off + 1], CURRENT_SCALE
            )
            f_off = off(f_addr, PER_PHASE_BLOCK_ADDRESS)
            phase_data[f_key] = uint16_scaled(
                phase[f_off : f_off + 1], FREQUENCY_SCALE
            )
            p_off = off(p_addr, PER_PHASE_BLOCK_ADDRESS)
            phase_data[p_key] = int32_signed(
                phase[p_off : p_off + 2]
            )

        # Load block 35169..35172: 35169 promoted (S32 W, x1 confirmed);
        # 35171 stays RAW-ONLY (never tracked load — label suspect).
        backup_off = off(BACKUP_LOAD_POWER_ADDRESS, LOAD_BLOCK_ADDRESS)
        total_off = off(TOTAL_LOAD_POWER_ADDRESS, LOAD_BLOCK_ADDRESS)

        # Meter block 36015..36026: the float32 energy totals
        # (36015/36017) are DEAD on this firmware (permanent 0.00 —
        # proven 2026-12-23, #33) and their entities were retired the
        # same day; the block is still read for the powers below.
        # 36015/36017 are never decoded.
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
            DATA_KEY_METER_VOLTAGE_R: uint16_scaled(
                vi_at(METER_VOLTAGE_R_ADDRESS), VOLTAGE_SCALE
            ),
            DATA_KEY_METER_VOLTAGE_S: uint16_scaled(
                vi_at(METER_VOLTAGE_S_ADDRESS), VOLTAGE_SCALE
            ),
            DATA_KEY_METER_VOLTAGE_T: uint16_scaled(
                vi_at(METER_VOLTAGE_T_ADDRESS), VOLTAGE_SCALE
            ),
            DATA_KEY_METER_CURRENT_R: uint16_scaled(
                vi_at(METER_CURRENT_R_ADDRESS), CURRENT_SCALE
            ),
            DATA_KEY_METER_CURRENT_S: uint16_scaled(
                vi_at(METER_CURRENT_S_ADDRESS), CURRENT_SCALE
            ),
            DATA_KEY_METER_CURRENT_T: uint16_scaled(
                vi_at(METER_CURRENT_T_ADDRESS), CURRENT_SCALE
            ),
        }

        # BMS block 37004..37008: max currents RAW-ONLY (official U16
        # scale 1 A is implausible at the observed 471/489), SOC rides
        # the block (0..100 validation), SOH plain percent (0..100).
        def bms_at(addr: int) -> list[int]:
            b_off = off(addr, BMS_BLOCK_ADDRESS)
            return bms[b_off : b_off + 1]

        soc = bms[off(SOC_ADDRESS, BMS_BLOCK_ADDRESS)]
        if not SOC_MIN_PERCENT <= soc <= SOC_MAX_PERCENT:
            raise GoodWeProtocolError(f"SOC @{SOC_ADDRESS} out of range: {soc}")

        soh = bms[off(BMS_SOH_ADDRESS, BMS_BLOCK_ADDRESS)]
        if not SOH_MIN_PERCENT <= soh <= SOH_MAX_PERCENT:
            raise GoodWeProtocolError(
                f"SOH @{BMS_SOH_ADDRESS} out of range: {soh}"
            )

        try:
            tou_slots = decode_slot_table(tou_table)
        except ValueError as err:
            raise GoodWeProtocolError(
                f"TOU slot table decode failed: {err}"
            ) from err

        return {
            DATA_KEY_RATED_POWER_RAW: raw_value(rated),
            **pv_data,
            **pv_energy_data,
            **expanded_data,
            **energy_counter_data,
            **temperature_data,
            **phase_data,
            # PROMOTED 2026-12-22: x1 W confirmed by two-state field
            # evidence (tracks house load in discharge and charge states).
            DATA_KEY_LOAD_BACKUP_POWER: int32_signed(
                load[backup_off : backup_off + 2]
            ),
            DATA_KEY_LOAD_TOTAL_RAW: raw_value(
                load[total_off : total_off + 2], signed=True
            ),
            DATA_KEY_SOC: soc,
            DATA_KEY_WORK_MODE: enum_label(mode[0], WORK_MODES),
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
            DATA_KEY_BMS_SOH: soh,
            DATA_KEY_BMS_RATED_CAPACITY_RAW: raw_value(capacity),
            # PROMOTED 2026-12-22: S32 W confirmed by two-state field
            # evidence (discharge +7210 / charge -672 both track 35182;
            # the official map's "U32" label is wrong for semantics).
            DATA_KEY_BMS_POWER: int32_signed(bms_power),
            # Ticket #5 config/status (read-only; enum labels per the
            # official EMS map transcriptions, see const.py citations).
            DATA_KEY_EMS_MODE_A: enum_label(ems_a[0], EMS_MODES),
            DATA_KEY_EMS_POWER_SET_A: uint32(ems_a[1:3]),
            DATA_KEY_EXPORT_LIMIT_ENABLE_A: enum_label(
                export_a[0], ENABLED_DISABLED
            ),
            DATA_KEY_EXPORT_LIMIT_A: int32_signed(export_a[1:3]),
            DATA_KEY_WORK_MODE_SETTING: enum_label(
                work_setting[0], WORK_MODE_SETTINGS
            ),
            DATA_KEY_EMS_FALLBACK_MODE: enum_label(
                fallback[0], EMS_FALLBACK_MODES
            ),
            DATA_KEY_EXPORT_LIMIT_ENABLE_B: enum_label(
                export_b[0], ENABLED_DISABLED
            ),
            DATA_KEY_EXPORT_LIMIT_B: int16_signed(export_b[1:2]),
            DATA_KEY_EMS_MODE_B: enum_label(export_b[2], EMS_MODES),
            DATA_KEY_EMS_POWER_SET_B: uint16(export_b[3:4]),
            DATA_KEY_FAST_CHARGE_ENABLE: enum_label(
                fast_charge[0], ENABLED_DISABLED
            ),
            # Ticket #30 (T12): raw mirror for the fast-charge lever
            # switch — entity state must not depend on translation
            # strings (the label key stays sensor-facing).
            DATA_KEY_FAST_CHARGE_ENABLE_RAW: int(fast_charge[0]),
            DATA_KEY_FAST_CHARGE_STOP_SOC: uint16(fast_charge[1:2]),
            DATA_KEY_TOU_MASTER_SWITCH: enum_label(tou[0], ON_OFF),
            # Ticket #16 read-back: the decoded slot table + raw-only
            # config registers.
            DATA_KEY_TOU_SLOTS: tou_slots,
            DATA_KEY_MAX_GRID_CHARGE_POWER_RAW: raw_value(max_grid_charge),
            DATA_KEY_PARALLEL_STRONG_CHARGE_RAW: raw_value(parallel_strong),
            # RAW-ONLY: the "Ah" label is suspect (same 942 as 37076,
            # raw drifted 942->9420, "Ah" absurd for a ~9 kWh pack) —
            # GLOSSARY raw-only rule, scale unresolved.
            DATA_KEY_BATTERY_CAPACITY_CONFIG_RAW: raw_value(capacity_cfg),
            DATA_KEY_BATTERY_MIN_SOC_CONFIG: uint16(min_soc_cfg),
        }


def diagnostic_data_key(address: int) -> str:
    """Data key of one undocumented diagnostic register (raw U16).

    Single source of truth for the diagnostic tier and the sensor
    platform's generated diagnostic descriptions.
    """
    return f"diag_{address}"


class GoodWeDiagnosticCoordinator(GoodWeTierCoordinator):
    """Diagnostic tier (ticket #5): undocumented regions, isolated budget.

    Reads exactly the 35 addresses that MOVED during the 2026-12-21
    9-snapshot capture (48901–49014: 22; 60001–60255: 13) as contiguous
    exact-address runs — ``DIAGNOSTIC_READ_PLAN`` (ADR-0002: no block
    walks, FC04 dead). The ~330 static region addresses are deliberately
    not polled: they held constant across the capture, so polling them
    adds wire traffic without information.

    Isolation: this tier owns its failure budget, so firmware drift in
    unverified regions (an EXC2 on one run, a timeout) can never blank
    the fast/slow tiers or SOC. Cadence: slow-tier interval by default
    (config registers and diagnostic regions are both the ~10 s class
    per GLOSSARY). Values decode raw (U16) — the regions are
    undocumented, so no scale or meaning is guessed.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        client: GoodWeModbusClient,
        config_entry: ConfigEntry | None = None,
        **kwargs: Any,
    ) -> None:
        """Diagnostic tier polls at SLOW_SCAN_INTERVAL unless overridden."""
        kwargs.setdefault("name", f"{DOMAIN}_diag")
        kwargs.setdefault("scan_interval", SLOW_SCAN_INTERVAL)
        super().__init__(hass, client, config_entry=config_entry, **kwargs)

    async def _async_read_tier(self) -> dict[str, Any]:
        """Read every diagnostic run and expose the raw words."""
        data: dict[str, Any] = {}
        for base, count in DIAGNOSTIC_READ_PLAN:
            registers = await self._client.read_holding_registers(base, count)
            for offset, value in enumerate(registers):
                data[diagnostic_data_key(base + offset)] = value
        return data


# Backwards-compatible alias: ticket #1 called the single coordinator
# "GoodWeEhaCoordinator". SOC now lives on the slow tier.
GoodWeEhaCoordinator = GoodWeSlowCoordinator


@dataclass
class GoodWeEhaRuntimeData:
    """What the config entry carries at runtime: one client, three tiers.

    All tiers share ONE Modbus TCP client (a single connection to the
    dongle; the client serializes reads with its lock). The diagnostic
    tier (ticket #5) keeps its own failure budget so undocumented-region
    drift never blanks core telemetry.

    ``control`` and ``tou_bridge`` exist only while the entry's
    ``enable_control`` opt-in is true (tickets #15/#16); both are None
    in the default read-only configuration. ``loaded_platforms`` snapshots
    the platforms forwarded during setup so ``async_unload_entry`` unloads
    the exact platforms that were loaded even after reconfigure mutates
    ``entry.data``.
    """

    client: GoodWeModbusClient
    fast: GoodWeFastCoordinator
    slow: GoodWeSlowCoordinator
    diagnostic: GoodWeDiagnosticCoordinator
    control: ControlWritePath | None = None
    # Ticket #16: the discovery watchdog bridge (events + persistent
    # notifications for slot-table changes). Exists only under the
    # control opt-in, like ``control``; the summary sensors themselves
    # are unconditional read-back (sensor.py).
    tou_bridge: TouWatchdogBridge | None = None
    # Ticket #16: the summary-sensor manager, created by the sensor
    # platform at setup. Kept on the runtime data so entry shutdown can
    # unsubscribe its slow-tier listener (platforms unload first).
    tou_sensor_manager: TouSensorManager | None = None
    # Ticket #17: the lever-switch manager, created by the switch
    # platform at setup (control opt-in only). Same shutdown contract
    # as the sensor manager.
    tou_switch_manager: TouSwitchManager | None = None
    # Ticket #30 (T12): the stop-SOC slider snapshot for the fast-charge
    # lever. The number platform seeds/tracks it until the user's first
    # interaction; the fast-charge switch consumes it on turn-on. None =
    # untouched/unavailable -> the switch falls back to the device's
    # current 47546 target.
    fast_charge_target: int | None = None
    # Ticket #33 amended scope: the derived grid-energy integrator
    # (grid_energy.py) fed by the fast tier every cycle; persisted via
    # HA Store. None when unwired (tests) — the fast tier then simply
    # omits the two derived keys.
    grid_integrator: GridEnergyIntegrator | None = None
    # Exact platforms forwarded in async_setup_entry (used by unload so
    # reconfigure mutations of entry.data never mismatch unload).
    loaded_platforms: tuple[Platform, ...] = ()
    # Pre-registered Inverter device id for DeviceInfo.via_device_id.
    inverter_device_id: str | None = None

    async def async_shutdown(self) -> None:
        """Stop all tiers, managers, watchdog bridge, and close the shared transport."""
        if self.tou_sensor_manager is not None:
            await self.tou_sensor_manager.async_stop()
        if self.tou_switch_manager is not None:
            await self.tou_switch_manager.async_stop()
        if self.tou_bridge is not None:
            await self.tou_bridge.async_stop()
        # Ticket #33: persist the derived grid totals BEFORE the tiers
        # stop, so a clean shutdown never loses the last save interval.
        if self.grid_integrator is not None:
            await self.grid_integrator.async_save()
        await self.fast.async_shutdown()
        await self.slow.async_shutdown()
        await self.diagnostic.async_shutdown()
        await self.client.close()


type GoodWeEhaConfigEntry = ConfigEntry[GoodWeEhaRuntimeData]