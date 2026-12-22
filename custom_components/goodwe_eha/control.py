"""Opt-in control write path (ticket #15).

The guarded write machinery every control consumer (#16 readback/watchdog,
#17 levers and ``set_tou_group``) sits on top of. Design settled in the
2026-12-22 grilling — do not relitigate here:

* **Opt-in.** Nothing in this module is instantiated unless the config
  entry's ``enable_control`` is true (default false). With control off the
  integration issues zero write function codes — the fake-slave tests
  assert exactly that.
* **Single-flight, dedicated.** Writes serialize on their own lock and are
  never batched with or joined to a polling tier. A stuck write costs at
  most one client timeout and cannot corrupt a read session: pymodbus
  transaction matching keeps the shared TCP stream sane, and the client's
  own lock serializes at the transport level.
* **Whitelist first.** Only field-proven writable addresses
  (``TOU_TYPE_BYTE_ADDRESSES``) ever reach the device. Ticket #18 proved
  the firmware silently accepts writes to arbitrary addresses (group-3
  region: writable, retained on readback, functionally dead), so device
  feedback alone cannot catch a buggy automation's wrong-address write —
  the guard rejects it before any I/O.
* **Cooldown + budget.** Per-register 60 s cooldown and a 20-write daily
  budget (in-memory; resets on integration reload) bound SEMS write
  endurance. The budget slot is consumed at attempt time: a rejected or
  failed attempt still touched (or tried to touch) the device.
* **Write-then-verify.** After the FC16 write, the register is re-read
  after ~2 s. Transient failure (timeout/exception) gets exactly one
  retry after the cooldown; a verify mismatch (value did not stick —
  the suspected SEMS/cloud-revert signature) is NEVER blind-retried: it
  raises ``WriteVerifyMismatch`` and notifies, and the consuming entity
  (#17) marks itself unavailable on it.
* **Slot-table polling hook.** ``SlotTablePoller`` periodically reads the
  TOU slot table back (only while control is enabled) and hands snapshots
  to listeners. The watchdog that reacts to snapshots is ticket #16 —
  this module deliberately provides only the hook.

This module is library-level: it imports no Home Assistant runtime pieces
(so it stays unit-testable) and takes injectable clock/sleep/notify
functions for tests.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from .const import (
    SLOT_TABLE_POLL_INTERVAL_SECONDS,
    SLOT_TABLE_READ_COUNT,
    TOU_SLOT_TABLE_ADDRESS,
    TOU_TYPE_BYTE_ADDRESSES,
    WRITE_COOLDOWN_SECONDS,
    WRITE_DAILY_BUDGET,
    WRITE_VERIFY_DELAY_SECONDS,
)
from .modbus import GoodWeModbusClient, GoodWeModbusError

_LOGGER = logging.getLogger(__name__)

#: Async notification callback (message -> None). #17 wires this to
#: HA persistent notifications; tests collect into a list; ``None``
#: (the default) means log-only.
NotifyCallback = Callable[[str], Awaitable[None]]


class ControlWriteError(Exception):
    """Base class for control write-path failures (ticket #15)."""


class AddressNotAllowed(ControlWriteError):
    """Write target is outside the validated whitelist — device untouched."""


class WriteCooldownActive(ControlWriteError):
    """Per-register cooldown has not elapsed since the last write attempt."""


class WriteBudgetExhausted(ControlWriteError):
    """Daily write budget is exhausted (in-memory; resets on reload)."""


class WriteVerifyMismatch(ControlWriteError):
    """Readback after the write did not match — the value did not stick.

    Never blind-retried (suspected SEMS/cloud revert). Consumers mark
    themselves unavailable on this signal (#17) after notifying.
    """


class WriteGuard:
    """Pure policy checks for the control write path — no I/O.

    ``check(address)`` raises before any device touch; ``record(address)``
    stamps the attempt (cooldown clock + budget consumption). The budget
    is in-memory and resets whenever the integration reloads (a fresh
    guard is constructed per setup).
    """

    def __init__(
        self,
        *,
        allowed_addresses: frozenset[int] = TOU_TYPE_BYTE_ADDRESSES,
        cooldown_seconds: float = WRITE_COOLDOWN_SECONDS,
        daily_budget: int = WRITE_DAILY_BUDGET,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        """Store policy parameters; ``time_fn`` is injectable for tests."""
        self._allowed = allowed_addresses
        self._cooldown = cooldown_seconds
        self._budget = daily_budget
        self._time = time_fn
        self._last_write: dict[int, float] = {}
        self._writes_used = 0

    @property
    def allowed_addresses(self) -> frozenset[int]:
        """The validated writable-address whitelist."""
        return self._allowed

    @property
    def cooldown_seconds(self) -> float:
        """The per-register cooldown window."""
        return self._cooldown

    @property
    def writes_used(self) -> int:
        """Write attempts consumed today (including failed ones)."""
        return self._writes_used

    @property
    def writes_remaining(self) -> int:
        """Writes left in today's budget (never negative)."""
        return max(0, self._budget - self._writes_used)

    def check(self, address: int) -> None:
        """Raise if ``address``/``value`` may not be written right now.

        Order: whitelist (never touches the device), then per-register
        cooldown, then the daily budget.
        """
        if address not in self._allowed:
            raise AddressNotAllowed(
                f"register @{address} is not on the validated writable whitelist"
            )
        last = self._last_write.get(address)
        if last is not None:
            elapsed = self._time() - last
            if elapsed < self._cooldown:
                raise WriteCooldownActive(
                    f"register @{address} written {elapsed:.1f}s ago; "
                    f"cooldown is {self._cooldown:.0f}s"
                )
        if self._writes_used >= self._budget:
            raise WriteBudgetExhausted(
                f"daily write budget ({self._budget}) exhausted; "
                "resets on integration reload"
            )

    def record(self, address: int) -> None:
        """Consume one budget slot and start the per-register cooldown.

        Called at attempt time — before the FC16 goes out — so failed and
        rejected-on-the-wire attempts still count against endurance.
        """
        self._last_write[address] = self._time()
        self._writes_used += 1


class ControlWritePath:
    """Single-flight guarded writes over the shared Modbus client.

    ``write(address, value)`` performs the full guarded sequence and
    returns the verified readback value:

    1. ``guard.check`` — whitelist/cooldown/budget rejections (no I/O);
    2. ``guard.record`` — the attempt consumes budget + cooldown;
    3. under the write lock: FC16 write, ~2 s pause, FC03 readback;
    4. transient failure (``GoodWeModbusError``: timeout/exception) gets
       exactly one retry after the cooldown; a readback mismatch raises
       ``WriteVerifyMismatch`` (no blind retry) after notifying.
    """

    def __init__(
        self,
        client: GoodWeModbusClient,
        guard: WriteGuard | None = None,
        *,
        verify_delay: float = WRITE_VERIFY_DELAY_SECONDS,
        retry_delay: float | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        notify: NotifyCallback | None = None,
    ) -> None:
        """Bind to the shared client; every timing hook is injectable."""
        self._client = client
        self._guard = guard if guard is not None else WriteGuard()
        self._verify_delay = verify_delay
        self._retry_delay = (
            retry_delay if retry_delay is not None else self._guard.cooldown_seconds
        )
        self._sleep = sleep
        self._notify = notify
        self._write_lock = asyncio.Lock()

    @property
    def guard(self) -> WriteGuard:
        """The policy object behind this write path."""
        return self._guard

    async def _notify_event(self, message: str) -> None:
        """Log + (optionally) hand a control event to the notify callback."""
        _LOGGER.warning("control write path: %s", message)
        if self._notify is not None:
            await self._notify(message)

    async def write(self, address: int, value: int) -> int:
        """Guarded write-then-verify; returns the verified readback value.

        Raises the typed ``ControlWriteError`` subclasses for rejections,
        ``WriteVerifyMismatch`` when the value did not stick, and
        ``GoodWeModbusError`` subclasses when both attempts failed on the
        wire (the transport errors are the caller's reconnect signal —
        the coordinators own recovery). Every rejection is notified too:
        nothing is ever silently dropped.
        """
        try:
            self._guard.check(address)
        except ControlWriteError as err:
            await self._notify_event(str(err))
            raise
        self._guard.record(address)
        async with self._write_lock:
            last_error: GoodWeModbusError | None = None
            for attempt in (1, 2):
                try:
                    await self._client.write_register(address, value)
                    await self._sleep(self._verify_delay)
                    readback = await self._client.read_holding_registers(address, 1)
                    if readback[0] == value:
                        return readback[0]
                    message = (
                        f"write @{address}={value:#06x} did not stick "
                        f"(readback {readback[0]:#06x}); not retrying blind"
                    )
                    await self._notify_event(message)
                    raise WriteVerifyMismatch(message)
                except GoodWeModbusError as err:
                    last_error = err
                    if attempt == 2:
                        break
                    _LOGGER.warning(
                        "control write @%s attempt 1 failed (%s); "
                        "retrying after cooldown",
                        hex(address),
                        err,
                    )
                    await self._sleep(self._retry_delay)
            assert last_error is not None  # loop only exits via break/return/raise
            await self._notify_event(
                f"write @{address}={value:#06x} failed twice: {last_error}"
            )
            raise last_error


class SlotTablePoller:
    """Periodic readback of the TOU slot table — the #16 watchdog's hook.

    Runs only while control is enabled (constructed by ``async_setup_entry`
    under the opt-in). Each successful poll reads the proven slot-table
    region (``TOU_SLOT_TABLE_ADDRESS`` x ``SLOT_TABLE_READ_COUNT`` — the
    field-validated groups 1-2; 47559+ is functionally dead per #18) and
    hands the snapshot tuple to every registered listener. Poll failures
    are logged and the task keeps running with the last snapshot intact —
    availability semantics belong to the watchdog (#16), not the hook.
    """

    def __init__(
        self,
        client: GoodWeModbusClient,
        *,
        interval: float = SLOT_TABLE_POLL_INTERVAL_SECONDS,
        address: int = TOU_SLOT_TABLE_ADDRESS,
        count: int = SLOT_TABLE_READ_COUNT,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Store poll parameters; ``sleep`` is injectable for tests."""
        self._client = client
        self._interval = interval
        self._address = address
        self._count = count
        self._sleep = sleep
        self._listeners: list[Callable[[tuple[int, ...]], None]] = []
        self._task: asyncio.Task[None] | None = None
        self._snapshot: tuple[int, ...] | None = None

    @property
    def snapshot(self) -> tuple[int, ...] | None:
        """Latest successfully polled slot-table snapshot (or None)."""
        return self._snapshot

    def add_listener(self, listener: Callable[[tuple[int, ...]], None]) -> None:
        """Register a sync callback invoked with each new snapshot."""
        self._listeners.append(listener)

    def async_start(self) -> None:
        """Start the polling task (idempotent)."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._poll_loop())

    async def async_stop(self) -> None:
        """Cancel the polling task and wait for it to finish."""
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _poll_loop(self) -> None:
        """Poll forever; one failed poll never kills the loop.

        Polls immediately on start (the snapshot is useful the moment
        control is enabled), then waits the interval between polls.
        """
        while True:
            try:
                registers = await self._client.read_holding_registers(
                    self._address, self._count
                )
                self._snapshot = tuple(registers)
                for listener in list(self._listeners):
                    try:
                        listener(self._snapshot)
                    except Exception:  # noqa: BLE001 — a listener must not kill polling
                        _LOGGER.warning("slot-table listener failed", exc_info=True)
                await self._sleep(self._interval)
            except asyncio.CancelledError:
                raise
            except GoodWeModbusError as err:
                _LOGGER.debug("slot-table poll failed (watchdog territory): %s", err)
                await self._sleep(self._interval)
            except Exception:  # noqa: BLE001 — polling must survive anything
                _LOGGER.warning("slot-table poll failed unexpectedly", exc_info=True)
                await self._sleep(self._interval)