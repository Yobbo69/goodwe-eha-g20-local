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
from homeassistant.exceptions import ServiceValidationError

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

SWITCH_ENTITY_ID = "switch.inverter_fast_charge_lever"
NUMBER_ENTITY_ID = "number.inverter_fast_charge_stop_soc_target"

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


# --- Slice 4: HA-level switch entity -----------------------------------------


async def _settle(hass, entry, polls: int = 1) -> None:
    """One explicit slow-tier cycle per poll + let dispatched tasks settle."""
    for _ in range(polls):
        await entry.runtime_data.slow.async_refresh()
        await hass.async_block_till_done()


def _fast_writes(entry) -> None:
    """Test-only: shrink the write path's verify/retry pauses."""
    control = entry.runtime_data.control
    control._verify_delay = 0.01
    control._retry_delay = 0.01


def _writes_to(dongle, address: int) -> list[int]:
    """The values the fake slave received for one register."""
    return [
        values[0]
        for _unit, addr, values in dongle.slave.received_writes
        if addr == address
    ]


class TestFastChargeSwitch:
    """``switch.inverter_fast_charge_lever`` — state, order, restore-to-0."""

    async def test_switch_exists_and_state_is_raw_readback(
        self, hass, dongle
    ) -> None:
        """State = the 47545 read-back (off at the seeded 0)."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        state = hass.states.get(SWITCH_ENTITY_ID)
        assert state is not None
        assert state.state == "off"
        # Field-proven: enable=1 reads back on.
        dongle.slave.registers[FAST_CHARGE_ENABLE_ADDRESS] = 1
        await _settle(hass, entry)
        assert hass.states.get(SWITCH_ENTITY_ID).state == "on"

    async def test_no_switch_platform_without_opt_in(self, hass, dongle) -> None:
        """Control off: zero fast-charge entities, zero write FCs."""
        await setup_entry(hass, dongle, enable_control=False)
        assert hass.states.get(SWITCH_ENTITY_ID) is None
        assert hass.states.get(NUMBER_ENTITY_ID) is None
        assert dongle.slave.received_writes == []

    async def test_turn_on_writes_target_before_enable(
        self, hass, dongle
    ) -> None:
        """Turn-on consumes the slider snapshot; 47546 lands BEFORE 47545."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        # Slider moved to 80 (snapshot semantics: no write yet).
        await hass.services.async_call(
            "number", "set_value",
            {"entity_id": NUMBER_ENTITY_ID, "value": 80},
            blocking=True,
        )
        assert dongle.slave.received_writes == []  # slider move = zero writes
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH_ENTITY_ID}, blocking=True
        )
        assert dongle.slave.received_writes == [
            (247, FAST_CHARGE_STOP_SOC_ADDRESS, (80,)),
            (247, FAST_CHARGE_ENABLE_ADDRESS, (1,)),
        ]

    async def test_turn_off_writes_enable_zero_only(self, hass, dongle) -> None:
        """Restore-to-0: disable touches 47545 and nothing else."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        dongle.slave.registers[FAST_CHARGE_ENABLE_ADDRESS] = 1
        await _settle(hass, entry)
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": SWITCH_ENTITY_ID}, blocking=True
        )
        assert dongle.slave.received_writes == [
            (247, FAST_CHARGE_ENABLE_ADDRESS, (0,))
        ]

    async def test_enable_with_unchanged_values_sends_zero_writes(
        self, hass, dongle
    ) -> None:
        """Device already at target+enabled: turn-on is a no-op (endurance)."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        dongle.slave.registers[FAST_CHARGE_ENABLE_ADDRESS] = 1
        dongle.slave.registers[FAST_CHARGE_STOP_SOC_ADDRESS] = 100
        await _settle(hass, entry)
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH_ENTITY_ID}, blocking=True
        )
        assert dongle.slave.received_writes == []


class TestFastChargeStopSocNumber:
    """``number.inverter_fast_charge_stop_soc_target`` — snapshot semantics."""

    async def test_slider_seeded_from_device_readback(self, hass, dongle) -> None:
        """Setup seeds the slider (and the runtime holder) from 47546."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        state = hass.states.get(NUMBER_ENTITY_ID)
        assert state is not None
        assert state.state == "100"  # fake slave seeds 47546=100
        assert entry.runtime_data.fast_charge_target == 100

    async def test_slider_follows_device_until_first_touch(
        self, hass, dongle
    ) -> None:
        """Untouched slider tracks the device target (no stale overwrite)."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        dongle.slave.registers[FAST_CHARGE_STOP_SOC_ADDRESS] = 85
        await _settle(hass, entry)
        assert hass.states.get(NUMBER_ENTITY_ID).state == "85"
        assert entry.runtime_data.fast_charge_target == 85

    async def test_slider_move_writes_nothing_and_freezes_snapshot(
        self, hass, dongle
    ) -> None:
        """Snapshot contract: set_value is local-only; device edits stop
        dragging the slider once the user expressed a target."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        await hass.services.async_call(
            "number", "set_value",
            {"entity_id": NUMBER_ENTITY_ID, "value": 80},
            blocking=True,
        )
        assert hass.states.get(NUMBER_ENTITY_ID).state == "80"
        assert entry.runtime_data.fast_charge_target == 80
        assert dongle.slave.received_writes == []  # zero FC16 from the slider
        # A device-side change (app edit) no longer drags the touched slider.
        dongle.slave.registers[FAST_CHARGE_STOP_SOC_ADDRESS] = 90
        await _settle(hass, entry)
        assert hass.states.get(NUMBER_ENTITY_ID).state == "80"

    async def test_slider_rejects_out_of_range(self, hass, dongle) -> None:
        """Below the ticket-locked floor (10): rejected, state unchanged."""
        await setup_entry(hass, dongle, enable_control=True)
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                "number", "set_value",
                {"entity_id": NUMBER_ENTITY_ID, "value": 5},
                blocking=True,
            )
        assert hass.states.get(NUMBER_ENTITY_ID).state == "100"
        assert dongle.slave.received_writes == []


class TestSetFastChargeService:
    """``goodwe_eha.set_fast_charge`` — the automation-facing lever API."""

    async def test_service_enable_writes_target_then_enable(
        self, hass, dongle
    ) -> None:
        """The service applies the same locked 47546 -> 47545 order."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        await hass.services.async_call(
            "goodwe_eha", "set_fast_charge",
            {"enabled": True, "stop_soc": 80}, blocking=True,
        )
        assert dongle.slave.received_writes == [
            (247, FAST_CHARGE_STOP_SOC_ADDRESS, (80,)),
            (247, FAST_CHARGE_ENABLE_ADDRESS, (1,)),
        ]

    async def test_service_disable_writes_enable_zero_only(
        self, hass, dongle
    ) -> None:
        """Restore-to-0 after an enable: the disable writes 47545=0."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        # Seed the enabled state (the honest scenario: disable AFTER an
        # enable). A disable on an already-0 device skips (zero writes).
        dongle.slave.registers[FAST_CHARGE_ENABLE_ADDRESS] = 1
        await _settle(hass, entry)
        await hass.services.async_call(
            "goodwe_eha", "set_fast_charge",
            {"enabled": False}, blocking=True,
        )
        assert dongle.slave.received_writes == [
            (247, FAST_CHARGE_ENABLE_ADDRESS, (0,))
        ]

    async def test_service_enable_without_target_keeps_device_target(
        self, hass, dongle
    ) -> None:
        """stop_soc omitted: the device's current 47546 stays untouched."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        await hass.services.async_call(
            "goodwe_eha", "set_fast_charge",
            {"enabled": True}, blocking=True,
        )
        assert dongle.slave.received_writes == [
            (247, FAST_CHARGE_ENABLE_ADDRESS, (1,))
        ]

    async def test_service_rejects_stop_soc_with_disable(
        self, hass, dongle
    ) -> None:
        """stop_soc is meaningless when disabling: honest rejection."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        with pytest.raises(ServiceValidationError, match="stop_soc"):
            await hass.services.async_call(
                "goodwe_eha", "set_fast_charge",
                {"enabled": False, "stop_soc": 80}, blocking=True,
            )
        assert dongle.slave.received_writes == []

    async def test_service_rejects_out_of_range_stop_soc(
        self, hass, dongle
    ) -> None:
        """Schema-level range reject (probatio raises its own error types —
        same convention as the set_tou_group schema tests)."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        with pytest.raises(Exception):
            await hass.services.async_call(
                "goodwe_eha", "set_fast_charge",
                {"enabled": True, "stop_soc": 5}, blocking=True,
            )
        assert dongle.slave.received_writes == []

    async def test_service_control_off_rejected(self, hass, dongle) -> None:
        """No opt-in: notification + error, zero writes (v0.1.0 promise)."""
        await setup_entry(hass, dongle, enable_control=False)
        with pytest.raises(ServiceValidationError, match="control is not enabled"):
            await hass.services.async_call(
                "goodwe_eha", "set_fast_charge",
                {"enabled": True}, blocking=True,
            )
        assert dongle.slave.received_writes == []

    async def test_service_enable_skips_unchanged(self, hass, dongle) -> None:
        """Device already enabled with the kept target: zero FC16."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        dongle.slave.registers[FAST_CHARGE_ENABLE_ADDRESS] = 1
        await _settle(hass, entry)
        await hass.services.async_call(
            "goodwe_eha", "set_fast_charge",
            {"enabled": True}, blocking=True,
        )
        assert dongle.slave.received_writes == []

    async def test_service_multi_entry_targeting_and_ambiguity(
        self, hass, dongle
    ) -> None:
        """Same resolution semantics as set_tou_group (shared resolver)."""
        dongle2 = Dongle()
        await dongle2.start()
        try:
            entry2 = await setup_entry(hass, dongle2, enable_control=True)
            await setup_entry(hass, dongle, enable_control=True)
            _fast_writes(entry2)
            # Ambiguous without entry_id when two control entries are loaded.
            with pytest.raises(ServiceValidationError, match="multiple"):
                await hass.services.async_call(
                    "goodwe_eha", "set_fast_charge",
                    {"enabled": True}, blocking=True,
                )
            assert dongle.slave.received_writes == []
            assert dongle2.slave.received_writes == []
            # Targeting entry2 writes only to dongle2.
            await hass.services.async_call(
                "goodwe_eha", "set_fast_charge",
                {"enabled": True, "stop_soc": 80, "entry_id": entry2.entry_id},
                blocking=True,
            )
            assert dongle.slave.received_writes == []
            assert dongle2.slave.received_writes == [
                (247, FAST_CHARGE_STOP_SOC_ADDRESS, (80,)),
                (247, FAST_CHARGE_ENABLE_ADDRESS, (1,)),
            ]
        finally:
            await dongle2.close()
