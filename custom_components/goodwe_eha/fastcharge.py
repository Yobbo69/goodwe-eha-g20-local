"""Fast-charge lever orchestration (ticket #30 / T12).

Sits on top of #15's guarded ``ControlWritePath`` — same library-level
discipline (no Home Assistant imports; callers map exceptions to HA
errors). Field-evidence base: issue #18 / vault A.6 (2026-12-23
supervised session): 47545=1 engages ~-10 kW grid charge; 47546 gates
the firmware auto-stop exactly at the configured target; 47545 does NOT
self-reset after auto-stop (disable must always write 0 explicitly).

Locked semantics (ticket #30):

* Enable order: stop-SOC target (47546) FIRST, then enable (47545=1).
  A failed target write aborts before the enable write — fast charge
  never engages on a stale target.
* Skip-if-unchanged: when the caller knows the device already holds the
  requested values, zero FC16 writes go out and zero budget is consumed
  (SEMS write endurance). ``current_*`` unknown (None) -> write anyway.
* Validation before any write: stop SOC is an int in
  ``[FAST_CHARGE_STOP_SOC_MIN, FAST_CHARGE_STOP_SOC_MAX]``; bools,
  floats and strings are rejected.
"""

from __future__ import annotations

from .const import FAST_CHARGE_ENABLE_ADDRESS, FAST_CHARGE_STOP_SOC_ADDRESS
from .control import ControlWritePath

#: Ticket-locked slider range for the stop-SOC target (47546).
FAST_CHARGE_STOP_SOC_MIN = 10
FAST_CHARGE_STOP_SOC_MAX = 100


def _validate_stop_soc(stop_soc: object) -> None:
    """Reject bool/non-int/out-of-range targets before any write."""
    if (
        isinstance(stop_soc, bool)
        or not isinstance(stop_soc, int)
        or not FAST_CHARGE_STOP_SOC_MIN <= stop_soc <= FAST_CHARGE_STOP_SOC_MAX
    ):
        raise ValueError(
            f"fast-charge stop SOC must be an integer in "
            f"[{FAST_CHARGE_STOP_SOC_MIN}, {FAST_CHARGE_STOP_SOC_MAX}], "
            f"got {stop_soc!r}"
        )


async def enable_fast_charge(
    control: ControlWritePath,
    *,
    stop_soc: int | None = None,
    current_stop_soc: int | None = None,
    current_enable: int | None = None,
) -> None:
    """Engage fast charge: target (47546) first, then enable (47545=1).

    ``stop_soc=None`` leaves the device target untouched (the slider-
    unavailable fallback). ``current_stop_soc`` / ``current_enable`` are
    the caller's known device values used for skip-if-unchanged; None
    means unknown, so the write goes out.
    """
    if stop_soc is not None:
        _validate_stop_soc(stop_soc)
        if current_stop_soc is None or stop_soc != current_stop_soc:
            await control.write(FAST_CHARGE_STOP_SOC_ADDRESS, stop_soc)
    if current_enable is None or current_enable != 1:
        await control.write(FAST_CHARGE_ENABLE_ADDRESS, 1)


async def disable_fast_charge(
    control: ControlWritePath,
    *,
    current_enable: int | None = None,
) -> None:
    """Disengage fast charge: 47545=0 only (restore-to-0 semantics)."""
    if current_enable is None or current_enable != 0:
        await control.write(FAST_CHARGE_ENABLE_ADDRESS, 0)
