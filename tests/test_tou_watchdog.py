"""Ticket #16 — discovery watchdog core (library seam, deterministic).

Seam: ``custom_components.goodwe_eha.watchdog.SlotTableWatchdog`` — the
pure debounce/diff engine, driven by direct ``evaluate()`` calls (no
timers, no HA): the acceptance criteria are behavioural — debounce over
3 consecutive confirming polls, flapping suppressed, cleared groups and
newly configured groups distinguished, type-byte (arm) changes NOT
keyed (their reflection is lagged; ticket #16 design rule).

The HA bridge (event bus, persistent notifications, sensor exposure) is
a separate seam tested at HA level in test_tou_sensors.py.
"""

from __future__ import annotations

from custom_components.goodwe_eha.const import WATCHDOG_CONFIRM_POLLS
from custom_components.goodwe_eha.tou import SlotGroup, decode_slot_table
from custom_components.goodwe_eha.watchdog import SlotTableWatchdog

G1_REGS = [0x121F, 0x1500, 0xF97F, 0x0352, 0x0028, 0x1FFF]
G2_REGS = [0x0B01, 0x0F3B, 0xF97F, 0xFC18, 0x0064, 0x0FFF]
EMPTY_REGS = [0x0000] * 6


def table(overrides: dict[int, list[int]] | None = None) -> list[int]:
    """Build a 48-word table; overrides map group number -> 6 regs."""
    overrides = overrides or {}
    defaults = {1: G1_REGS, 2: G2_REGS}
    regs: list[int] = []
    for n in range(1, 9):
        regs.extend(overrides.get(n, defaults.get(n, EMPTY_REGS)))
    return regs


def groups_of(regs: list[int]) -> list[SlotGroup]:
    return decode_slot_table(regs)


def test_confirmations_constant_is_three():
    """The ticket's debounce: 3 consecutive confirming polls."""
    assert WATCHDOG_CONFIRM_POLLS == 3


def test_first_evaluate_seeds_baseline_without_actions():
    wd = SlotTableWatchdog()
    actions = wd.evaluate(groups_of(table()))
    assert actions == []


def test_new_group_fires_configured_only_after_three_confirmations():
    wd = SlotTableWatchdog()
    wd.evaluate(groups_of(table()))  # baseline

    configured = table({3: [0x0800, 0x0900, 0xF97F, 0x0320, 0x0028, 0x0FFF]})
    a1 = wd.evaluate(groups_of(configured))
    a2 = wd.evaluate(groups_of(configured))
    assert a1 == [] and a2 == []  # debounce: < 3 confirming polls
    a3 = wd.evaluate(groups_of(configured))
    assert len(a3) == 1
    action = a3[0]
    assert action.kind == "configured"
    assert action.group == 3
    assert action.old is None
    assert action.new["start"] == "08:00"
    assert action.new["end"] == "09:00"
    # Confirmed: further identical polls are silent.
    assert wd.evaluate(groups_of(configured)) == []


def test_window_change_fires_changed_with_old_and_new():
    wd = SlotTableWatchdog()
    wd.evaluate(groups_of(table()))

    moved = table({1: [0x1230, 0x1500, 0xF97F, 0x0352, 0x0028, 0x1FFF]})
    assert wd.evaluate(groups_of(moved)) == []
    assert wd.evaluate(groups_of(moved)) == []
    actions = wd.evaluate(groups_of(moved))
    assert len(actions) == 1
    action = actions[0]
    assert action.kind == "changed"
    assert action.group == 1
    assert action.old["start"] == "18:31"
    assert action.new["start"] == "18:48"


def test_flapping_below_three_confirmations_never_fires():
    """Acceptance criterion: flapping window changes < 3 polls -> no event."""
    wd = SlotTableWatchdog()
    wd.evaluate(groups_of(table()))

    moved = table({1: [0x1230, 0x1500, 0xF97F, 0x0352, 0x0028, 0x1FFF]})
    assert wd.evaluate(groups_of(moved)) == []  # pending 1
    assert wd.evaluate(groups_of(moved)) == []  # pending 2
    assert wd.evaluate(groups_of(table())) == []  # reverted: counter resets
    # A second streak must still fire once confirmed.
    assert wd.evaluate(groups_of(moved)) == []
    assert wd.evaluate(groups_of(moved)) == []
    actions = wd.evaluate(groups_of(moved))
    assert len(actions) == 1 and actions[0].kind == "changed"


def test_cleared_group_fires_cleared_after_three_confirmations():
    wd = SlotTableWatchdog()
    wd.evaluate(groups_of(table()))

    cleared = table({2: EMPTY_REGS})
    assert wd.evaluate(groups_of(cleared)) == []
    assert wd.evaluate(groups_of(cleared)) == []
    actions = wd.evaluate(groups_of(cleared))
    assert len(actions) == 1
    action = actions[0]
    assert action.kind == "cleared"
    assert action.group == 2
    assert action.old["start"] == "11:01"
    assert action.new is None
    assert wd.evaluate(groups_of(cleared)) == []


def test_type_byte_changes_are_invisible_to_discovery():
    """Arm-state reflection is lagged — discovery must NOT key on it."""
    wd = SlotTableWatchdog()
    wd.evaluate(groups_of(table()))

    disarmed = table({1: [0x121F, 0x1500, 0x067F, 0x0352, 0x0028, 0x1FFF]})
    for _ in range(6):
        assert wd.evaluate(groups_of(disarmed)) == []
    # And back on — still nothing.
    for _ in range(6):
        assert wd.evaluate(groups_of(table())) == []


def test_multiple_groups_tracked_independently():
    wd = SlotTableWatchdog()
    wd.evaluate(groups_of(table()))

    both = table(
        {
            1: [0x1230, 0x1500, 0xF97F, 0x0352, 0x0028, 0x1FFF],
            4: [0x0A00, 0x0B00, 0xF906, 0x0190, 0x0032, 0x0FFF],
        }
    )
    wd.evaluate(groups_of(both))
    wd.evaluate(groups_of(both))
    actions = wd.evaluate(groups_of(both))
    assert sorted(a.group for a in actions) == [1, 4]
    assert {a.kind for a in actions} == {"changed", "configured"}


def test_reconfigure_after_clear_is_a_new_configuration():
    wd = SlotTableWatchdog()
    wd.evaluate(groups_of(table()))

    cleared = table({1: EMPTY_REGS})
    for _ in range(3):
        wd.evaluate(groups_of(cleared))
    # Re-configured: counts as "configured" again (old state was None).
    for _ in range(2):
        assert wd.evaluate(groups_of(table())) == []
    actions = wd.evaluate(groups_of(table()))
    assert len(actions) == 1
    assert actions[0].kind == "configured"
    assert actions[0].group == 1
    assert actions[0].old is None


def test_shifting_pending_states_reset_debounce_counter():
    """Shifting candidates (B -> C -> D or B -> C -> cleared) must not confirm on poll 3."""
    wd = SlotTableWatchdog()
    wd.evaluate(groups_of(table()))

    state_b = table({1: [0x1230, 0x1500, 0xF97F, 0x0352, 0x0028, 0x1FFF]})
    state_c = table({1: [0x1235, 0x1500, 0xF97F, 0x0352, 0x0028, 0x1FFF]})
    state_d = table({1: [0x1240, 0x1500, 0xF97F, 0x0352, 0x0028, 0x1FFF]})
    cleared = table({1: EMPTY_REGS})

    assert wd.evaluate(groups_of(state_b)) == []  # B: 1/3
    assert wd.evaluate(groups_of(state_c)) == []  # C: 1/3 (reset)
    assert wd.evaluate(groups_of(state_d)) == []  # D: 1/3 (reset — must NOT fire!)
    assert wd.evaluate(groups_of(cleared)) == []  # cleared: 1/3 (reset — must NOT fire!)
    assert wd.evaluate(groups_of(cleared)) == []  # cleared: 2/3
    actions = wd.evaluate(groups_of(cleared))  # cleared: 3/3
    assert len(actions) == 1
    assert actions[0].kind == "cleared"
    assert actions[0].group == 1


def test_empty_groups_does_not_seed_baseline():
    wd = SlotTableWatchdog()
    assert wd.evaluate([]) == []
    # Next non-empty poll still seeds silently without firing configured.
    assert wd.evaluate(groups_of(table())) == []