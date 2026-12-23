"""Ticket #15: opt-in control plumbing + guarded write path.

Covers the acceptance criteria and audit hardening:
* control OFF -> zero write function codes ever reach the device;
* control ON  -> whitelist, per-register cooldown, rolling 24h budget
  (with window rollover), attempt-2 budget/cooldown accounting,
  concurrent lock serialization, protocol fast-fail, transport socket
  close before retry, readback-only retry on verify timeout,
  verify-mismatch dedicated notify sink + no blind retry;
* ``write_lever`` -> fresh FC03 read preserving app-updated week bits,
  idempotent no-op skipping FC16/budget/cooldown, mode_word/type-0
  refusal;
* lifecycle -> opt-in spawn/teardown on unload, reconfigure, and
  ``EVENT_HOMEASSISTANT_STOP``.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from homeassistant.const import EVENT_HOMEASSISTANT_STOP

from custom_components.goodwe_eha.const import (
    CONF_ENABLE_CONTROL,
    WRITE_BUDGET_WINDOW_SECONDS,
    WRITE_COOLDOWN_SECONDS,
    WRITE_DAILY_BUDGET,
)
from custom_components.goodwe_eha.control import (
    AddressNotAllowed,
    ControlWritePath,
    InvalidLeverState,
    WriteBudgetExhausted,
    WriteCooldownActive,
    WriteGuard,
    WriteVerifyMismatch,
)
from custom_components.goodwe_eha.modbus import GoodWeProtocolError, GoodWeTransportError

from .helpers import setup_entry

G1_TYPE = 47549  # group 1 type byte (field-proven lever register)
G2_TYPE = 47555  # group 2 type byte
OFF_VALUE = 0x067F
ON_VALUE = 0xF97F


class FakeClock:
    """Injectable monotonic clock for cooldown and rolling budget semantics."""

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
    budget_window_seconds: float = WRITE_BUDGET_WINDOW_SECONDS,
    clock: FakeClock | None = None,
    sleep: Any = instant_sleep,
    notify_mismatch: NotifyCollector | None = None,
) -> tuple[ControlWritePath, WriteGuard, FakeClock, NotifyCollector]:
    """Library-level write path against the fake slave, injected timing."""
    clock = clock if clock is not None else FakeClock()
    guard = WriteGuard(
        cooldown_seconds=cooldown_seconds,
        daily_budget=daily_budget,
        budget_window_seconds=budget_window_seconds,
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
        notify_mismatch=notify_mismatch,
    )
    return path, guard, clock, notify


# --- WriteGuard: pure policy ------------------------------------------------


def test_guard_whitelist_rejects_unproven_addresses() -> None:
    guard = WriteGuard()
    # Ticket #30 (T12): the whitelist is the TOU levers PLUS the
    # fast-charge pair 47545/47546 (proven 2026-12-23 — issue #18 /
    # vault A.6). Unproven addresses stay rejected.
    assert guard.allowed_addresses == frozenset({G1_TYPE, G2_TYPE, 47545, 47546})
    guard.check(G1_TYPE)
    with pytest.raises(AddressNotAllowed):
        guard.check(48003)
    with pytest.raises(AddressNotAllowed):
        guard.check(47559)
    assert guard.writes_used == 0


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
    guard.check(G1_TYPE)
    guard.check(G2_TYPE)


def test_guard_budget_counts_attempts_and_rolls_over_24h() -> None:
    clock = FakeClock()
    guard = WriteGuard(daily_budget=2, cooldown_seconds=0.0, time_fn=clock)
    guard.check(G1_TYPE)
    guard.record(G1_TYPE)
    clock.advance(100)
    guard.check(G2_TYPE)
    guard.record(G2_TYPE)
    assert guard.writes_remaining == 0
    with pytest.raises(WriteBudgetExhausted):
        guard.check(G1_TYPE)
    assert guard.writes_remaining == 0

    # Advance past the first write's 24h window: one slot frees up.
    clock.advance(WRITE_BUDGET_WINDOW_SECONDS - 100)
    assert guard.writes_used == 1
    assert guard.writes_remaining == 1
    guard.check(G1_TYPE)

    # Advance past the second write's 24h window: full budget restored.
    clock.advance(100)
    assert guard.writes_used == 0
    assert guard.writes_remaining == 2


# --- ControlWritePath vs the fake slave --------------------------------------


async def test_write_success_sticks_and_returns_readback(dongle: Any) -> None:
    path, guard, _clock, notify = make_path(dongle)
    result = await path.write(G1_TYPE, OFF_VALUE)
    assert result == OFF_VALUE
    assert dongle.slave.registers[G1_TYPE] == OFF_VALUE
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
    assert len(dongle.slave.received_writes) == 1
    assert notify.messages
    clock.advance(WRITE_COOLDOWN_SECONDS)
    assert await path.write(G1_TYPE, ON_VALUE) == ON_VALUE
    assert dongle.slave.registers[G1_TYPE] == ON_VALUE


async def test_write_budget_21st_write_rejected_and_notified(dongle: Any) -> None:
    path, guard, _clock, notify = make_path(dongle)
    for i in range(WRITE_DAILY_BUDGET):
        value = ON_VALUE if i % 2 == 0 else OFF_VALUE
        assert await path.write(G1_TYPE, value) == value
    with pytest.raises(WriteBudgetExhausted):
        await path.write(G1_TYPE, ON_VALUE)
    assert guard.writes_used == WRITE_DAILY_BUDGET
    assert len(dongle.slave.received_writes) == WRITE_DAILY_BUDGET
    assert any("budget" in m for m in notify.messages)


async def test_verify_mismatch_no_blind_retry_and_separate_sink(dongle: Any) -> None:
    dongle.slave.write_mode = "ignore"
    mismatch_notify = NotifyCollector()
    path, _guard, _clock, notify = make_path(dongle, notify_mismatch=mismatch_notify)
    with pytest.raises(WriteVerifyMismatch):
        await path.write(G1_TYPE, OFF_VALUE)
    assert len(dongle.slave.received_writes) == 1
    assert dongle.slave.registers[G1_TYPE] == ON_VALUE
    assert notify.messages == []
    assert any("did not stick" in m for m in mismatch_notify.messages)


async def test_transient_failure_retries_once_counts_budget_refreshes_cooldown_and_closes_socket(
    dongle: Any,
) -> None:
    clock = FakeClock()
    close_calls = 0

    async def restore_and_advance(seconds: float) -> None:
        clock.advance(seconds)
        dongle.slave.mode = "ok"

    path, guard, clock, notify = make_path(
        dongle,
        cooldown_seconds=WRITE_COOLDOWN_SECONDS,
        clock=clock,
        sleep=restore_and_advance,
    )
    orig_close = path._client.close

    async def tracked_close() -> None:
        nonlocal close_calls
        close_calls += 1
        await orig_close()

    path._client.close = tracked_close  # type: ignore[method-assign]
    dongle.slave.mode = "silent"
    result = await path.write(G1_TYPE, OFF_VALUE)
    assert result == OFF_VALUE
    assert len(dongle.slave.received_writes) == 2
    assert close_calls == 1  # stale socket closed before retry
    assert guard.writes_used == 2  # retry consumes budget slot
    assert notify.messages == []
    # Cooldown was refreshed at attempt 2, so an immediate follow-up is rejected.
    with pytest.raises(WriteCooldownActive):
        await path.write(G1_TYPE, ON_VALUE)


async def test_transient_failure_twice_raises_and_notifies(dongle: Any) -> None:
    sleeps: list[float] = []

    async def keep_silent(seconds: float) -> None:
        sleeps.append(seconds)

    dongle.slave.mode = "silent"
    path, guard, _clock, notify = make_path(dongle, sleep=keep_silent)
    with pytest.raises(GoodWeTransportError):
        await path.write(G1_TYPE, OFF_VALUE)
    assert len(dongle.slave.received_writes) == 2
    assert guard.writes_used == 2
    assert len(sleeps) == 1
    assert any("failed twice" in m for m in notify.messages)


async def test_protocol_rejection_fails_fast_without_retry(dongle: Any) -> None:
    sleeps: list[float] = []

    async def track_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    dongle.slave.write_mode = "exc"
    path, guard, _clock, notify = make_path(dongle, sleep=track_sleep)
    with pytest.raises(GoodWeProtocolError):
        await path.write(G1_TYPE, OFF_VALUE)
    assert len(dongle.slave.received_writes) == 1
    assert guard.writes_used == 1
    assert sleeps == []
    assert any("rejected by device" in m for m in notify.messages)


async def test_readback_timeout_after_write_retries_readback_only(dongle: Any) -> None:
    """If FC16 succeeded and FC03 verify times out, never re-issue FC16."""
    path, guard, _clock, notify = make_path(dongle)
    orig_read = path._client.read_holding_registers
    read_calls = 0

    async def flaky_read(address: int, count: int = 1) -> list[int]:
        nonlocal read_calls
        read_calls += 1
        if read_calls == 1:
            raise GoodWeTransportError("simulated verify timeout")
        return await orig_read(address, count)

    path._client.read_holding_registers = flaky_read  # type: ignore[method-assign]
    result = await path.write(G1_TYPE, OFF_VALUE)
    assert result == OFF_VALUE
    assert len(dongle.slave.received_writes) == 1  # FC16 sent ONCE only
    assert read_calls == 2  # FC03 retried once
    assert guard.writes_used == 1
    assert notify.messages == []


async def test_concurrent_writes_preserve_cooldown_under_lock(dongle: Any) -> None:
    """Call B waiting on Call A's lock must stamp cooldown when B actually runs."""
    clock = FakeClock()
    gate = asyncio.Event()
    entered_sleep = asyncio.Event()

    async def controlled_sleep(seconds: float) -> None:
        if seconds == WRITE_COOLDOWN_SECONDS:
            entered_sleep.set()
            await gate.wait()
            clock.advance(seconds)
            dongle.slave.mode = "ok"

    path, _guard, clock, _notify = make_path(
        dongle,
        cooldown_seconds=WRITE_COOLDOWN_SECONDS,
        clock=clock,
        sleep=controlled_sleep,
    )
    path._retry_delay = WRITE_COOLDOWN_SECONDS
    dongle.slave.mode = "silent"
    task_a = asyncio.create_task(path.write(G1_TYPE, OFF_VALUE))
    await entered_sleep.wait()
    task_b = asyncio.create_task(path.write(G2_TYPE, ON_VALUE))
    await asyncio.sleep(0)  # let task_b block on _write_lock
    gate.set()
    assert await task_a == OFF_VALUE
    assert await task_b == ON_VALUE
    # Immediately after Call B ran at t=1060, G2_TYPE cooldown must still be active.
    with pytest.raises(WriteCooldownActive):
        await path.write(G2_TYPE, OFF_VALUE)


async def test_write_out_of_whitelist_never_reaches_device(dongle: Any) -> None:
    path, _guard, _clock, notify = make_path(dongle)
    with pytest.raises(AddressNotAllowed):
        await path.write(47559, OFF_VALUE)
    assert dongle.slave.received_writes == []
    assert notify.messages


async def test_write_lever_fresh_read_preserves_app_week_bits(dongle: Any) -> None:
    dongle.slave.registers[G1_TYPE] = 0xF915  # ON, custom week bits 0x15
    path, guard, _clock, _notify = make_path(dongle)
    verified = await path.write_lever(G1_TYPE, False)
    assert verified == 0x0615
    assert dongle.slave.received_writes == [(247, G1_TYPE, (0x0615,))]
    assert guard.writes_used == 1


async def test_write_lever_idempotent_noop_skips_write_and_budget(dongle: Any) -> None:
    dongle.slave.registers[G1_TYPE] = 0xF97F  # already armed
    path, guard, _clock, _notify = make_path(dongle)
    verified = await path.write_lever(G1_TYPE, True)
    assert verified == 0xF97F
    assert dongle.slave.received_writes == []
    assert guard.writes_used == 0


@pytest.mark.parametrize("bad_word", [0x0000, 0x007F, 0xFF7F])
async def test_write_lever_refuses_zero_or_type0_mode_word(
    dongle: Any, bad_word: int
) -> None:
    dongle.slave.registers[G1_TYPE] = bad_word
    path, guard, _clock, notify = make_path(dongle)
    with pytest.raises(InvalidLeverState):
        await path.write_lever(G1_TYPE, True)
    assert dongle.slave.received_writes == []
    assert guard.writes_used == 0
    assert any("refusing write" in m for m in notify.messages)


# --- HA-level: spawn/teardown mechanics + the no-write promise ---------------


async def test_control_off_never_writes_and_spawns_nothing(
    hass: Any, dongle: Any
) -> None:
    entry = await setup_entry(hass, dongle)
    assert entry.runtime_data.control is None
    assert entry.runtime_data.tou_bridge is None
    await asyncio.sleep(0.05)
    await hass.async_block_till_done()
    assert dongle.slave.received_writes == []
    assert dongle.slave.received_requests


async def test_control_on_spawns_surface(hass: Any, dongle: Any) -> None:
    entry = await setup_entry(hass, dongle, enable_control=True)
    runtime = entry.runtime_data
    assert runtime.control is not None
    assert runtime.tou_bridge is not None


async def test_event_homeassistant_stop_shuts_down_runtime(
    hass: Any, dongle: Any
) -> None:
    entry = await setup_entry(hass, dongle, enable_control=True)
    runtime = entry.runtime_data
    assert runtime.client.connected is True
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert runtime.client.connected is False
    assert runtime.tou_bridge._unsub is None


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
    assert entry.runtime_data.tou_bridge is not None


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
    assert entry.runtime_data.tou_bridge is None