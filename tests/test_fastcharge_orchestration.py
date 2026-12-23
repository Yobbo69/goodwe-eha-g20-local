"""Ticket #30 (T12) slice 3 — fast-charge write orchestration (library seam).

``fastcharge.enable_fast_charge`` / ``disable_fast_charge`` sit on top of
#15's guarded ``ControlWritePath`` (no HA imports — same library-level
discipline as control.py). The ticket's locked semantics:

* Enable order: the stop-SOC target (47546) is written FIRST, then the
  enable register (47545=1) — enabling first could run to the stale
  previous target for a tick.
* A failed/unsupported target write ABORTS before the enable write
  (verify mismatch, cooldown, budget): fast charge never engages on a
  stale target.
* Disable writes 47545=0 only (restore-to-0 is mandatory semantics).
* Skip-if-unchanged: when the caller knows the device already holds the
  requested values, zero FC16 goes out and zero budget is consumed
  (SEMS write endurance).
* Validation: stop SOC is an int in [10, 100] (ticket-locked range);
  bools and out-of-range values raise before ANY write.
"""

from __future__ import annotations

import pytest

from custom_components.goodwe_eha.const import (
    FAST_CHARGE_ENABLE_ADDRESS,
    FAST_CHARGE_STOP_SOC_ADDRESS,
)
from custom_components.goodwe_eha.control import WriteVerifyMismatch

from .test_control import FakeClock, NotifyCollector, instant_sleep, make_path  # type: ignore[attr-defined]


async def test_enable_writes_target_before_enable(dongle) -> None:
    """47546 target first, 47545=1 second — the ticket's locked order."""
    from custom_components.goodwe_eha.fastcharge import enable_fast_charge

    path, _guard, _clock, notify = make_path(dongle)
    await enable_fast_charge(
        path, stop_soc=80, current_stop_soc=100, current_enable=0
    )
    assert dongle.slave.received_writes == [
        (247, FAST_CHARGE_STOP_SOC_ADDRESS, (80,)),
        (247, FAST_CHARGE_ENABLE_ADDRESS, (1,)),
    ]
    assert notify.messages == []


async def test_disable_writes_enable_zero_only(dongle) -> None:
    """Restore-to-0: disable touches 47545 and nothing else."""
    from custom_components.goodwe_eha.fastcharge import disable_fast_charge

    path, _guard, _clock, _notify = make_path(dongle)
    await disable_fast_charge(path, current_enable=1)
    assert dongle.slave.received_writes == [
        (247, FAST_CHARGE_ENABLE_ADDRESS, (0,))
    ]


async def test_enable_skips_unchanged_values_zero_writes(dongle) -> None:
    """Device already at target+enabled: no FC16, no budget consumed."""
    from custom_components.goodwe_eha.fastcharge import enable_fast_charge

    path, guard, _clock, _notify = make_path(dongle)
    await enable_fast_charge(
        path, stop_soc=100, current_stop_soc=100, current_enable=1
    )
    assert dongle.slave.received_writes == []
    assert guard.writes_used == 0


async def test_enable_without_target_leaves_device_target_untouched(dongle) -> None:
    """stop_soc=None (slider unavailable): enable only, no 47546 write."""
    from custom_components.goodwe_eha.fastcharge import enable_fast_charge

    path, _guard, _clock, _notify = make_path(dongle)
    await enable_fast_charge(path, current_stop_soc=100, current_enable=0)
    assert dongle.slave.received_writes == [
        (247, FAST_CHARGE_ENABLE_ADDRESS, (1,))
    ]


@pytest.mark.parametrize("bad", [5, 101, True, 80.5, "80"])
async def test_validation_rejects_bad_target_before_any_write(dongle, bad) -> None:
    """Out-of-range/ wrong-type targets raise BEFORE the device is touched."""
    from custom_components.goodwe_eha.fastcharge import enable_fast_charge

    path, guard, _clock, _notify = make_path(dongle)
    with pytest.raises(ValueError):
        await enable_fast_charge(
            path, stop_soc=bad, current_stop_soc=100, current_enable=0
        )
    assert dongle.slave.received_writes == []
    assert guard.writes_used == 0


async def test_mismatched_target_write_aborts_before_enable(dongle) -> None:
    """A target that does not stick (SEMS-revert signature) must NOT be
    followed by the enable write — fast charge never engages on a stale
    target."""
    from custom_components.goodwe_eha.fastcharge import enable_fast_charge

    dongle.slave.write_mode = "ignore"  # accepts the frame, never stores
    mismatch = NotifyCollector()
    path, _guard, _clock, notify = make_path(dongle, notify_mismatch=mismatch)
    with pytest.raises(WriteVerifyMismatch):
        await enable_fast_charge(
            path, stop_soc=80, current_stop_soc=100, current_enable=0
        )
    assert dongle.slave.received_writes == [
        (247, FAST_CHARGE_STOP_SOC_ADDRESS, (80,))
    ]  # 47545 never written
    assert mismatch.messages
