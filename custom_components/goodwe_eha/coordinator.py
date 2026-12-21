"""Fast-tier coordinator for the GoodWe EHA G20 local integration.

Polls ONE exact-address FC03 batch per cycle on the fast tier (~2 s): the
battery SOC at decimal address 37007 (plain integer percent).

Fail-safe: after ``MAX_CONSECUTIVE_FAILURES`` (3) consecutive read failures
the coordinator goes unavailable and reconnects with backoff. Stale values
are never served as fresh — ``serveable_data`` is None while unavailable.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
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
    SOC_MAX_PERCENT,
    SOC_MIN_PERCENT,
)
from .modbus import GoodWeModbusClient, GoodWeModbusError

_LOGGER = logging.getLogger(__name__)

# Data key for the SOC reading; the sensor platform maps this to the entity.
DATA_KEY_SOC = "soc"


class GoodWeEhaCoordinator(DataUpdateCoordinator[dict[str, int]]):
    """Poll the dongle on the fast tier: one exact-address FC03 batch (SOC)."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: GoodWeModbusClient,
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
        self._backoff_base = backoff_base
        self._backoff_max = backoff_max
        self._backoff = backoff_base
        self.consecutive_failures = 0

    @property
    def is_available(self) -> bool:
        """False once MAX_CONSECUTIVE_FAILURES reads failed in a row."""
        return self.consecutive_failures < MAX_CONSECUTIVE_FAILURES

    @property
    def serveable_data(self) -> dict[str, int] | None:
        """Data allowed to be served as fresh; None while unavailable.

        This is the never-stale-as-fresh guard: once the failure budget is
        spent, the last good reading must not keep flowing to entities.
        """
        if not self.is_available:
            return None
        return self.data

    async def _async_update_data(self) -> dict[str, int]:
        """One exact-address FC03 batch; decode SOC as plain integer percent."""
        try:
            registers = await self._client.read_holding_registers(SOC_ADDRESS, 1)
            soc = registers[0]
            if not SOC_MIN_PERCENT <= soc <= SOC_MAX_PERCENT:
                raise GoodWeModbusError(f"SOC @{SOC_ADDRESS} out of range: {soc}")
        except GoodWeModbusError as err:
            self.consecutive_failures += 1
            _LOGGER.warning(
                "dongle read failed (%d consecutive): %s",
                self.consecutive_failures,
                err,
            )
            retry_after: float | None = None
            if self.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                await self._client.close()
                retry_after = self._backoff
                self._backoff = min(self._backoff * 2, self._backoff_max)
                _LOGGER.debug(
                    "dongle unavailable; next reconnect attempt in %.1fs",
                    retry_after,
                )
            raise UpdateFailed(
                f"read SOC @{SOC_ADDRESS} failed "
                f"({self.consecutive_failures} consecutive): {err}",
                retry_after=retry_after,
            ) from err

        self.consecutive_failures = 0
        self._backoff = self._backoff_base
        return {DATA_KEY_SOC: soc}

    async def async_shutdown(self) -> None:
        """Stop coordinator scheduling and close the transport."""
        await super().async_shutdown()
        await self._client.close()

    @callback
    def _async_refresh_finished(self) -> None:
        """Notify listeners once on the transition into unavailable.

        DataUpdateCoordinator skips listener notification when both the
        previous and current update failed. Without this, the transition
        into "unavailable" (3rd consecutive failure) would never reach the
        entities and the last good value would keep being served.
        """
        if self.consecutive_failures == MAX_CONSECUTIVE_FAILURES:
            self.async_update_listeners()


type GoodWeEhaConfigEntry = ConfigEntry[GoodWeEhaCoordinator]
