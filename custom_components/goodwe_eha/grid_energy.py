"""Derived cumulative grid import/export from integrated grid-exchange power.

Ticket #33 amended scope (owner green-lit 2026-12-23): the official grid
energy registers are untrustworthy on this firmware — the float32 totals
(36015/36017) read a permanent 0.00, and the "day" sell/buy counters
(35199/35202) disagree with the GoodWe app and fail the energy balance
(sources != sinks by ~24 kWh while grid exchange never left single-digit
watts). The one field-verified grid quantity is the int32 grid exchange
power (35139; sign confirmed 2026-12-21: positive = export, negative =
import — a live +6009 W probe during an owner-verified ~6 kW export).

This module integrates that power into two cumulative Wh counters
(export/import), exposed as ``total_increasing`` kWh sensors on the
Meter device. Ticket #49 (2026-12-26) added the same integration as
two DAILY counters (export/import today) that reset at local midnight
— the crossing interval is credited to the new day, and the daily
values persist with the date they belong to so a same-day restart
does not zero them. Honest caveats (repeated in the entity notes and
docs/registers.md):

* Counts only while HA runs — energy during HA downtime is missing by
  design; lifetime figures start at sensor install and will never match
  the app's lifetime numbers.
* Gaps larger than ``GRID_ENERGY_MAX_GAP_SECONDS`` (tier unavailable,
  HA suspended) never accumulate — the integrator re-baselines instead
  of fabricating energy. A FAILED read cycle re-baselines immediately
  (``rebaseline()``): the power during an unreadable window is unknown.
* Totals persist via an HA ``Store`` so restarts do not zero them; the
  delta-time reference resets on restore (no integration across the
  gap). A save is refused until a restore has been attempted, so an
  unwired integrator can never overwrite stored totals with zeros.
* Trapezoidal rule at fast-tier cadence (~2 s): accuracy well under 1%
  for household loads; not a revenue-grade meter.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import (
    DOMAIN,
    GRID_ENERGY_MAX_GAP_SECONDS,
    GRID_ENERGY_SAVE_INTERVAL_SECONDS,
    GRID_ENERGY_STORE_VERSION,
)

_LOGGER = logging.getLogger(__name__)


def grid_energy_store_key(entry_id: str) -> str:
    """Stable Store key for one config entry's grid-energy totals."""
    return f"{DOMAIN}_grid_energy_{entry_id}"


def _today_str() -> str:
    """The host's current local date (``YYYY-MM-DD``) — the midnight
    boundary for the daily counters follows the HA host's timezone."""
    return time.strftime("%Y-%m-%d", time.localtime())


class _GridEnergyStore(Store):
    """Store with the v1 -> v2 migration (ticket #49).

    v1 held lifetime totals only; v2 adds the daily counters and the
    date they belong to. A v1 store migrates on load: lifetime totals
    are kept, the daily counters start the current day at zero.
    """

    async def _async_migrate_func(
        self,
        old_major_version: int,
        old_minor_version: int,
        old_data: Any,
    ) -> dict[str, Any]:
        data = dict(old_data) if isinstance(old_data, dict) else {}
        data.setdefault("export_today_wh", 0.0)
        data.setdefault("import_today_wh", 0.0)
        data.setdefault("today", None)
        return data


class GridEnergyIntegrator:
    """Trapezoidal integration of grid-exchange power into Wh totals.

    ``feed`` is pure arithmetic (no I/O) and takes an explicit ``now``
    for testability; persistence is throttled and never raises — a
    storage failure logs a warning and leaves the in-memory totals
    authoritative for this run.
    """

    def __init__(self, hass: HomeAssistant, store_key: str) -> None:
        """Create the integrator; call ``async_restore`` before first feed."""
        self._store: Store[dict[str, Any]] = _GridEnergyStore(
            hass, GRID_ENERGY_STORE_VERSION, store_key
        )
        self.export_wh = 0.0
        self.import_wh = 0.0
        self.export_today_wh = 0.0
        self.import_today_wh = 0.0
        self._today: str | None = None
        self._last_ts: float | None = None
        self._last_watts: int | None = None
        self._last_save_ts: float | None = None
        self._restored = False

    @property
    def export_kwh(self) -> float:
        """Cumulative grid export in kWh."""
        return self.export_wh / 1000.0

    @property
    def import_kwh(self) -> float:
        """Cumulative grid import in kWh."""
        return self.import_wh / 1000.0

    @property
    def export_today_kwh(self) -> float:
        """Grid export since local midnight, in kWh."""
        return self.export_today_wh / 1000.0

    @property
    def import_today_kwh(self) -> float:
        """Grid import since local midnight, in kWh."""
        return self.import_today_wh / 1000.0

    async def async_restore(self) -> None:
        """Load persisted totals; re-baseline the delta-time reference.

        Never raises: a missing or corrupt store starts from zero. The
        first ``feed`` after a restore only sets the baseline — energy
        across the restore gap is intentionally not integrated. The
        daily counters restore only when the stored date is today; a
        store written across midnight starts the new day at zero.
        """
        data: dict[str, Any] | None = None
        try:
            data = await self._store.async_load()
        except Exception:
            _LOGGER.warning(
                "grid energy: restore load failed; starting from zero",
                exc_info=True,
            )
        self._today = _today_str()
        if isinstance(data, dict):
            export = data.get("export_wh")
            import_ = data.get("import_wh")
            if (
                isinstance(export, (int, float))
                and not isinstance(export, bool)
                and isinstance(import_, (int, float))
                and not isinstance(import_, bool)
                and export >= 0.0
                and import_ >= 0.0
            ):
                self.export_wh = float(export)
                self.import_wh = float(import_)
                _LOGGER.info(
                    "grid energy: restored %.3f kWh export / %.3f kWh import",
                    self.export_kwh,
                    self.import_kwh,
                )
            if data.get("today") == self._today:
                export_today = data.get("export_today_wh")
                import_today = data.get("import_today_wh")
                if (
                    isinstance(export_today, (int, float))
                    and not isinstance(export_today, bool)
                    and isinstance(import_today, (int, float))
                    and not isinstance(import_today, bool)
                    and export_today >= 0.0
                    and import_today >= 0.0
                ):
                    self.export_today_wh = float(export_today)
                    self.import_today_wh = float(import_today)
                    _LOGGER.info(
                        "grid energy: restored %.3f kWh export / %.3f kWh "
                        "import today",
                        self.export_today_kwh,
                        self.import_today_kwh,
                    )
        self._restored = True
        self._last_ts = None
        self._last_watts = None

    def rebaseline(self) -> None:
        """Drop the delta-time reference after a failed cycle.

        A read failure means the power during that window is UNKNOWN —
        the next successful feed must only set a baseline, never
        integrate across the failure window (honesty over precision).
        """
        self._last_ts = None
        self._last_watts = None

    def feed(self, watts: int, now: float | None = None, today: str | None = None) -> None:
        """Accumulate one grid-exchange sample (W; + export, - import).

        ``now`` defaults to ``time.monotonic()``; tests pass explicit
        timestamps. ``today`` defaults to the host's current local date
        (``YYYY-MM-DD``); when it changes, the daily counters reset and
        the crossing interval is credited to the NEW day. The first
        sample and any sample after a gap longer than
        ``GRID_ENERGY_MAX_GAP_SECONDS`` only re-baseline — never
        fabricate energy across them.
        """
        if now is None:
            now = time.monotonic()
        if today is None:
            today = _today_str()
        watts = int(watts)
        if self._today is not None and today != self._today:
            # Midnight rolled over: the daily counters start the new day
            # at zero; this interval belongs to the new day.
            self.export_today_wh = 0.0
            self.import_today_wh = 0.0
        self._today = today
        if self._last_ts is None:
            self._last_ts = now
            self._last_watts = watts
            return
        dt = now - self._last_ts
        if dt <= 0.0 or dt > GRID_ENERGY_MAX_GAP_SECONDS:
            # Gap (tier unavailable / HA suspended): re-baseline only.
            self._last_ts = now
            self._last_watts = watts
            return
        assert self._last_watts is not None  # set whenever _last_ts is
        avg_watts = (self._last_watts + watts) / 2.0
        wh = avg_watts * dt / 3600.0
        if wh >= 0.0:
            self.export_wh += wh
            self.export_today_wh += wh
        else:
            self.import_wh += -wh
            self.import_today_wh += -wh
        self._last_ts = now
        self._last_watts = watts

    async def async_maybe_save(self, now: float | None = None) -> None:
        """Throttled persist: at most once per save interval."""
        if now is None:
            now = time.monotonic()
        if (
            self._last_save_ts is not None
            and now - self._last_save_ts < GRID_ENERGY_SAVE_INTERVAL_SECONDS
        ):
            return
        await self.async_save(now=now)

    async def async_save(self, now: float | None = None) -> None:
        """Persist the totals; refuses (and logs) until restored once.

        The refuse-unless-restored guard is the data-loss kill switch:
        an integrator that never loaded the store must not overwrite
        real totals with zeros.
        """
        if not self._restored:
            _LOGGER.warning(
                "grid energy: save refused — async_restore was never called"
            )
            return
        if now is None:
            now = time.monotonic()
        try:
            await self._store.async_save(
                {
                    "export_wh": self.export_wh,
                    "import_wh": self.import_wh,
                    "export_today_wh": self.export_today_wh,
                    "import_today_wh": self.import_today_wh,
                    "today": self._today,
                }
            )
            self._last_save_ts = now
        except Exception:
            _LOGGER.warning("grid energy: persist failed", exc_info=True)