"""Ticket #5 — diagnostic tier for the undocumented regions (fake-slave).

Seam: GoodWeDiagnosticCoordinator against the fake dongle. Covers:

- The exposed subset is exactly the 35 addresses that MOVED during the
  2026-12-21 9-snapshot capture (48901-49014: 22; 60001-60255: 13), read
  as contiguous exact-address runs (ADR-0002: no block walks, no FC04).
  The ~330 static region addresses are deliberately NOT polled.
- Values decode raw (U16): the regions are undocumented, so no scale or
  meaning is guessed (GLOSSARY raw-only rule).
- Isolation: the diagnostic tier owns its failure budget — exhausting
  it (e.g. firmware drift making a run answer EXC2) must NOT blank the
  fast/slow tiers or the shared client socket (coordinator.py docstring
  requirement for ticket #5).
- Cadence: slow-tier interval by default (config registers and
  diagnostic regions are both "~10 s class" per GLOSSARY).
"""

from __future__ import annotations

import pytest

from custom_components.goodwe_eha.const import (
    DEFAULT_UNIT_ID,
    DIAGNOSTIC_ADDRESSES,
    DIAGNOSTIC_READ_PLAN,
    DIAGNOSTIC_REGION_48K,
    DIAGNOSTIC_REGION_60K,
    MAX_CONSECUTIVE_FAILURES,
    SLOW_SCAN_INTERVAL,
)
from custom_components.goodwe_eha.coordinator import (
    GoodWeDiagnosticCoordinator,
    GoodWeFastCoordinator,
    GoodWeSlowCoordinator,
    diagnostic_data_key,
)


def _seeded_diag(dongle, hass, client=None, *, owns_client=True) -> GoodWeDiagnosticCoordinator:
    return GoodWeDiagnosticCoordinator(
        hass,
        client if client is not None else dongle.client(),
        config_entry=dongle.entry(),
        owns_client=owns_client,
    )


class TestDiagnosticReadPlan:
    """Only the observed-moving subset, as exact-address runs."""

    async def test_read_plan_is_the_moving_subset_runs(self, dongle, hass):
        coord = _seeded_diag(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            expected = [
                (DEFAULT_UNIT_ID, base, count)
                for base, count in DIAGNOSTIC_READ_PLAN
            ]
            assert dongle.slave.received_requests == expected
        finally:
            await coord.async_shutdown()

    def test_subset_is_35_addresses_inside_the_two_regions(self):
        assert len(DIAGNOSTIC_ADDRESSES) == 35
        assert len(set(DIAGNOSTIC_ADDRESSES)) == 35
        lo48, hi48 = DIAGNOSTIC_REGION_48K
        lo60, hi60 = DIAGNOSTIC_REGION_60K
        for addr in DIAGNOSTIC_ADDRESSES:
            assert (lo48 <= addr <= hi48) or (lo60 <= addr <= hi60)

    def test_runs_never_span_unanswered_gaps(self):
        """Every run is contiguous and every address answered the scan."""
        answered = {
            48920, 48921, 48922, 48923, 48924, 48925, 48928, 48930, 48933,
            48936, 48939, 48940, 48943, 48946, 48947, 48949, 48979, 48980,
            48981, 48982, 48983, 48985,
            60072, 60073, 60080, 60084, 60086, 60088, 60090, 60092, 60095,
            60103, 60104, 60106, 60190,
        }
        assert set(DIAGNOSTIC_ADDRESSES) == answered

    async def test_cadence_defaults_to_slow_interval(self, dongle, hass):
        coord = _seeded_diag(dongle, hass)
        try:
            assert coord.update_interval.total_seconds() == SLOW_SCAN_INTERVAL
        finally:
            await coord.async_shutdown()


class TestDiagnosticDecodes:
    """Raw U16 passthrough — no scale guessed for undocumented regions."""

    async def test_values_decode_raw(self, dongle, hass):
        dongle.slave.registers.update(
            {48920: 1234, 48922: 3520, 48985: 0, 60086: 5000, 60190: 675}
        )
        coord = _seeded_diag(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            data = coord.data
            assert data[diagnostic_data_key(48920)] == 1234
            assert data[diagnostic_data_key(48922)] == 3520
            assert data[diagnostic_data_key(48985)] == 0
            assert data[diagnostic_data_key(60086)] == 5000
            assert data[diagnostic_data_key(60190)] == 675
        finally:
            await coord.async_shutdown()

    async def test_every_planned_address_is_present_in_data(self, dongle, hass):
        coord = _seeded_diag(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            for addr in DIAGNOSTIC_ADDRESSES:
                assert diagnostic_data_key(addr) in coord.data
        finally:
            await coord.async_shutdown()


class TestDiagnosticIsolation:
    """A diagnostic-tier outage must not touch the other tiers."""

    async def test_exhausted_budget_keeps_fast_slow_alive(self, dongle, hass):
        shared = dongle.client()
        diag = _seeded_diag(dongle, hass, client=shared, owns_client=False)
        slow = GoodWeSlowCoordinator(
            hass, shared, config_entry=dongle.entry(), owns_client=False
        )
        fast = GoodWeFastCoordinator(
            hass, shared, config_entry=dongle.entry(), owns_client=False
        )
        try:
            await diag.async_config_entry_first_refresh()
            await slow.async_config_entry_first_refresh()
            await fast.async_config_entry_first_refresh()
            assert diag.is_available is True

            # Remove one diagnostic run's addresses: EXC2 on that batch.
            base, count = DIAGNOSTIC_READ_PLAN[0]
            for addr in range(base, base + count):
                dongle.slave.registers.pop(addr, None)
            for _ in range(MAX_CONSECUTIVE_FAILURES):
                await diag.async_refresh()
            assert diag.is_available is False
            assert diag.serveable_data is None
            # The shared socket survives: register-level protocol errors
            # never tear down the transport.
            assert shared.connected is True

            await slow.async_refresh()
            await fast.async_refresh()
            assert slow.is_available is True
            assert fast.is_available is True
            assert slow.serveable_data is not None
            assert fast.serveable_data is not None
        finally:
            await diag.async_shutdown()
            await slow.async_shutdown()
            await fast.async_shutdown()
            await shared.close()

    async def test_transport_error_closes_shared_client(self, dongle, hass):
        """Only a transport failure closes the shared socket (ticket #2)."""
        shared = dongle.client()
        diag = _seeded_diag(dongle, hass, client=shared, owns_client=False)
        try:
            await diag.async_config_entry_first_refresh()
            dongle.slave.mode = "drop"
            for _ in range(MAX_CONSECUTIVE_FAILURES):
                await diag.async_refresh()
            assert diag.is_available is False
            assert shared.connected is False
        finally:
            dongle.slave.mode = "ok"
            await diag.async_shutdown()

    async def test_diagnostic_recovery_restores_data(self, dongle, hass):
        coord = _seeded_diag(dongle, hass)
        try:
            await coord.async_config_entry_first_refresh()
            base, count = DIAGNOSTIC_READ_PLAN[-1]
            saved = {addr: dongle.slave.registers.pop(addr) for addr in range(base, base + count)}
            for _ in range(MAX_CONSECUTIVE_FAILURES):
                await coord.async_refresh()
            assert coord.is_available is False

            dongle.slave.registers.update(saved)
            await coord.async_refresh()
            assert coord.is_available is True
            assert coord.data[diagnostic_data_key(base)] == saved[base]
        finally:
            await coord.async_shutdown()


class TestDiagnosticScopeGuards:
    """What the ticket forbids, asserted."""

    @pytest.mark.parametrize("forbidden", [35169, 37004, 37005, 37080])
    def test_ticket4_raw_registers_not_in_diagnostic_plan(self, forbidden):
        """Ticket #4 raw-only registers stay owned by the slow tier."""
        assert forbidden not in DIAGNOSTIC_ADDRESSES

    def test_tou_time_group_registers_not_exposed(self):
        """47547+ TOU time groups are not control entities (ticket #5)."""
        assert not any(47547 <= addr <= 47760 for addr in DIAGNOSTIC_ADDRESSES)

    def test_no_config_register_in_diagnostic_plan(self):
        """Config/status registers ride the slow tier, not the diag tier."""
        config_addrs = {
            42000, 42001, 42002, 42003, 42004, 42005,
            45350, 45356, 47000,
            47505, 47509, 47510, 47511, 47512,
            47545, 47546, 47612,
        }
        assert not config_addrs & set(DIAGNOSTIC_ADDRESSES)
