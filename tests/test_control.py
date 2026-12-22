"""Ticket #15: opt-in control plumbing + guarded write path.

Covers the acceptance criteria:
* control OFF -> zero write function codes ever reach the device (the
  v0.1.0 shipped promise, now tested against the fake slave);
* control ON  -> the write path works against the fake slave: cooldown,
  daily budget (21st write rejected + notified), verify-mismatch (no blind
  retry + notified), and transient failure (exactly one retry);
* spawn/teardown mechanics: the control surface (write path + slot-table
  poll hook) exists only under the opt-in and is stopped on unload;
* the reconfigure flow toggles the surface end-to-end.

Write semantics are exercised library-level against the real fake slave
with injected timing (clock/sleep/notify); HA-level tests cover setup,
teardown, and the config flow.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from custom_components.goodwe_eha.const import (
    CONF_ENABLE_CONTROL,
    WRITE_COOLDOWN_SECONDS,
    WRITE_DAILY_BUDGET,
)
from custom_components.goodwe_eha.control import (
    AddressNotAllowed,
    ControlWritePath,
    SlotTablePoller,
    WriteBudgetExhausted,
    WriteCooldownActive,
    WriteGuard,
    WriteVerifyMismatch,
)
from custom_components.goodwe_eha.modbus import GoodWeTransportError

from .helpers import setup_entry

G1_TYPE = 47549  # group 1 type byte (field-proven lever register)
G2_TYPE = 47555  # group 2 type byte
OFF_VALUE = 0x067F
ON_VALUE = 0xF97F


class FakeClock:
    """Injectable monotonic clock for cooldown semantics."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class NotifyCollector:
    """Collects control-write-path notifications."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    async def __call__(self, message: str) -> None:
        self.messages.append(message)


async def instant_sleep(_seconds: float) -> None:
    """Test sleep hook: never actually waits."""


def make_path(
    dongle: Any,
    *,
    cooldown_seconds: float = 0.0,
    daily_budget: int = WRITE_DAILY_BUDGET,
    clock: FakeClock | None = None,
    sleep: Any = instant_sleep,
) -> tuple[ControlWritePath, WriteGuard, FakeClock, NotifyCollector]:
    """Library-level write path against the fake slave, injected timing."""
    clock = clock if clock is not None else FakeClock()
    guard = WriteGuard(
        cooldown_seconds=cooldown_seconds,
        daily_budget=daily_budget,
        time_fn=clock,
    )
    notify = NotifyCollector()
    path = ControlWritePath(
        dongle.client(),
        guard,
        verify_delay=0.0,
        retry_delay=0.0,
        sleep=sleep,
        notify=notify,
    )
    return path, guard, clock, notify


# --- WriteGuard: pure policy ------------------------------------------------


def test_guard_whitelist_rejects_unproven_addresses() -> None:
    """Only the field-proven type bytes are writable; everything else is
    rejected before any I/O (ticket #18: the firmware silently accepts
    writes elsewhere, so the guard is the only feedback)."""
    guard = WriteGuard()
    assert guard.allowed_addresses == frozenset({G1_TYPE, G2_TYPE})
    guard.check(G1_TYPE)  # whitelisted: passes
    with pytest.raises(AddressNotAllowed):
        guard.check(48003)  # read-only status register
    with pytest.raises(AddressNotAllowed):
        guard.check(47559)  # group 3: writable-but-dead region (#18)
    assert guard.writes_used == 0  # rejections never consume budget


def test_guard_cooldown_is_per_register() -> None:
    clock = FakeClock()
    guard = WriteGuard(cooldown_seconds=WRITE_COOLDOWN_SECONDS, time_fn=clock)
    guard.record(G1_TYPE)
    with pytest.raises(WriteCooldownActive):
        guard.check(G1_TYPE)
    clock.advance(WRITE_COOLDOWN_SECONDS - 1)
    with pytest.raises(WriteCooldownActive):
        guard.check(G1_TYPE)
    clock.advance(1)
    guard.check(G1_TYPE)  # cooldown elapsed
    guard.check(G2_TYPE)  # different register: unaffected


def test_guard_budget_counts_attempts_not_rejections() -> None:
    guard = WriteGuard(daily_budget=2, cooldown_seconds=0.0)
    guard.check(G1_TYPE)
    guard.record(G1_TYPE)
    guard.check(G2_TYPE)
    guard.record(G2_TYPE)
    assert guard.writes_remaining == 0
    with pytest.raises(WriteBudgetExhausted):
        guard.check(G1_TYPE)
    assert guard.writes_remaining == 0  # never negative


# --- ControlWritePath vs the fake slave --------------------------------------


async def test_write_success_sticks_and_returns_readback(dongle: Any) -> None:
    path, guard, _clock, notify = make_path(dongle)
    result = await path.write(G1_TYPE, OFF_VALUE)
    assert result == OFF_VALUE
    assert dongle.slave.registers[G1_TYPE] == OFF_VALUE  # store updated
    assert dongle.slave.received_writes == [(247, G1_TYPE, (OFF_VALUE,))]
    assert guard.writes_used == 1
    assert notify.messages == []


async def test_write_cooldown_blocks_second_attempt(dongle: Any) -> None:
    clock = FakeClock()
    path, _guard, clock, notify = make_path(
        dongle, cooldown_seconds=WRITE_COOLDOWN_SECONDS, clock=clock
    )
    assert await path.write(G1_TYPE, OFF_VALUE) == OFF_VALUE
    with pytest.raises(WriteCooldownActive):
        await path.write(G1_TYPE, ON_VALUE)
    assert len(dongle.slave.received_writes) == 1  # rejection: device untouched
    assert notify.messages  # rejections are never silently dropped
    clock.advance(WRITE_COOLDOWN_SECONDS)
    assert await path.write(G1_TYPE, ON_VALUE) == ON_VALUE
    assert dongle.slave.registers[G1_TYPE] == ON_VALUE


async def test_write_budget_21st_write_rejected_and_notified(dongle: Any) -> None:
    """The literal acceptance criterion: with the default budget of 20,
    writes 1..20 succeed and the 21st is rejected with a notification."""
    path, guard, _clock, notify = make_path(dongle)
    for i in range(WRITE_DAILY_BUDGET):
        value = ON_VALUE if i % 2 == 0 else OFF_VALUE
        assert await path.write(G1_TYPE, value) == value
    with pytest.raises(WriteBudgetExhausted):
        await path.write(G1_TYPE, ON_VALUE)
    assert guard.writes_used == WRITE_DAILY_BUDGET
    assert len(dongle.slave.received_writes) == WRITE_DAILY_BUDGET
    assert any("budget" in m for m in notify.messages)


async def test_verify_mismatch_no_blind_retry(dongle: Any) -> None:
    """SEMS-revert signature: the device answers the write but the value
    never sticks. One write attempt only (no blind retry), notify fired."""
    dongle.slave.write_mode = "ignore"
    path, _guard, _clock, notify = make_path(dongle)
    with pytest.raises(WriteVerifyMismatch):
        await path.write(G1_TYPE, OFF_VALUE)
    assert len(dongle.slave.received_writes) == 1  # NO retry
    assert dongle.slave.registers[G1_TYPE] == ON_VALUE  # store never changed
    assert any("did not stick" in m for m in notify.messages)


async def test_transient_failure_exactly_one_retry(dongle: Any) -> None:
    """Attempt 1 times out (silent dongle); the retry succeeds; the write
    path slept exactly the retry delay between attempts."""
    sleeps: list[float] = []

    async def restore_then_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        dongle.slave.mode = "ok"  # the retry attempt must find a live dongle

    dongle.slave.mode = "silent"
    path, _guard, _clock, notify = make_path(dongle, sleep=restore_then_sleep)
    result = await path.write(G1_TYPE, OFF_VALUE)
    assert result == OFF_VALUE
    assert len(dongle.slave.received_writes) == 2  # attempt 1 + one retry
    assert sleeps == [0.0, 0.0]  # retry_delay + verify_delay, nothing more
    assert notify.messages == []


async def test_transient_failure_twice_raises_and_notifies(dongle: Any) -> None:
    """Both attempts fail on the wire: the transport error propagates
    (coordinators own reconnection) and the failure is notified."""
    sleeps: list[float] = []

    async def keep_silent(seconds: float) -> None:
        sleeps.append(seconds)

    dongle.slave.mode = "silent"
    path, _guard, _clock, notify = make_path(dongle, sleep=keep_silent)
    with pytest.raises(GoodWeTransportError):
        await path.write(G1_TYPE, OFF_VALUE)
    assert len(dongle.slave.received_writes) == 2  # exactly one retry
    assert len(sleeps) == 1  # only the retry delay; no verify sleep reached
    assert any("failed twice" in m for m in notify.messages)


async def test_write_out_of_whitelist_never_reaches_device(dongle: Any) -> None:
    path, _guard, _clock, notify = make_path(dongle)
    with pytest.raises(AddressNotAllowed):
        await path.write(47559, OFF_VALUE)  # group 3 region (#18)
    assert dongle.slave.received_writes == []
    assert notify.messages


# --- SlotTablePoller (the #16 watchdog's hook) -------------------------------


async def test_slot_poller_snapshots_and_survives_failures(dongle: Any) -> None:
    client = dongle.client(timeout=0.05)  # short timeouts: silent polls fail fast
    seen: list[tuple[int, ...]] = []
    poller = SlotTablePoller(
        client,
        interval=0.01,
        sleep=lambda _s: asyncio.sleep(0),  # spin fast; the test drives timing
    )
    poller.add_listener(seen.append)
    poller.async_start()
    try:
        await asyncio.sleep(0.15)
        assert poller.snapshot is not None
        assert len(poller.snapshot) == 12  # 47547..47558
        assert poller.snapshot[2] == ON_VALUE  # seeded g1 type byte
        assert seen  # listener received snapshots
        # A failed poll (silent dongle) must not kill the loop: snapshots
        # freeze at the last good value and polling resumes after recovery.
        dongle.slave.mode = "silent"
        frozen = poller.snapshot
        await asyncio.sleep(0.2)
        assert poller.snapshot == frozen
        dongle.slave.mode = "ok"
        dongle.slave.registers[G1_TYPE] = OFF_VALUE
        await asyncio.sleep(0.2)
        assert poller.snapshot is not None
        assert poller.snapshot[2] == OFF_VALUE  # recovered and refreshed
    finally:
        await poller.async_stop()
        assert poller._task is None or poller._task.done()


# --- HA-level: spawn/teardown mechanics + the no-write promise ---------------


async def test_control_off_never_writes_and_spawns_nothing(
    hass: Any, dongle: Any
) -> None:
    """The v0.1.0 promise, tested: with control off (the default), setup,
    polling, and teardown never produce a single write function code, and
    no control surface exists."""
    entry = await setup_entry(hass, dongle)
    assert entry.runtime_data.control is None
    assert entry.runtime_data.slot_poller is None
    # Let the polling tiers run a few cycles.
    await asyncio.sleep(0.05)
    await hass.async_block_till_done()
    assert dongle.slave.received_writes == []
    assert dongle.slave.received_requests  # reads definitely happened


async def test_control_on_spawns_surface_and_polls_immediately(
    hass: Any, dongle: Any
) -> None:
    entry = await setup_entry(hass, dongle, enable_control=True)
    runtime = entry.runtime_data
    assert runtime.control is not None
    assert runtime.slot_poller is not None
    await hass.async_block_till_done()
    # The poll hook runs immediately on start: a snapshot exists right away.
    assert runtime.slot_poller.snapshot is not None
    assert len(runtime.slot_poller.snapshot) == 12


async def test_unload_stops_the_slot_poller(hass: Any, dongle: Any) -> None:
    entry = await setup_entry(hass, dongle, enable_control=True)
    poller = entry.runtime_data.slot_poller
    assert poller is not None
    await hass.async_block_till_done()
    assert poller._task is not None and not poller._task.done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert poller._task is None or poller._task.done()


# --- HA-level: the reconfigure toggle ----------------------------------------


async def test_reconfigure_enable_control_spawns_surface(
    hass: Any, dongle: Any
) -> None:
    entry = await setup_entry(hass, dongle)
    assert entry.runtime_data.control is None

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] == "form"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "host": dongle.host,
            "port": dongle.port,
            "unit_id": 247,
            CONF_ENABLE_CONTROL: True,
        },
    )
    await hass.async_block_till_done()
    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_ENABLE_CONTROL] is True
    assert entry.runtime_data.control is not None
    assert entry.runtime_data.slot_poller is not None


async def test_reconfigure_disable_control_tears_down_surface(
    hass: Any, dongle: Any
) -> None:
    entry = await setup_entry(hass, dongle, enable_control=True)
    assert entry.runtime_data.control is not None

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "host": dongle.host,
            "port": dongle.port,
            "unit_id": 247,
            CONF_ENABLE_CONTROL: False,
        },
    )
    await hass.async_block_till_done()
    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_ENABLE_CONTROL] is False
    assert entry.runtime_data.control is None
    assert entry.runtime_data.slot_poller is None