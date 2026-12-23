"""Opt-in control write path (ticket #15).

The guarded write machinery every control consumer (#16 readback/watchdog,
#17 levers and ``set_tou_group``) sits on top of. Design settled in the
2026-12-22 grilling — do not relitigate here:

* **Opt-in.** Nothing in this module is instantiated unless the config
  entry's ``enable_control`` is true (default false). With control off the
  integration issues zero write function codes — the fake-slave tests
  assert exactly that.
* **Single-flight, dedicated.** Writes serialize on their own lock (with
  policy check + record performed inside the lock) and are never batched
  with or joined to a polling tier. A stuck write costs at most one client
  timeout and cannot corrupt a read session: pymodbus transaction matching
  keeps the shared TCP stream sane, and the client's own lock serializes
  at the transport level.
* **Whitelist first.** Only field-proven writable addresses
  (``CONTROL_WRITABLE_ADDRESSES``: the TOU type bytes plus the
  fast-charge pair, ticket #30) ever reach the device. Ticket #18 proved
  the firmware silently accepts writes to arbitrary addresses (group-3
  region: writable, retained on readback, functionally dead), so device
  feedback alone cannot catch a buggy automation's wrong-address write —
  the guard rejects it before any I/O.
* **Cooldown + rolling 24h budget.** Per-register 60 s cooldown and a
  20-write rolling 24-hour budget (in-memory; resets on integration
  reload) bound SEMS write endurance. Every wire attempt (including a
  transport retry) consumes a budget slot and refreshes the cooldown.
* **Fresh read-modify-write for levers.** ``write_lever`` reads the live
  mode register inside the write lock immediately before deriving the
  ON/OFF word, skips no-op writes, and refuses unconfigured/type-0 words
  so stale slow-tier snapshots never clobber app-updated ``week_bits``.
* **Write-then-verify.** After the FC16 write succeeds, the register is
  re-read after ~2 s. A transport failure on the write closes the socket
  and gets at most one retry after the cooldown (never for deterministic
  protocol rejections); a transport failure on the verify readback retries
  only the readback (never re-issues FC16). A verify mismatch (value did
  not stick — the suspected SEMS/cloud-revert signature) is NEVER
  blind-retried: it raises ``WriteVerifyMismatch`` and notifies via its
  dedicated mismatch callback, and the consuming switch (#17) marks itself
  unavailable until the next slow-tier read-back.

This module is library-level: it imports no Home Assistant runtime pieces
(so it stays unit-testable) and takes injectable clock/sleep/notify
functions for tests.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable

from .const import (
    CONTROL_WRITABLE_ADDRESSES,
    WRITE_BUDGET_WINDOW_SECONDS,
    WRITE_COOLDOWN_SECONDS,
    WRITE_DAILY_BUDGET,
    WRITE_VERIFY_DELAY_SECONDS,
)
from .modbus import (
    GoodWeModbusClient,
    GoodWeModbusError,
    GoodWeProtocolError,
    GoodWeTransportError,
)

_LOGGER = logging.getLogger(__name__)

#: Async notification callback (message -> None). #17 wires this to
#: HA persistent notifications; tests collect into a list; ``None``
#: (the default) means log-only.
NotifyCallback = Callable[[str], Awaitable[None]]


class ControlWriteError(Exception):
    """Base class for control write-path failures (ticket #15)."""


class AddressNotAllowed(ControlWriteError):
    """Write target is outside the validated whitelist — device untouched."""


class InvalidLeverState(ControlWriteError):
    """Live mode register is unconfigured/type-0 — refusing untested 0xFF write."""


class WriteCooldownActive(ControlWriteError):
    """Per-register cooldown has not elapsed since the last write attempt."""


class WriteBudgetExhausted(ControlWriteError):
    """Rolling 24-hour write budget is exhausted (in-memory; resets on reload)."""


class WriteVerifyMismatch(ControlWriteError):
    """Readback after the write did not match — the value did not stick.

    Never blind-retried (suspected SEMS/cloud revert). Consumers mark
    themselves unavailable on this signal (#17) after notifying.
    """


class WriteGuard:
    """Pure policy checks for the control write path — no I/O.

    ``check(address)`` raises before any device touch; ``record(address)``
    stamps the attempt (cooldown clock + rolling 24h budget consumption).
    The budget is in-memory and resets whenever the integration reloads
    (a fresh guard is constructed per setup) or as timestamps age past
    ``budget_window_seconds``.
    """

    def __init__(
        self,
        *,
        allowed_addresses: frozenset[int] = CONTROL_WRITABLE_ADDRESSES,
        cooldown_seconds: float = WRITE_COOLDOWN_SECONDS,
        daily_budget: int = WRITE_DAILY_BUDGET,
        budget_window_seconds: float = WRITE_BUDGET_WINDOW_SECONDS,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        """Store policy parameters; ``time_fn`` is injectable for tests."""
        self._allowed = allowed_addresses
        self._cooldown = cooldown_seconds
        self._budget = daily_budget
        self._budget_window = budget_window_seconds
        self._time = time_fn
        self._last_write: dict[int, float] = {}
        self._write_timestamps: deque[float] = deque()

    def _prune_budget(self, now: float) -> None:
        """Drop write timestamps that have aged out of the rolling window."""
        while (
            self._write_timestamps
            and now - self._write_timestamps[0] >= self._budget_window
        ):
            self._write_timestamps.popleft()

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
        """Write attempts consumed in the rolling 24h window (including retries)."""
        self._prune_budget(self._time())
        return len(self._write_timestamps)

    @property
    def writes_remaining(self) -> int:
        """Writes left in the rolling 24h budget (never negative)."""
        return max(0, self._budget - self.writes_used)

    def check(self, address: int) -> None:
        """Raise if ``address`` may not be written right now.

        Order: whitelist (never touches the device), then per-register
        cooldown, then the rolling 24h daily budget.
        """
        if address not in self._allowed:
            raise AddressNotAllowed(
                f"register @{address} is not on the validated writable whitelist"
            )
        now = self._time()
        last = self._last_write.get(address)
        if last is not None:
            elapsed = now - last
            if elapsed < self._cooldown:
                raise WriteCooldownActive(
                    f"register @{address} written {elapsed:.1f}s ago; "
                    f"cooldown is {self._cooldown:.0f}s"
                )
        self._prune_budget(now)
        if len(self._write_timestamps) >= self._budget:
            raise WriteBudgetExhausted(
                f"daily write budget ({self._budget} per 24h) exhausted"
            )

    def record(self, address: int) -> None:
        """Consume one budget slot and start/refresh the per-register cooldown.

        Called at attempt time — before each FC16 goes out — so failed and
        retried attempts still count against endurance.
        """
        now = self._time()
        self._prune_budget(now)
        self._last_write[address] = now
        self._write_timestamps.append(now)


def _validate_u16(value: int) -> None:
    """Reject booleans, non-integers, and values outside 0..0xFFFF."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFFFF:
        raise GoodWeModbusError(f"register value out of U16 range: {value!r}")


class ControlWritePath:
    """Single-flight guarded writes over the shared Modbus client.

    ``write(address, value)`` performs the full guarded sequence under
    ``self._write_lock`` and returns the verified readback value:

    1. validate U16 value before touching the lock or guard;
    2. under the write lock: ``guard.check`` (whitelist/cooldown/budget);
    3. ``guard.record`` -> FC16 write (protocol rejections fail fast;
       transport errors close the stale socket and retry at most once
       after the cooldown if budget remains, recording attempt 2);
    4. verify phase: ~2 s pause, FC03 readback (a transport failure on
       readback retries only the readback, never FC16); a readback
       mismatch raises ``WriteVerifyMismatch`` (no blind retry) after
       notifying via ``notify_mismatch``.

    ``write_lever(address, enabled)`` performs the whitelist check and a
    fresh FC03 read under the lock, guards against mode_word/type 0,
    skips idempotent no-ops, and delegates to ``_write_locked``.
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
        notify_mismatch: NotifyCallback | None = None,
    ) -> None:
        """Bind to the shared client; every timing/notify hook is injectable."""
        self._client = client
        self._guard = guard if guard is not None else WriteGuard()
        self._verify_delay = verify_delay
        self._retry_delay = (
            retry_delay if retry_delay is not None else self._guard.cooldown_seconds
        )
        self._sleep = sleep
        self._notify = notify
        self._notify_mismatch = notify_mismatch if notify_mismatch is not None else notify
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

    async def _notify_mismatch_event(self, message: str) -> None:
        """Log + (optionally) hand a verify mismatch to its dedicated callback."""
        _LOGGER.warning("control write path: %s", message)
        if self._notify_mismatch is not None:
            await self._notify_mismatch(message)

    async def write(self, address: int, value: int) -> int:
        """Guarded write-then-verify; returns the verified readback value.

        Raises ``GoodWeModbusError`` for invalid U16 payloads or wire
        failures, typed ``ControlWriteError`` subclasses for rejections,
        and ``WriteVerifyMismatch`` when the value did not stick. Every
        rejection/failure is notified too: nothing is ever silently dropped.
        """
        _validate_u16(value)
        async with self._write_lock:
            return await self._write_locked(address, value)

    async def write_lever(self, address: int, enabled: bool) -> int:
        """Fresh read-modify-write for a TOU group lever (+2 mode register).

        Reads the live mode register inside the write lock so app-updated
        ``week_bits`` are never clobbered by a stale slow-tier snapshot,
        refuses unconfigured/type-0 words, and treats an already-matching
        register as an idempotent no-op (zero FC16 writes, zero budget).
        """
        async with self._write_lock:
            if address not in self._guard.allowed_addresses:
                err = AddressNotAllowed(
                    f"register @{address} is not on the validated writable whitelist"
                )
                await self._notify_event(str(err))
                raise err
            try:
                current_word = (
                    await self._client.read_holding_registers(address, 1)
                )[0]
            except GoodWeModbusError as err:
                await self._notify_event(f"pre-write read @{address} failed: {err}")
                raise
            type_byte = (current_word >> 8) & 0xFF
            week_bits = current_word & 0xFF
            schedule_type = type_byte if type_byte <= 0x7F else 255 - type_byte
            if current_word == 0 or schedule_type == 0:
                message = (
                    f"register @{address} has unconfigured/type-0 mode word "
                    f"({current_word:#06x}); refusing write"
                )
                await self._notify_event(message)
                raise InvalidLeverState(message)
            target_word = (
                (((255 - schedule_type) << 8) | week_bits)
                if enabled
                else ((schedule_type << 8) | week_bits)
            )
            if current_word == target_word:
                _LOGGER.debug(
                    "control write path: @%d already %s (%#06x); skipping no-op write",
                    address,
                    "armed" if enabled else "disarmed",
                    current_word,
                )
                return current_word
            return await self._write_locked(address, target_word)

    async def _write_locked(self, address: int, value: int) -> int:
        """Execute check, record, FC16 write (+1 transport retry), and FC03 verify."""
        try:
            self._guard.check(address)
        except ControlWriteError as err:
            await self._notify_event(str(err))
            raise

        # --- Write phase (FC16) -------------------------------------------
        self._guard.record(address)
        try:
            await self._client.write_register(address, value)
        except GoodWeProtocolError as err:
            await self._notify_event(
                f"write @{address}={value:#06x} rejected by device: {err}"
            )
            raise
        except GoodWeTransportError as err:
            await self._client.close()
            if self._guard.writes_remaining == 0:
                await self._notify_event(
                    f"write @{address}={value:#06x} failed and daily budget is "
                    f"exhausted; not retrying: {err}"
                )
                raise
            _LOGGER.warning(
                "control write @%s attempt 1 failed (%s); retrying after cooldown",
                hex(address),
                err,
            )
            await self._sleep(self._retry_delay)
            self._guard.record(address)
            try:
                await self._client.write_register(address, value)
            except GoodWeModbusError as err2:
                if isinstance(err2, GoodWeTransportError):
                    await self._client.close()
                await self._notify_event(
                    f"write @{address}={value:#06x} failed twice: {err2}"
                )
                raise

        # --- Verify phase (FC03 readback only — never re-issues FC16) -----
        await self._sleep(self._verify_delay)
        try:
            readback = await self._client.read_holding_registers(address, 1)
        except GoodWeTransportError:
            await self._client.close()
            await self._sleep(self._verify_delay)
            try:
                readback = await self._client.read_holding_registers(address, 1)
            except GoodWeModbusError as err:
                await self._notify_event(
                    f"verify readback @{address} failed after write: {err}"
                )
                raise
        except GoodWeProtocolError as err:
            await self._notify_event(
                f"verify readback @{address} failed after write: {err}"
            )
            raise

        if readback[0] == value:
            return readback[0]
        message = (
            f"write @{address}={value:#06x} did not stick "
            f"(readback {readback[0]:#06x}); not retrying blind"
        )
        await self._notify_mismatch_event(message)
        raise WriteVerifyMismatch(message)