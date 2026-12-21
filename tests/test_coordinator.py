"""Coordinator behaviour against the fake GoodWe dongle (fake-slave level).

Covers: SOC decode (decimal address 37007, plain integer percent — now on
the slow tier per the ticket #2 amendment), exact-address FC03 read
strategy, tier cadences, and the fail-safe (3 consecutive read failures
-> unavailable + reconnect with backoff, stale values never served as
fresh). The two-tier architecture (fast power flow ~2 s / slow SOC + work
mode ~10 s) is covered in tests/test_tier_coordinators.py.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.goodwe_eha.const import (
    CONF_HOST,
    CONF_PORT,
    CONF_UNIT_ID,
    DEFAULT_PORT,
    DEFAULT_UNIT_ID,
    DOMAIN,
    FAST_SCAN_INTERVAL,
    MAX_CONSECUTIVE_FAILURES,
    SOC_ADDRESS,
)
from custom_components.goodwe_eha.coordinator import (
    GoodWeEhaCoordinator,
    GoodWeFastCoordinator,
)
from custom_components.goodwe_eha.modbus import GoodWeModbusClient, GoodWeModbusError

from .fake_slave import FakeGoodWeSlave


class Dongle:
    """Fake dongle + everything created against it, with tidy teardown.

    Closes every client/coordinator it handed out before stopping the slave
    so PHACC sees a clean event loop.
    """

    def __init__(self) -> None:
        self.slave = FakeGoodWeSlave()
        self._clients: list[GoodWeModbusClient] = []
        self._coordinators: list[GoodWeEhaCoordinator] = []

    @property
    def host(self) -> str:
        return self.slave.host

    @property
    def port(self) -> int:
        return self.slave.port

    def client(self, **kwargs) -> GoodWeModbusClient:
        """Client pointed at the fake slave with short test timeouts."""
        kwargs.setdefault("timeout", 0.3)
        kwargs.setdefault("retries", 0)
        made = GoodWeModbusClient(
            self.host, port=self.port, unit_id=DEFAULT_UNIT_ID, **kwargs
        )
        self._clients.append(made)
        return made

    def coordinator(self, hass, client: GoodWeModbusClient | None = None, **kwargs):
        """Coordinator bound to a mock config entry, pointed at the slave."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_HOST: self.host,
                CONF_PORT: self.port,
                CONF_UNIT_ID: DEFAULT_UNIT_ID,
            },
            state=ConfigEntryState.SETUP_IN_PROGRESS,
        )
        kwargs.setdefault("backoff_base", 0.05)
        kwargs.setdefault("backoff_max", 0.2)
        made = GoodWeEhaCoordinator(
            hass,
            client if client is not None else self.client(),
            config_entry=entry,
            **kwargs,
        )
        self._coordinators.append(made)
        return made

    async def start(self) -> None:
        await self.slave.start()

    async def close(self) -> None:
        for coordinator in self._coordinators:
            await coordinator.async_shutdown()
        for client in self._clients:
            await client.close()
        await self.slave.stop()
        # Let any cancelled background tasks finish so PHACC sees a clean loop.
        await asyncio.sleep(0)
        await asyncio.sleep(0)


@pytest.fixture
async def dongle():
    d = Dongle()
    await d.start()
    yield d
    await d.close()


async def test_soc_decodes_as_plain_integer_percent(dongle, hass):
    """SOC decodes to the seeded integer 49 (decimal address 37007).

    Adapted for the ticket #4 read-plan extension: SOC now rides the
    37004..37008 BMS block read (offset +3) alongside the rest of the
    slow-tier telemetry — still exact-address FC03 batches only, no
    block walks, no FC04.
    """
    coordinator = dongle.coordinator(hass)
    await coordinator.async_config_entry_first_refresh()

    assert coordinator.data["soc"] == 49
    # Exact-address FC03 batches only — no block walks, no FC04. The
    # BMS block (37004 x5) and the work-mode read (35187 x1) are both
    # in the plan; the full plan is asserted in test_slow_tier_telemetry.
    addrs = {
        (addr, count)
        for _unit, addr, count in dongle.slave.received_requests
    }
    assert (SOC_ADDRESS, 1) not in addrs  # no longer a standalone read
    assert (37004, 5) in addrs  # BMS block carrying SOC at +3
    assert SOC_ADDRESS == 37007


async def test_fast_tier_cadence_is_two_seconds(dongle, hass):
    """The fast-tier coordinator polls on the fast tier (~2 s).

    Adapted for the ticket #2 amendment: SOC moved to the slow tier, so
    the cadence test builds the fast-tier coordinator directly (the
    dongle helper's default coordinator is now the slow tier).
    """
    client = dongle.client()
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: dongle.host,
            CONF_PORT: dongle.port,
            CONF_UNIT_ID: DEFAULT_UNIT_ID,
        },
        state=ConfigEntryState.SETUP_IN_PROGRESS,
    )
    coordinator = GoodWeFastCoordinator(
        hass, client, config_entry=entry, backoff_base=0.05, backoff_max=0.2
    )
    dongle._coordinators.append(coordinator)
    await coordinator.async_config_entry_first_refresh()

    assert coordinator.update_interval == timedelta(seconds=FAST_SCAN_INTERVAL)
    assert FAST_SCAN_INTERVAL == 2


async def test_soc_updates_from_new_slave_value(dongle, hass):
    """A changed register value is picked up on the next poll."""
    coordinator = dongle.coordinator(hass)
    await coordinator.async_config_entry_first_refresh()
    assert coordinator.data["soc"] == 49

    dongle.slave.registers[SOC_ADDRESS] = 50
    await coordinator.async_refresh()
    assert coordinator.data["soc"] == 50


async def test_three_consecutive_failures_make_coordinator_unavailable(dongle, hass):
    """Fail-safe: 3 consecutive read failures -> unavailable, never stale-as-fresh."""
    coordinator = dongle.coordinator(hass)
    await coordinator.async_config_entry_first_refresh()
    assert coordinator.data["soc"] == 49
    assert coordinator.is_available is True

    dongle.slave.mode = "silent"  # reads now time out
    for i in range(MAX_CONSECUTIVE_FAILURES):
        await coordinator.async_refresh()
        # Failures 1 and 2 keep the last value; the 3rd flips unavailable.
        if i < MAX_CONSECUTIVE_FAILURES - 1:
            assert coordinator.is_available is True

    assert coordinator.is_available is False
    # Stale value is not served as fresh: the coordinator reports no
    # usable data once it has gone unavailable.
    assert coordinator.serveable_data is None


async def test_recovers_on_reconnect_after_failures(dongle, hass):
    """After the unavailable flip, a successful read restores availability."""
    coordinator = dongle.coordinator(hass)
    await coordinator.async_config_entry_first_refresh()

    dongle.slave.mode = "silent"
    for _ in range(MAX_CONSECUTIVE_FAILURES + 1):
        await coordinator.async_refresh()
    assert coordinator.is_available is False

    dongle.slave.mode = "ok"
    dongle.slave.registers[SOC_ADDRESS] = 42
    await coordinator.async_refresh()
    assert coordinator.is_available is True
    assert coordinator.serveable_data["soc"] == 42


async def test_failure_count_resets_on_success(dongle, hass):
    """Two failures then a success: counter resets, still available."""
    coordinator = dongle.coordinator(hass)
    await coordinator.async_config_entry_first_refresh()

    dongle.slave.mode = "silent"
    await coordinator.async_refresh()
    await coordinator.async_refresh()
    dongle.slave.mode = "ok"
    await coordinator.async_refresh()

    assert coordinator.consecutive_failures == 0
    assert coordinator.is_available is True


async def test_reconnect_uses_backoff_and_reconnects(dongle, hass, monkeypatch):
    """After the 3rd failure the client closes and polling backs off cleanly."""
    client = dongle.client()
    coordinator = dongle.coordinator(
        hass, client=client, backoff_base=5.0, backoff_max=20.0
    )
    await coordinator.async_config_entry_first_refresh()

    close_calls = 0
    real_close = client.close

    async def counting_close():
        nonlocal close_calls
        close_calls += 1
        await real_close()

    connect_calls = 0
    real_connect = client.connect

    async def counting_connect():
        nonlocal connect_calls
        connect_calls += 1
        return await real_connect()

    scheduled_delays: list[float] = []
    real_call_at = hass.loop.call_at

    def spy_call_at(when, callback, *args, **kwargs):
        if any(f"{DOMAIN} refresh interval" in repr(arg) for arg in args):
            scheduled_delays.append(when - int(hass.loop.time()))
        return real_call_at(when, callback, *args, **kwargs)

    monkeypatch.setattr(client, "close", counting_close)
    monkeypatch.setattr(client, "connect", counting_connect)
    monkeypatch.setattr(hass.loop, "call_at", spy_call_at)

    unsub = coordinator.async_add_listener(lambda: None)
    try:
        scheduled_delays.clear()
        dongle.slave.mode = "silent"

        # Failures 1 and 2: no backoff yet, no forced close.
        for _ in range(MAX_CONSECUTIVE_FAILURES - 1):
            await coordinator.async_refresh()
            assert isinstance(coordinator.last_exception, UpdateFailed)
            assert coordinator.last_exception.retry_after is None
            assert close_calls == 0
            assert client.connected is True

        # Failures 3, 4, 5, 6: close connection and double/cap retry_after.
        expected_delays = [5.0, 10.0, 20.0, 20.0]
        for idx, expected in enumerate(expected_delays, start=1):
            scheduled_delays.clear()
            await coordinator.async_refresh()
            assert coordinator.is_available is False
            assert close_calls == idx
            assert client.connected is False
            assert isinstance(coordinator.last_exception, UpdateFailed)
            assert coordinator.last_exception.retry_after == expected
            assert scheduled_delays
            assert scheduled_delays[-1] >= expected - 0.1

        # Recovery restores availability, resumes reads, and resets backoff.
        dongle.slave.mode = "ok"
        await coordinator.async_refresh()
        assert coordinator.is_available is True
        assert coordinator.consecutive_failures == 0
        assert client.connected is True
        assert dongle.slave.received_requests

        # A subsequent outage starts back at backoff_base (5.0 s).
        dongle.slave.mode = "silent"
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            await coordinator.async_refresh()
        assert isinstance(coordinator.last_exception, UpdateFailed)
        assert coordinator.last_exception.retry_after == 5.0
    finally:
        unsub()
        await coordinator.async_shutdown()


async def test_client_close_logs_no_error(dongle, caplog):
    """Closing the pymodbus client is synchronous and emits no TypeError log."""
    client = dongle.client()
    assert await client.connect() is True
    assert client.connected is True

    with caplog.at_level(logging.DEBUG, logger="custom_components.goodwe_eha.modbus"):
        await client.close()

    assert client.connected is False
    assert "error closing modbus client" not in caplog.text
    assert "TypeError" not in caplog.text


async def test_modbus_exception_response_triggers_fail_safe(dongle, hass):
    """FC03 exception responses (mode='exc') count toward the failure budget."""
    coordinator = dongle.coordinator(hass)
    await coordinator.async_config_entry_first_refresh()

    dongle.slave.mode = "exc"
    for _ in range(MAX_CONSECUTIVE_FAILURES):
        await coordinator.async_refresh()

    assert coordinator.is_available is False
    assert coordinator.serveable_data is None


async def test_short_response_raises_modbus_error_and_triggers_fail_safe(dongle, hass):
    """FC03 returning fewer registers than requested triggers fail-safe."""
    client = dongle.client()
    assert await client.connect() is True
    dongle.slave.mode = "short"
    with pytest.raises(GoodWeModbusError, match="returned 0 registers"):
        await client.read_holding_registers(SOC_ADDRESS, 1)

    coordinator = dongle.coordinator(hass, client=client)
    for _ in range(MAX_CONSECUTIVE_FAILURES):
        await coordinator.async_refresh()

    assert coordinator.is_available is False
    assert coordinator.serveable_data is None


async def test_out_of_range_soc_sentinel_counts_as_failure(dongle, hass):
    """0xFFFF fill values are rejected and never served as SOC percent."""
    coordinator = dongle.coordinator(hass)
    await coordinator.async_config_entry_first_refresh()
    assert coordinator.data["soc"] == 49

    dongle.slave.registers[SOC_ADDRESS] = 0xFFFF
    for _ in range(MAX_CONSECUTIVE_FAILURES):
        await coordinator.async_refresh()

    assert coordinator.is_available is False
    assert coordinator.serveable_data is None


async def test_listener_notified_once_on_unavailable_transition(dongle, hass):
    """Listeners fire once on failure #3, not repeatedly on failures #4 and #5."""
    coordinator = dongle.coordinator(hass)
    await coordinator.async_config_entry_first_refresh()

    notifications = 0

    def on_update() -> None:
        nonlocal notifications
        notifications += 1

    unsub = coordinator.async_add_listener(on_update)
    try:
        dongle.slave.mode = "silent"
        # Failure 1 transitions last_update_success True -> False (HA notifies).
        await coordinator.async_refresh()
        assert notifications == 1
        # Failure 2 stays failing below budget (no extra notification).
        await coordinator.async_refresh()
        assert notifications == 1
        # Failure 3 crosses the unavailable threshold (notify once).
        await coordinator.async_refresh()
        assert notifications == 2
        # Failures 4 and 5 stay unavailable (no listener churn).
        await coordinator.async_refresh()
        await coordinator.async_refresh()
        assert notifications == 2
    finally:
        unsub()


async def test_coordinator_shutdown_calls_super(dongle, hass):
    """async_shutdown cancels HA coordinator scheduling and stop listeners."""
    coordinator = dongle.coordinator(hass)
    await coordinator.async_config_entry_first_refresh()
    unsub = coordinator.async_add_listener(lambda: None)
    try:
        await coordinator.async_shutdown()
        assert coordinator._shutdown_requested is True
        assert coordinator._unsub_refresh is None
        assert coordinator._unsub_shutdown is None
    finally:
        unsub()


def test_config_defaults_follow_convention():
    """Unit id 247 and port 502 are the convention defaults (const check)."""
    assert DEFAULT_UNIT_ID == 247
    assert DEFAULT_PORT == 502
    assert CONF_HOST == "host"
    assert CONF_PORT == "port"
    assert CONF_UNIT_ID == "unit_id"
