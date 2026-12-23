"""Ticket #30 (T12) — fast-charge lever: guarded writes to 47545/47546.

Seams under test (ticket scope item 6):

* Guard/whitelist: 47545/47546 join the validated writable whitelist;
  TOU type bytes stay allowed; everything else (incl. 47547 slot-table
  addresses) is still rejected before any device touch.
* Write orchestration (fastcharge.py): enable writes the stop-SOC target
  FIRST then the enable register (47546 -> 47545); disable writes
  47545=0; validation (enable in {0,1}, stop SOC in [10,100]);
  skip-if-unchanged sends zero FC16 and consumes zero budget; guard
  rejections and verify mismatches propagate.
* Switch entity ``switch.inverter_fast_charge_lever``: state = the 47545
  read-back at slow-tier cadence ("enabled" is NOT "charging" — the
  register stays 1 after the firmware auto-stop, vault A.6); turn-on
  consumes the slider snapshot; turn-off restores 47545=0; verify
  mismatch blips unavailable until the next slow-tier read-back.
* Number entity ``number.inverter_fast_charge_stop_soc_target``: seeded
  from the 47546 read-back at setup; moving the slider writes NOTHING
  (snapshot semantics — the target reaches the device only on enable).
* Service ``goodwe_eha.set_fast_charge``: strict schema, multi-entry
  targeting, control-off rejection, orchestration + notification.
* Platform gating: switch + number platforms load only under the
  ``enable_control`` opt-in; with control off there are zero fast-charge
  entities and zero write function codes (v0.1.0 promise).
* Unload: platforms tear down cleanly.

Field evidence base (vault A.6 / issue #18, 2026-12-23 supervised session):
47545=1 engages ~-10 kW grid charge; 47546 gates the auto-stop exactly
at the configured target; 47545 does NOT self-reset after auto-stop.
"""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.goodwe_eha.const import (
    FAST_CHARGE_ENABLE_ADDRESS,
    FAST_CHARGE_STOP_SOC_ADDRESS,
    TOU_SLOT_TABLE_ADDRESS,
    WRITE_BUDGET_WINDOW_SECONDS,
    WRITE_DAILY_BUDGET,
)
from custom_components.goodwe_eha.control import (
    AddressNotAllowed,
    ControlWritePath,
    WriteGuard,
)

from .helpers import Dongle, setup_entry

G1_TYPE = 47549  # group 1 type byte (field-proven lever register)
G2_TYPE = 47555  # group 2 type byte


class FakeClock:
    """Injectable monotonic clock (pattern shared with test_control.py)."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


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


# --- Slice 1: guard/whitelist ------------------------------------------------


def test_guard_default_whitelist_includes_fast_charge_pair() -> None:
    """The fast-charge pair joins the TOU levers on the default whitelist."""
    guard = WriteGuard()
    assert FAST_CHARGE_ENABLE_ADDRESS in guard.allowed_addresses
    assert FAST_CHARGE_STOP_SOC_ADDRESS in guard.allowed_addresses
    # TOU levers stay allowed (union, not replacement).
    assert G1_TYPE in guard.allowed_addresses
    assert G2_TYPE in guard.allowed_addresses


def test_guard_still_rejects_slot_table_and_telemetry_addresses() -> None:
    """Whitelist extension is pair-only: everything else stays rejected."""
    guard = WriteGuard()
    with pytest.raises(AddressNotAllowed):
        guard.check(TOU_SLOT_TABLE_ADDRESS)  # 47547 slot table
    with pytest.raises(AddressNotAllowed):
        guard.check(35182)  # telemetry region


async def test_control_path_writes_fast_charge_end_to_end(dongle: Any) -> None:
    """A guarded write to 47545 reaches the fake slave and verifies."""
    path, guard, _clock, notify = make_path(dongle)
    verified = await path.write(FAST_CHARGE_ENABLE_ADDRESS, 1)
    assert verified == 1
    assert dongle.slave.registers[FAST_CHARGE_ENABLE_ADDRESS] == 1
    assert dongle.slave.received_writes == [
        (247, FAST_CHARGE_ENABLE_ADDRESS, (1,))
    ]
    assert guard.writes_used == 1
    assert notify.messages == []
