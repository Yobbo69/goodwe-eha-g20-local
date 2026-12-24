"""Ticket #33 amended scope: DERIVED cumulative grid import/export.

The official map's grid energy registers are dead or wrong on this
firmware (36015/36017 float32 totals permanently 0.00; 35199/35202
day-sell/day-buy disagree with the GoodWe app and fail the energy
balance — owner-verified 2026-12-23). The cumulative totals instead
integrate the FIELD-VERIFIED grid-exchange power (35139, sign
confirmed 2026-12-21: positive = export) every fast cycle.

These tests cover grid_energy.py (trapezoidal math, gap honesty,
persistence) and its wiring: the fast tier feeds the integrator on
success and the slow tier injects the two derived keys into its data
(re-tiered 2026-12-24), never fabricating energy across outages. ``feed``/``async_save`` take
explicit ``now`` timestamps for deterministic math; the fast-tier
wiring tests use the real monotonic clock with a short sleep.
"""

from __future__ import annotations

import asyncio

import pytest

from custom_components.goodwe_eha import grid_energy
from custom_components.goodwe_eha.const import (
    GRID_ENERGY_MAX_GAP_SECONDS,
    GRID_ENERGY_SAVE_INTERVAL_SECONDS,
)
from custom_components.goodwe_eha.coordinator import (
    DATA_KEY_GRID_EXCHANGE,
    DATA_KEY_GRID_EXPORT_TOTAL,
    DATA_KEY_GRID_IMPORT_TOTAL,
    GoodWeFastCoordinator,
    GoodWeSlowCoordinator,
)
from custom_components.goodwe_eha.grid_energy import (
    GridEnergyIntegrator,
    grid_energy_store_key,
)

from .helpers import setup_entry

T0 = 1_000_000.0  # arbitrary monotonic-style origin for the math tests


def _integrator(hass, key="test_grid_energy") -> GridEnergyIntegrator:
    return GridEnergyIntegrator(hass, key)


async def _restored(hass, key="test_grid_energy") -> GridEnergyIntegrator:
    integ = GridEnergyIntegrator(hass, key)
    await integ.async_restore()
    return integ


# ---------------------------------------------------------------------------
# Integrator math (explicit timestamps — no wall clock involved)
# ---------------------------------------------------------------------------


class TestIntegratorMath:
    async def test_first_feed_baselines_only(self, hass):
        """The very first sample has no dt — it must not fabricate energy."""
        integ = _integrator(hass)
        integ.feed(3600, now=T0)
        assert integ.export_kwh == 0.0
        assert integ.import_kwh == 0.0

    async def test_positive_watts_accumulate_export(self, hass):
        # dt stays under the 60 s gap threshold (a longer gap would
        # re-baseline instead of accumulating — tested below).
        integ = _integrator(hass)
        integ.feed(3600, now=T0)  # baseline
        integ.feed(3600, now=T0 + 30)  # 3600 W x 30 s = 30 Wh export
        assert integ.export_kwh == pytest.approx(0.03)
        assert integ.import_kwh == 0.0

    async def test_negative_watts_accumulate_import(self, hass):
        integ = _integrator(hass)
        integ.feed(-1000, now=T0)
        integ.feed(-1000, now=T0 + 30)  # 1000 W x 30 s = 8.33 Wh import
        assert integ.import_kwh == pytest.approx(1000 * 30 / 3600 / 1000)
        assert integ.export_kwh == 0.0

    async def test_sign_split_accumulates_separately(self, hass):
        """Export and import are separate accumulating totals, not a net.
        The trapezoidal rule averages the two samples across a sign
        change, so the crossing interval contributes ~0 — honest, and
        the totals still accumulate on each side."""
        integ = _integrator(hass)
        integ.feed(2000, now=T0)
        integ.feed(2000, now=T0 + 30)  # export += 2000 W x 30 s
        assert integ.export_kwh == pytest.approx(2000 * 30 / 3600 / 1000)
        assert integ.import_kwh == 0.0
        integ.feed(-2000, now=T0 + 60)  # crossing: avg 0 W -> ~0 Wh
        integ.feed(-2000, now=T0 + 90)  # import += 2000 W x 30 s
        assert integ.import_kwh == pytest.approx(2000 * 30 / 3600 / 1000)
        assert integ.export_kwh == pytest.approx(2000 * 30 / 3600 / 1000)

    async def test_zero_watts_contributes_nothing(self, hass):
        integ = _integrator(hass)
        integ.feed(0, now=T0)
        integ.feed(0, now=T0 + 30)
        assert integ.export_kwh == 0.0
        assert integ.import_kwh == 0.0

    async def test_gap_over_threshold_does_not_accumulate(self, hass):
        """A feed gap longer than the threshold (tier unavailable, HA
        suspended) re-baselines instead of fabricating energy."""
        integ = _integrator(hass)
        integ.feed(3600, now=T0)
        integ.feed(3600, now=T0 + GRID_ENERGY_MAX_GAP_SECONDS + 1)
        assert integ.export_kwh == 0.0

    async def test_gap_under_threshold_accumulates(self, hass):
        integ = _integrator(hass)
        integ.feed(3600, now=T0)
        integ.feed(3600, now=T0 + 30)  # 3600 W x 30 s = 0.03 kWh
        assert integ.export_kwh == pytest.approx(0.03)

    async def test_kwh_is_wh_over_1000(self, hass):
        integ = _integrator(hass)
        integ.feed(3600, now=T0)
        integ.feed(3600, now=T0 + 30)
        assert integ.export_kwh == integ.export_wh / 1000.0
        assert integ.import_kwh == integ.import_wh / 1000.0


# ---------------------------------------------------------------------------
# Persistence (HA Store)
# ---------------------------------------------------------------------------


class TestPersistence:
    async def test_save_before_restore_is_refused(self, hass):
        """The data-loss kill switch: an integrator that never loaded
        the store must not overwrite real totals — and must not raise
        either (the fast tier keeps serving)."""
        integ = _integrator(hass, "never-restored")
        called = 0
        original = integ._store.async_save

        async def counting_save(data):
            nonlocal called
            called += 1
            return await original(data)

        integ._store.async_save = counting_save
        integ.feed(1000, now=T0)
        await integ.async_save(now=T0)  # must NOT raise
        assert called == 0  # the write was refused

    async def test_roundtrip_persists_totals(self, hass):
        key = grid_energy_store_key("rt-test")
        integ = await _restored(hass, key)
        integ.feed(3600, now=T0)
        integ.feed(3600, now=T0 + 30)
        assert integ.export_kwh == pytest.approx(0.03)
        await integ.async_save(now=T0 + 30)

        again = GridEnergyIntegrator(hass, key)
        await again.async_restore()
        assert again.export_kwh == pytest.approx(0.03)
        assert again.import_kwh == 0.0
        # a fresh feed baselines onto the persisted totals: the first
        # sample after a restore never integrates across the gap
        again.feed(3600, now=T0 + 60)
        assert again.export_kwh == pytest.approx(0.03)

    async def test_maybe_save_is_throttled(self, hass, monkeypatch):
        integ = await _restored(hass, "throttle-test")
        writes = 0
        original = integ._store.async_save

        async def counting_save(data):
            nonlocal writes
            writes += 1
            return await original(data)

        monkeypatch.setattr(integ._store, "async_save", counting_save)
        integ.feed(1000, now=T0)
        await integ.async_maybe_save(now=T0)  # first save: never throttled
        assert writes == 1
        # shortly after: throttled, no second write
        integ.feed(1000, now=T0 + 1)
        await integ.async_maybe_save(now=T0 + 1)
        assert writes == 1
        # after the interval elapses: writes again
        integ.feed(1000, now=T0 + GRID_ENERGY_SAVE_INTERVAL_SECONDS + 1)
        await integ.async_maybe_save(now=T0 + GRID_ENERGY_SAVE_INTERVAL_SECONDS + 1)
        assert writes == 2

    async def test_restore_tolerates_corrupt_payload(self, hass, monkeypatch):
        integ = _integrator(hass, "bad-payload")

        async def bad_load():
            return {"export_wh": "not-a-float", "import_wh": None}

        monkeypatch.setattr(integ._store, "async_load", bad_load)
        await integ.async_restore()  # must not raise; zeroes and continues
        assert integ.export_kwh == 0.0
        assert integ.import_kwh == 0.0

    async def test_restore_tolerates_load_failure(self, hass, monkeypatch):
        integ = _integrator(hass, "load-failure")

        async def boom():
            raise OSError("disk on fire")

        monkeypatch.setattr(integ._store, "async_load", boom)
        await integ.async_restore()  # never raises
        assert integ.export_kwh == 0.0


# ---------------------------------------------------------------------------
# Tier wiring (real monotonic clock; short sleeps keep dt tiny)
# ---------------------------------------------------------------------------


class TestTierWiring:
    async def test_fast_tier_feeds_but_no_longer_publishes(self, hass, dongle):
        """The fast tier feeds the integrator; the derived keys moved to
        the slow tier 2026-12-24, so fast data must NOT carry them."""
        integ = await _restored(hass, grid_energy_store_key("fast-wiring"))
        coord = GoodWeFastCoordinator(
            hass,
            dongle.client(),
            config_entry=dongle.entry(),
            backoff_base=0.05,
            backoff_max=0.2,
            grid_integrator=integ,
        )
        dongle._coordinators.append(coord)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            # the verified power is decoded; the derived keys are not here
            assert data[DATA_KEY_GRID_EXCHANGE] == 33
            assert DATA_KEY_GRID_EXPORT_TOTAL not in data
            assert DATA_KEY_GRID_IMPORT_TOTAL not in data
            # first feed only baselines — nothing fabricated yet
            assert integ.export_kwh == 0.0
            assert integ.import_kwh == 0.0

            # drive the seed negative (import) and let real time pass
            dongle.slave.registers[35139] = 0xFFFF
            dongle.slave.registers[35140] = 0xE890  # -6000 W
            await asyncio.sleep(0.1)
            await coord.async_refresh()
            assert coord.data[DATA_KEY_GRID_EXCHANGE] == -6000
            # trapezoidal across the sign change: avg (-6000 + 33)/2 W
            # over ~0.1 s -> a tiny import, and export stays 0.
            assert integ.import_kwh > 0.0
            assert integ.export_kwh == 0.0
        finally:
            await coord.async_shutdown()

    async def test_slow_tier_injects_the_derived_totals(self, hass, dongle):
        """The slow tier reads the integrator's current totals into its
        data — the entities are displayed there now (re-tiered
        2026-12-24). Values are tick-rate independent."""
        integ = await _restored(hass, grid_energy_store_key("slow-inject"))
        integ.feed(6000, now=0.0)
        integ.feed(6000, now=60.0)  # 6000 W x 60 s = 0.1 kWh export
        slow = GoodWeSlowCoordinator(
            hass,
            dongle.client(),
            config_entry=dongle.entry(),
            backoff_base=0.05,
            backoff_max=0.2,
            grid_integrator=integ,
        )
        dongle._coordinators.append(slow)
        try:
            await slow.async_config_entry_first_refresh()
            data = slow.data
            assert data[DATA_KEY_GRID_EXPORT_TOTAL] == pytest.approx(0.1)
            assert data[DATA_KEY_GRID_IMPORT_TOTAL] == 0.0
        finally:
            await slow.async_shutdown()

    async def test_slow_tier_without_integrator_omits_keys(self, hass, dongle):
        slow = GoodWeSlowCoordinator(
            hass,
            dongle.client(),
            config_entry=dongle.entry(),
            backoff_base=0.05,
            backoff_max=0.2,
        )
        dongle._coordinators.append(slow)
        try:
            await slow.async_config_entry_first_refresh()
            assert DATA_KEY_GRID_EXPORT_TOTAL not in slow.data
            assert DATA_KEY_GRID_IMPORT_TOTAL not in slow.data
        finally:
            await slow.async_shutdown()

    async def test_failed_cycle_never_feeds(self, hass, dongle):
        """A tier outage becomes an honest gap: no feed, no fabrication."""
        integ = await _restored(hass, grid_energy_store_key("fast-gap"))
        coord = GoodWeFastCoordinator(
            hass,
            dongle.client(),
            config_entry=dongle.entry(),
            backoff_base=0.05,
            backoff_max=0.2,
            grid_integrator=integ,
        )
        dongle._coordinators.append(coord)
        try:
            await coord.async_config_entry_first_refresh()
            assert integ.export_kwh == 0.0
            dongle.slave.mode = "exc"  # every read fails from here on
            # async_refresh swallows update failures (fail budget), but
            # the integrator must never see a feed either way — and the
            # failed cycle rebaselines, so recovery never integrates
            # across the unknown-power window.
            await asyncio.sleep(0.1)
            await coord.async_refresh()
            assert integ.export_kwh == 0.0
            assert integ.import_kwh == 0.0
            # recovery baselines onto the gap, never integrates across it
            dongle.slave.mode = "ok"
            await asyncio.sleep(0.1)
            await coord.async_refresh()
            assert integ.export_kwh == 0.0
            assert integ.import_kwh == 0.0
        finally:
            await coord.async_shutdown()

    async def test_fast_tier_without_integrator_omits_keys(self, hass, dongle):
        coord = GoodWeFastCoordinator(
            hass,
            dongle.client(),
            config_entry=dongle.entry(),
            backoff_base=0.05,
            backoff_max=0.2,
        )
        dongle._coordinators.append(coord)
        try:
            await coord.async_config_entry_first_refresh()
            assert DATA_KEY_GRID_EXPORT_TOTAL not in coord.data
            assert DATA_KEY_GRID_IMPORT_TOTAL not in coord.data
        finally:
            await coord.async_shutdown()

    async def test_gap_threshold_makes_every_feed_rebaseline(self, hass, dongle, monkeypatch):
        """With the gap threshold at 0 s, even back-to-back feeds never
        accumulate — the honesty rule, enforced at the boundary."""
        monkeypatch.setattr(grid_energy, "GRID_ENERGY_MAX_GAP_SECONDS", 0.0)
        integ = await _restored(hass, grid_energy_store_key("fast-zero-gap"))
        coord = GoodWeFastCoordinator(
            hass,
            dongle.client(),
            config_entry=dongle.entry(),
            backoff_base=0.05,
            backoff_max=0.2,
            grid_integrator=integ,
        )
        dongle._coordinators.append(coord)
        try:
            await coord.async_config_entry_first_refresh()
            await asyncio.sleep(0.05)
            await coord.async_refresh()
            assert integ.export_kwh == 0.0
            assert integ.import_kwh == 0.0
        finally:
            await coord.async_shutdown()


# ---------------------------------------------------------------------------
# Platform level: entities exist, start at zero, retirements are real
# ---------------------------------------------------------------------------


class TestPlatformEntities:
    async def test_derived_entities_exist_and_start_at_zero(self, hass, dongle):
        await setup_entry(hass, dongle)
        export = hass.states.get("sensor.meter_grid_export_total")
        import_ = hass.states.get("sensor.meter_grid_import_total")
        assert export is not None
        assert import_ is not None
        # the fake seed (+33 W) only baselines on the first refresh
        assert export.state == "0.0"
        assert import_.state == "0.0"

    async def test_retired_entities_are_gone(self, hass, dongle):
        await setup_entry(hass, dongle)
        for entity_id in (
            "sensor.meter_energy_sell",
            "sensor.meter_energy_buy",
            "sensor.meter_energy_day_sell",
            "sensor.meter_energy_day_buy",
            "sensor.meter_connect_status",
            "sensor.inverter_bms_temperature_raw",
        ):
            assert hass.states.get(entity_id) is None, entity_id

    async def test_runtime_exposes_the_integrator(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        integrator = entry.runtime_data.grid_integrator
        assert isinstance(integrator, GridEnergyIntegrator)
        # the store key is entry-scoped
        assert integrator._store.key == grid_energy_store_key(entry.entry_id)