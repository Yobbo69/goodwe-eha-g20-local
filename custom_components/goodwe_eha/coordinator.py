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
    BATTERY_BLOCK_ADDRESS,
    BATTERY_BLOCK_COUNT,
    BATTERY_CURRENT_ADDRESS,
    BATTERY_CURRENT_SCALE,
    BATTERY_MODES,
    BATTERY_MODE_ADDRESS,
    BATTERY_POWER_ADDRESS,
    DOMAIN,
    FAST_SCAN_INTERVAL,
    GRID_EXCHANGE_ADDRESS,
    INVERTER_POWER_ADDRESS,
    MAX_CONSECUTIVE_FAILURES,
    PV_POWER_ADDRESS,
    RECONNECT_BACKOFF_BASE_SECONDS,
    RECONNECT_BACKOFF_MAX_SECONDS,
    SLOW_SCAN_INTERVAL,
    SOC_ADDRESS,
    SOC_MAX_PERCENT,
    SOC_MIN_PERCENT,
    WORK_MODES,
    WORK_MODE_ADDRESS,
)
from .decode import enum_label, int16_scaled, int32_signed, uint32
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
    """Slow tier (~10 s, independently configurable): SOC + work mode.

    Read plan (two exact-address single-register reads per cycle):
      * 37007 — state of charge (plain integer percent, 0..100 validated)
      * 35187 — inverter work mode (enum)

    This is the tier mechanism tickets #4/#5 will fill with PV strings,
    per-phase, meter detail, BMS detail and config registers.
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
        """Read SOC and work mode; validate SOC range."""
        soc_regs = await self._client.read_holding_registers(SOC_ADDRESS, 1)
        soc = soc_regs[0]
        if not SOC_MIN_PERCENT <= soc <= SOC_MAX_PERCENT:
            raise GoodWeModbusError(f"SOC @{SOC_ADDRESS} out of range: {soc}")
        mode_regs = await self._client.read_holding_registers(
            WORK_MODE_ADDRESS, 1
        )
        return {
            DATA_KEY_SOC: soc,
            DATA_KEY_WORK_MODE: enum_label(mode_regs[0], WORK_MODES),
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