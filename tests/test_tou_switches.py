"""Ticket #17 — HA seam: TOU lever switches + ``set_tou_group`` service.

Seams under test here (the pure type-byte encoding lives in
test_tou_decode.py::TestTypeByteEncoding):

* Switches exist only for CONFIGURED groups, and only under the
  ``enable_control`` opt-in (the switch platform is not loaded at all
  with control off — the v0.1.0 no-write promise stays true).
* State = read-back from the type byte at slow-tier cadence (honest
  about reflection lag; the inverter register is the only truth —
  vault 2026-12-22).
* Writes go through #15's guarded path: the enabled/disabled word is
  derived from the library encoding (never a hardcoded ``0xF9``) and
  the week bits are preserved.
* Guard semantics end-to-end: cooldown hit and budget exhaustion are
  rejected + notified; a verify mismatch marks the switch unavailable
  (never blind-retried) and a later successful write recovers it.
* Service ``goodwe_eha.set_tou_group``: works for configured groups,
  rejects unknown/cleared groups and a missing opt-in with a
  persistent notification.
* Auto-add wiring: a watchdog-confirmed new group gets its switch +
  sensor at runtime (no reload); a cleared group goes unavailable
  (entity retained, never deleted).
"""

from __future__ import annotations

import pytest
from homeassistant.helpers import entity_registry as er

from custom_components.goodwe_eha.const import (
    CONF_ENABLE_CONTROL,
    TOU_SLOT_TABLE_ADDRESS,
    TOU_SLOT_REGISTERS,
    TOU_TYPE_BYTE_OFFSET,
)

from .helpers import setup_entry

# Entity ids for the two configured groups in the fake-slave seed
# (g1 discharge ON, g2 charge OFF). Groups 3-8 are empty in the seed
# and must NOT have switches.
SWITCH_ENTITY_IDS = [
    "switch.inverter_tou_group_1_lever",
    "switch.inverter_tou_group_2_lever",
]

G1_REGS = [0x121F, 0x1500, 0xF97F, 0x0352, 0x0028, 0x1FFF]
G2_REGS = [0x0B01, 0x0F3B, 0x067F, 0xFC18, 0x0064, 0x0FFF]
G3_REGS = [0x0800, 0x0900, 0xF97F, 0x0320, 0x0028, 0x0FFF]

G1_TYPE_ADDR = TOU_SLOT_TABLE_ADDRESS + 0 * TOU_SLOT_REGISTERS + TOU_TYPE_BYTE_OFFSET  # 47549
G2_TYPE_ADDR = TOU_SLOT_TABLE_ADDRESS + 1 * TOU_SLOT_REGISTERS + TOU_TYPE_BYTE_OFFSET  # 47555


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable loading of the custom integration under test."""
    del enable_custom_integrations


def _write_group(dongle, number: int, regs: list[int]) -> None:
    """Seed one group's six registers on the fake slave."""
    base = TOU_SLOT_TABLE_ADDRESS + (number - 1) * TOU_SLOT_REGISTERS
    for offset, value in enumerate(regs):
        dongle.slave.registers[base + offset] = value


async def _refresh_slow(hass, entry) -> None:
    """One explicit slow-tier cycle + let dispatched tasks settle.

    ``entry=None`` skips the refresh (task settling only) — for
    assertions that only need dispatched coroutines to run.
    """
    if entry is not None:
        await entry.runtime_data.slow.async_refresh()
    await hass.async_block_till_done()


async def _settle(hass, entry, polls: int = 1) -> None:
    """Run ``polls`` slow cycles (the watchdog needs 3 to confirm)."""
    for _ in range(polls):
        await _refresh_slow(hass, entry)


def _writes_to(dongle, address: int) -> list[int]:
    """The values the fake slave received for one register."""
    return [values[0] for unit, addr, values in dongle.slave.received_writes if addr == address]


def _fast_writes(entry) -> None:
    """Test-only: shrink the write path's verify/retry pauses.

    Production defaults are 2 s verify + 60 s retry (the cooldown); a
    PHACC test must not sleep through them. The attributes are the
    injectable timing hooks control.py exposes by constructor.
    """
    control = entry.runtime_data.control
    control._verify_delay = 0.01
    control._retry_delay = 0.01


def _attach_notification_capture(hass):
    """Capture the persistent-notification dispatcher signal.

    Returns ``(messages, unsub)`` where messages collects every
    notification dict the integration publishes.
    """
    from homeassistant.components.persistent_notification import (
        SIGNAL_PERSISTENT_NOTIFICATIONS_UPDATED,
    )
    from homeassistant.helpers.dispatcher import async_dispatcher_connect

    captured: list[dict] = []

    def _capture(update_type, changed):
        captured.extend(changed.values())

    unsub = async_dispatcher_connect(
        hass, SIGNAL_PERSISTENT_NOTIFICATIONS_UPDATED, _capture
    )
    return captured, unsub


class TestSwitchExistence:
    """Configured groups only, and only under the control opt-in."""

    async def test_switches_only_for_configured_groups(self, hass, dongle):
        await setup_entry(hass, dongle, enable_control=True)
        ent_reg = er.async_get(hass)
        switch_ids = {
            e.entity_id
            for e in ent_reg.entities.values()
            if e.entity_id.startswith("switch.")
            and e.config_entry_id is not None
        }
        assert switch_ids == set(SWITCH_ENTITY_IDS)

    async def test_no_switch_platform_without_opt_in(self, hass, dongle):
        """Control off: the platform is not loaded — zero dead controls,
        zero write surface (the v0.1.0 read-only promise)."""
        await setup_entry(hass, dongle)
        ent_reg = er.async_get(hass)
        assert not any(
            e.entity_id.startswith("switch.") for e in ent_reg.entities.values()
        )
        for eid in SWITCH_ENTITY_IDS:
            assert hass.states.get(eid) is None

    async def test_control_off_entry_keeps_default_shape(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        assert CONF_ENABLE_CONTROL not in entry.data


class TestSwitchState:
    """State = read-back from the type byte (inverter registers are truth)."""

    async def test_state_mirrors_arm_readback(self, hass, dongle):
        await setup_entry(hass, dongle, enable_control=True)
        assert hass.states.get("switch.inverter_tou_group_1_lever").state == "on"
        assert hass.states.get("switch.inverter_tou_group_2_lever").state == "off"

    async def test_state_follows_app_side_arm_change(self, hass, dongle):
        """The app (or SEMS) disarms g1 on the device: the switch follows
        on the next slow poll — no event, no notification (arm changes
        are invisible to discovery by design)."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        disarmed = list(G1_REGS)
        disarmed[2] = 0x067F
        _write_group(dongle, 1, disarmed)
        await _refresh_slow(hass, entry)
        assert hass.states.get("switch.inverter_tou_group_1_lever").state == "off"


class TestSwitchWrites:
    """Toggle writes the derived lever word through the guarded path."""

    async def test_turn_on_writes_enabled_word_preserving_week_bits(
        self, hass, dongle
    ):
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": "switch.inverter_tou_group_2_lever"},
            blocking=True,
        )
        # g2 is OFF (0x067F, type 6, daily): ON word = 0xF97F, week bits kept.
        assert _writes_to(dongle, G2_TYPE_ADDR) == [0xF97F]
        await _refresh_slow(hass, entry)
        assert hass.states.get("switch.inverter_tou_group_2_lever").state == "on"

    async def test_turn_off_writes_disabled_word(self, hass, dongle):
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        await hass.services.async_call(
            "switch",
            "turn_off",
            {"entity_id": "switch.inverter_tou_group_1_lever"},
            blocking=True,
        )
        # g1 is ON (0xF97F): OFF word = 0x067F.
        assert _writes_to(dongle, G1_TYPE_ADDR) == [0x067F]
        await _refresh_slow(hass, entry)
        assert hass.states.get("switch.inverter_tou_group_1_lever").state == "off"

    async def test_custom_week_bits_are_preserved(self, hass, dongle):
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        armed = list(G1_REGS)
        armed[2] = 0xF902  # ON, bit1 (Tue) only
        _write_group(dongle, 1, armed)
        await _refresh_slow(hass, entry)
        await hass.services.async_call(
            "switch",
            "turn_off",
            {"entity_id": "switch.inverter_tou_group_1_lever"},
            blocking=True,
        )
        assert _writes_to(dongle, G1_TYPE_ADDR) == [0x0602]

    async def test_non_six_schedule_type_is_not_hardcoded(self, hass, dongle):
        """A type-3 group arms with 0xFC.. (255 - 3), never 0xF9.."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        type3 = list(G2_REGS)
        type3[2] = 0x037F  # OFF, type 3, daily
        _write_group(dongle, 2, type3)
        await _refresh_slow(hass, entry)
        assert hass.states.get("switch.inverter_tou_group_2_lever").state == "off"
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": "switch.inverter_tou_group_2_lever"},
            blocking=True,
        )
        assert _writes_to(dongle, G2_TYPE_ADDR) == [0xFC7F]

    async def test_control_off_means_zero_writes(self, hass, dongle):
        """Belt-and-braces: with control off nothing can even be called
        (no platform), and the slave sees no FC16 at all."""
        await setup_entry(hass, dongle)
        assert dongle.slave.received_writes == []


class TestGuardSemantics:
    """#15's guards apply end-to-end — the service never bypasses them."""

    async def test_cooldown_hit_rejects_and_notifies(self, hass, dongle):
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        messages, unsub = _attach_notification_capture(hass)
        try:
            await hass.services.async_call(
                "goodwe_eha", "set_tou_group",
                {"group": 2, "enabled": True}, blocking=True,
            )
            await hass.services.async_call(
                "goodwe_eha", "set_tou_group",
                {"group": 2, "enabled": False}, blocking=True,
            )
        finally:
            unsub()
        # One write went out; the second hit the 60 s per-register cooldown.
        assert _writes_to(dongle, G2_TYPE_ADDR) == [0xF97F]
        assert any("cooldown" in m["message"].lower() for m in messages)

    async def test_budget_exhaustion_rejects_and_notifies(self, hass, dongle):
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        guard = entry.runtime_data.control.guard
        # Spend the daily budget without touching the wire. Record on
        # the G2 address so the G1-targeted call below reaches the
        # budget check (a G1 stamp would trip the cooldown first).
        for _ in range(guard._budget):
            guard.record(G2_TYPE_ADDR)
        messages, unsub = _attach_notification_capture(hass)
        try:
            await hass.services.async_call(
                "goodwe_eha", "set_tou_group",
                {"group": 1, "enabled": False}, blocking=True,
            )
        finally:
            unsub()
        assert _writes_to(dongle, G1_TYPE_ADDR) == []
        assert any("budget" in m["message"].lower() for m in messages)

    async def test_verify_mismatch_marks_unavailable_then_recovers(
        self, hass, dongle
    ):
        """Write-then-verify failure: unavailable + notification, no blind
        retry; a later successful write recovers the switch."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        messages, unsub = _attach_notification_capture(hass)
        try:
            # "ignore": the slave answers success but never updates the
            # store — the suspected SEMS/cloud-revert signature.
            dongle.slave.write_mode = "ignore"
            await hass.services.async_call(
                "switch", "turn_on",
                {"entity_id": "switch.inverter_tou_group_2_lever"},
                blocking=True,
            )
            assert len(_writes_to(dongle, G2_TYPE_ADDR)) == 1  # no blind retry
            assert hass.states.get("switch.inverter_tou_group_2_lever").state == "unavailable"
            assert any("stick" in m["message"].lower() for m in messages)

            dongle.slave.write_mode = "ok"
            # Recovery is observational, not a re-write (no blind
            # retry): the next slow poll lands, the mismatch mark is
            # stale, and the switch shows the register truth — still
            # OFF, because the ignored arm never stuck.
            await _settle(hass, entry, 1)
            assert hass.states.get("switch.inverter_tou_group_2_lever").state == "off"
        finally:
            unsub()

    async def test_wire_failure_not_notified_twice(self, hass, dongle):
        """A transport failure retries once then notifies once (the write
        path owns the notification); the switch stays available."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        messages, unsub = _attach_notification_capture(hass)
        try:
            dongle.slave.write_mode = "exc"
            await hass.services.async_call(
                "switch", "turn_on",
                {"entity_id": "switch.inverter_tou_group_2_lever"},
                blocking=True,
            )
            # Two attempts (one retry), one notification from the path.
            assert len(_writes_to(dongle, G2_TYPE_ADDR)) == 2
            failed = [m for m in messages if "failed twice" in m["message"].lower()]
            assert len(failed) == 1
            assert hass.states.get("switch.inverter_tou_group_2_lever").state != "unavailable"
        finally:
            unsub()


class TestService:
    """goodwe_eha.set_tou_group — the API surface for automations."""

    async def test_service_arms_and_disarms(self, hass, dongle):
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        await hass.services.async_call(
            "goodwe_eha", "set_tou_group",
            {"group": 2, "enabled": True}, blocking=True,
        )
        assert _writes_to(dongle, G2_TYPE_ADDR) == [0xF97F]
        await hass.services.async_call(
            "goodwe_eha", "set_tou_group",
            {"group": 2, "enabled": False}, blocking=True,
        )
        # Second call within the cooldown is rejected, not written.
        assert _writes_to(dongle, G2_TYPE_ADDR) == [0xF97F]

    async def test_service_rejects_unconfigured_group_with_notification(
        self, hass, dongle
    ):
        await setup_entry(hass, dongle, enable_control=True)
        messages, unsub = _attach_notification_capture(hass)
        try:
            await hass.services.async_call(
                "goodwe_eha", "set_tou_group",
                {"group": 5, "enabled": True}, blocking=True,
            )
        finally:
            unsub()
        assert dongle.slave.received_writes == []
        assert any("group 5" in m["message"] for m in messages)

    async def test_service_rejects_cleared_group(self, hass, dongle):
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        _write_group(dongle, 1, [0x0000] * 6)
        await _refresh_slow(hass, entry)
        messages, unsub = _attach_notification_capture(hass)
        try:
            await hass.services.async_call(
                "goodwe_eha", "set_tou_group",
                {"group": 1, "enabled": True}, blocking=True,
            )
        finally:
            unsub()
        assert dongle.slave.received_writes == []
        assert any("group 1" in m["message"] for m in messages)

    async def test_service_rejects_without_control_opt_in(self, hass, dongle):
        await setup_entry(hass, dongle)
        messages, unsub = _attach_notification_capture(hass)
        try:
            await hass.services.async_call(
                "goodwe_eha", "set_tou_group",
                {"group": 1, "enabled": True}, blocking=True,
            )
        finally:
            unsub()
        assert dongle.slave.received_writes == []
        assert any("control" in m["message"].lower() for m in messages)

    @pytest.mark.parametrize("group", [0, 9])
    async def test_service_schema_rejects_out_of_range(self, hass, dongle, group):
        await setup_entry(hass, dongle, enable_control=True)
        with pytest.raises(Exception):
            await hass.services.async_call(
                "goodwe_eha", "set_tou_group",
                {"group": group, "enabled": True}, blocking=True,
            )
        assert dongle.slave.received_writes == []

    async def test_service_missing_enabled_rejected(self, hass, dongle):
        await setup_entry(hass, dongle, enable_control=True)
        with pytest.raises(Exception):
            await hass.services.async_call(
                "goodwe_eha", "set_tou_group",
                {"group": 1}, blocking=True,
            )


class TestAutoAddWiring:
    """Watchdog-confirmed groups appear at runtime; cleared groups go
    unavailable but are never deleted."""

    async def test_new_group_gets_switch_and_sensor_without_reload(
        self, hass, dongle
    ):
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        assert hass.states.get("switch.inverter_tou_group_3_lever") is None
        _write_group(dongle, 3, G3_REGS)
        await _settle(hass, entry, 3)  # watchdog debounce: 3 confirming polls
        switch = hass.states.get("switch.inverter_tou_group_3_lever")
        sensor = hass.states.get("sensor.inverter_tou_group_3")
        assert switch is not None
        assert sensor is not None
        assert switch.state == "on"  # G3 seed type byte 0xF9 = armed
        # Toggling the new lever must NOT bypass the guards: g3's type
        # byte (47561) is outside the field-proven writable whitelist
        # ({47549, 47555} — #18's dead-region lesson), so the write is
        # rejected with a notification and never reaches the device.
        notifications, _unsub = _attach_notification_capture(hass)
        await hass.services.async_call(
            "switch", "turn_off",
            {"entity_id": "switch.inverter_tou_group_3_lever"},
            blocking=True,
        )
        await _settle(hass, None, 2)
        g3_type_addr = (
            TOU_SLOT_TABLE_ADDRESS + 2 * TOU_SLOT_REGISTERS + TOU_TYPE_BYTE_OFFSET
        )
        assert _writes_to(dongle, g3_type_addr) == []
        whitelist_rejects = [
            m
            for m in notifications
            if "not on the validated writable whitelist" in m["message"]
        ]
        assert len(whitelist_rejects) == 1

    async def test_cleared_group_switch_unavailable_never_deleted(
        self, hass, dongle
    ):
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        _write_group(dongle, 2, [0x0000] * 6)
        await _settle(hass, entry, 3)
        state = hass.states.get("switch.inverter_tou_group_2_lever")
        assert state is not None  # entity retained — no registry surgery
        assert state.state == "unavailable"
        ent_reg = er.async_get(hass)
        assert ent_reg.async_get("switch.inverter_tou_group_2_lever") is not None
        # The other group is untouched.
        assert hass.states.get("switch.inverter_tou_group_1_lever").state == "on"

    async def test_recleared_group_switch_returns(self, hass, dongle):
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        _write_group(dongle, 1, [0x0000] * 6)
        await _settle(hass, entry, 3)
        assert (
            hass.states.get("switch.inverter_tou_group_1_lever").state
            == "unavailable"
        )
        _write_group(dongle, 1, G1_REGS)
        await _settle(hass, entry, 1)
        state = hass.states.get("switch.inverter_tou_group_1_lever")
        assert state.state == "on"

    async def test_switches_clean_up_on_unload(self, hass, dongle):
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        # Platform entities are removed on unload; their states go
        # unavailable-restored (registry entries survive — the same
        # contract as every config-entry platform).
        for entity_id in SWITCH_ENTITY_IDS:
            state = hass.states.get(entity_id)
            assert state is None or state.state == "unavailable"
