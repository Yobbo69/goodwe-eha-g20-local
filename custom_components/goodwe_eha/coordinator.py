"""Fast-tier coordinator for the GoodWe EHA G20 local integration.

Polls ONE exact-address FC03 batch per cycle on the fast tier (~2 s): the
battery SOC at decimal address 37007 (plain integer percent).

Fail-safe: after ``MAX_CONSECUTIVE_FAILURES`` (3) consecutive read failures
the coordinator goes unavailable and reconnects with backoff. Stale values
are never served as fresh — ``serveable_data`` is None while unavailable.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.core import callback
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .const import (
    DOMAIN,
    FAST_SCAN_INTERVAL,
    MAX_CONSECUTIVE_FAILURES,
    RECONNECT_BACKOFF_BASE_SECONDS,
    RECONNECT_BACKOFF_MAX_SECONDS,
    SOC_ADDRESS,
)
from .modbus import GoodWeModbusClient, GoodWeModbusError

_LOGGER = logging.getLogger(__name__)

# Data key for the SOC reading; the sensor platform maps this to the entity.
DATA_KEY_SOC = "soc"


class GoodWeEhaCoordinator(DataUpdateCoordinator):
    """Poll the dongle on the fast tier: one exact-address FC03 batch (SOC)."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: GoodWeModbusClient,
        unit_id: int,
        config_entry: ConfigEntry | None = None,
        backoff_base: float = RECONNECT_BACKOFF_BASE_SECONDS,
        backoff_max: float = RECONNECT_BACKOFF_MAX_SECONDS,
    ) -> None:
        """Set up the fast-tier coordinator with fail-safe reconnect tuning."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=config_entry,
            update_interval=timedelta(seconds=FAST_SCAN_INTERVAL),
        )
        self._client = client
        self._unit_id = unit_id
        self._backoff_base = backoff_base
        self._backoff_max = backoff_max
        self._backoff = backoff_base
        self._reconnect_task: asyncio.Task | None = None
        self.consecutive_failures = 0

    @property
    def is_available(self) -> bool:
        """False once MAX_CONSECUTIVE_FAILURES reads failed in a row."""
        return self.consecutive_failures < MAX_CONSECUTIVE_FAILURES

    @property
    def serveable_data(self) -> dict | None:
        """Data allowed to be served as fresh; None while unavailable.

        This is the never-stale-as-fresh guard: once the failure budget is
        spent, the last good reading must not keep flowing to entities.
        """
        if not self.is_available:
            return None
        return self.data

    async def _async_update_data(self) -> dict:
        """One exact-address FC03 batch; decode SOC as plain integer percent."""
        try:
            registers = await self._client.read_holding_registers(SOC_ADDRESS, 1)
        except GoodWeModbusError as err:
            self.consecutive_failures += 1
            _LOGGER.warning(
                "dongle read failed (%d consecutive): %s", self.consecutive_failures, err
            )
            if self.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                self._schedule_reconnect()
            raise UpdateFailed(
                f"read SOC @{SOC_ADDRESS} failed "
                f"({self.consecutive_failures} consecutive): {err}"
            ) from err

        self.consecutive_failures = 0
        self._backoff = self._backoff_base
        self._cancel_reconnect()
        return {DATA_KEY_SOC: registers[0]}

    async def async_shutdown(self) -> None:
        """Stop the reconnect loop and close the transport."""
        self._cancel_reconnect()
        await self._client.close()

    @callback
    def _async_refresh_finished(self) -> None:
        """Notify listeners once the failure budget is spent.

        DataUpdateCoordinator skips listener notification when both the
        previous and current update failed. Without this, the transition
        into "unavailable" (3rd consecutive failure) would never reach the
        entities and the last good value would keep being served.
        """
        if self.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            self.async_update_listeners()

    def _schedule_reconnect(self) -> None:
        """Tear the connection down and reconnect with exponential backoff."""
        if self._reconnect_task is not None and not self._reconnect_task.done():
            return
        self._reconnect_task = self.hass.async_create_background_task(
            self._reconnect_loop(), f"{DOMAIN}_reconnect"
        )

    def _cancel_reconnect(self) -> None:
        if self._reconnect_task is not None and not self._reconnect_task.done():
            self._reconnect_task.cancel()
        self._reconnect_task = None

    async def _reconnect_loop(self) -> None:
        """Close the stale connection, then retry with backoff until success."""
        await self._client.close()
        while True:
            delay = self._backoff
            self._backoff = min(self._backoff * 2, self._backoff_max)
            _LOGGER.debug("reconnecting to dongle in %.1fs", delay)
            await asyncio.sleep(delay)
            if await self._client.connect():
                _LOGGER.info("reconnected to dongle")
                return