"""Coordinator behaviour against the fake GoodWe dongle (fake-slave level).

Covers: SOC decode (decimal address 37007, plain integer percent), exact-
address FC03 read strategy, fast-tier cadence, and the fail-safe (3
consecutive read failures -> unavailable + reconnect with backoff, stale
values never served as fresh).
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryState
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
from custom_components.goodwe_eha.coordinator import GoodWeEhaCoordinator
from custom_components.goodwe_eha.modbus import GoodWeModbusClient

from .fake_slave import FakeGoodWeSlave


class Dongle:
    """Fake dongle + everything created against it, with tidy teardown.

    pymodbus spawns background reconnect tasks when a connection drops;
    PHACC fails tests on lingering tasks, so the harness closes every
    client/coordinator it handed out before stopping the slave.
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
            data={CONF_HOST: self.host, CONF_PORT: self.port, CONF_UNIT_ID: DEFAULT_UNIT_ID},
            state=ConfigEntryState.SETUP_IN_PROGRESS,
        )
        kwargs.setdefault("backoff_base", 0.05)
        kwargs.setdefault("backoff_max", 0.2)
        made = GoodWeEhaCoordinator(
            hass,
            client if client is not None else self.client(),
            unit_id=DEFAULT_UNIT_ID,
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
    """SOC at decimal address 37007 decodes to the seeded integer 49."""
    coordinator = dongle.coordinator(hass)
    await coordinator.async_config_entry_first_refresh()

    assert coordinator.data["soc"] == 49
    # Exact-address FC03 batch only — no block walks, no FC04.
    assert dongle.slave.received_requests == [(DEFAULT_UNIT_ID, SOC_ADDRESS, 1)]
    assert SOC_ADDRESS == 37007


async def test_fast_tier_cadence_is_two_seconds(dongle, hass):
    """The coordinator polls on the fast tier (~2 s)."""
    coordinator = dongle.coordinator(hass)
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


async def test_reconnect_uses_backoff_and_reconnects(dongle, hass):
    """On the 3rd failure the client is torn down and reconnected with backoff."""
    client = dongle.client()
    coordinator = dongle.coordinator(hass, client=client)
    await coordinator.async_config_entry_first_refresh()

    reconnects = 0
    real_connect = client.connect

    async def counting_connect():
        nonlocal reconnects
        reconnects += 1
        return await real_connect()

    client.connect = counting_connect

    dongle.slave.mode = "drop"  # connection-level failures
    for _ in range(MAX_CONSECUTIVE_FAILURES):
        await coordinator.async_refresh()
    assert coordinator.is_available is False

    # Give the backoff reconnect task a moment to run.
    for _ in range(40):
        if reconnects >= 1:  # the backoff reconnect must fire
            break
        await asyncio.sleep(0.05)
    assert reconnects >= 1, (
        "coordinator must reconnect with backoff after going unavailable"
    )

    dongle.slave.mode = "ok"
    await coordinator.async_refresh()
    assert coordinator.is_available is True
    assert dongle.slave.received_requests  # reads resumed against the dongle


def test_config_defaults_follow_convention():
    """Unit id 247 and port 502 are the convention defaults (const check)."""
    assert DEFAULT_UNIT_ID == 247
    assert DEFAULT_PORT == 502
    assert CONF_HOST == "host" and CONF_PORT == "port" and CONF_UNIT_ID == "unit_id"