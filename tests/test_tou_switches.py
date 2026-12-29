"""Ticket #17 — HA seam: TOU lever switches + ``set_tou_group`` service.

Seams under test here (the pure type-byte encoding lives in
test_tou_decode.py::TestTypeByteEncoding):

* Switches exist only for CONFIGURED groups, and only under the
  ``enable_control`` opt-in (the switch platform is not loaded at all
  with control off — the v0.1.0 no-write promise stays true).
* State = read-back from the type byte at slow-tier cadence, with an
  immediate refresh after a verified write so the UI doesn't snap back.
* Writes go through #15's guarded ``write_lever`` path: fresh FC03 read
  preserves app-updated week bits, derived encoding (never hardcoded
  ``0xF9``), idempotent no-ops send zero FC16 writes.
* Guard semantics end-to-end: cooldown hit, budget exhaustion, verify
  mismatch, protocol rejection, and transient timeout are notified AND
  raise ``ServiceValidationError`` / ``HomeAssistantError``; verify
  mismatch notifications use a separate notification ID and blip the
  switch unavailable (both from switch calls and service calls) until
  the next slow-tier read-back recovers it.
* Service ``goodwe_eha.set_tou_group``: strict group schema, multi-entry
  targeting/ambiguity handling, rejects unknown/cleared/control-off.
* Auto-add wiring: a watchdog-confirmed new group gets its switch +
  sensor at runtime only after 3 confirming polls (no reload); a cleared
  group goes unavailable (entity retained, never deleted).
* Reconfigure toggle: disabling ``enable_control`` cleanly unloads the
  switch platform; re-enabling works without stale entities or warnings.
"""

from __future__ import annotations

import asyncio

import pytest
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from custom_components.goodwe_eha import (
    NOTIFICATION_ID_CONTROL_MISMATCH,
    NOTIFICATION_ID_CONTROL_WRITE,
)
from custom_components.goodwe_eha.const import (
    CONF_ENABLE_CONTROL,
    TOU_SLOT_REGISTERS,
    TOU_SLOT_TABLE_ADDRESS,
    TOU_TYPE_BYTE_OFFSET,
)

from .helpers import Dongle, setup_entry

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
    """One explicit slow-tier cycle + let dispatched tasks settle."""
    if entry is not None:
        await entry.runtime_data.slow.async_refresh()
    await hass.async_block_till_done()


async def _settle(hass, entry, polls: int = 1) -> None:
    """Run ``polls`` slow cycles (the watchdog needs 3 to confirm)."""
    for _ in range(polls):
        await _refresh_slow(hass, entry)


def _writes_to(dongle, address: int) -> list[int]:
    """The values the fake slave received for one register."""
    return [values[0] for _unit, addr, values in dongle.slave.received_writes if addr == address]


def _fast_writes(entry) -> None:
    """Test-only: shrink the write path's verify/retry pauses."""
    control = entry.runtime_data.control
    control._verify_delay = 0.01
    control._retry_delay = 0.01


def _attach_notification_capture(hass):
    """Capture the persistent-notification dispatcher signal synchronously."""
    from homeassistant.components.persistent_notification import (
        SIGNAL_PERSISTENT_NOTIFICATIONS_UPDATED,
    )
    from homeassistant.helpers.dispatcher import async_dispatcher_connect

    captured: list[dict] = []

    @callback
    def _capture(update_type, changed):
        del update_type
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
            # Ticket #30 (T12): the fast-charge lever is not a time-group
            # switch; its existence/gating is covered in
            # test_fast_charge_levers.py.
            and e.entity_id != "switch.inverter_fast_charge_lever"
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
        assert _writes_to(dongle, G2_TYPE_ADDR) == [0xF97F]
        await hass.async_block_till_done()
        assert hass.states.get("switch.inverter_tou_group_2_lever").state == "on"

    async def test_post_write_refreshes_switch_state_immediately(
        self, hass, dongle
    ):
        """After a verified write, the switch reflects ON without manual slow refresh."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        assert hass.states.get("switch.inverter_tou_group_2_lever").state == "off"
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": "switch.inverter_tou_group_2_lever"},
            blocking=True,
        )
        await hass.async_block_till_done()
        assert hass.states.get("switch.inverter_tou_group_2_lever").state == "on"
        assert hass.states.get("sensor.inverter_tou_group_2").state.startswith("ON · ")

    async def test_turn_off_writes_disabled_word(self, hass, dongle):
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        await hass.services.async_call(
            "switch",
            "turn_off",
            {"entity_id": "switch.inverter_tou_group_1_lever"},
            blocking=True,
        )
        assert _writes_to(dongle, G1_TYPE_ADDR) == [0x067F]
        await hass.async_block_till_done()
        assert hass.states.get("switch.inverter_tou_group_1_lever").state == "off"

    async def test_custom_week_bits_are_preserved(self, hass, dongle):
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        armed = list(G1_REGS)
        armed[2] = 0xF902  # ON, bit1 (Tue) only
        _write_group(dongle, 1, armed)
        # Intentionally do NOT refresh slow tier first: write_lever reads fresh.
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
            with pytest.raises(ServiceValidationError):
                await hass.services.async_call(
                    "goodwe_eha", "set_tou_group",
                    {"group": 2, "enabled": False}, blocking=True,
                )
        finally:
            unsub()
        assert _writes_to(dongle, G2_TYPE_ADDR) == [0xF97F]
        assert any("cooldown" in m["message"].lower() for m in messages)

    async def test_budget_exhaustion_rejects_and_notifies(self, hass, dongle):
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        guard = entry.runtime_data.control.guard
        for _ in range(guard._budget):
            guard.record(G2_TYPE_ADDR)
        messages, unsub = _attach_notification_capture(hass)
        try:
            with pytest.raises(ServiceValidationError):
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
        """Write-then-verify failure: unavailable + dedicated notification ID,
        no blind retry; next slow poll recovers observationally and routine
        rejections never overwrite the mismatch notification."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        messages, unsub = _attach_notification_capture(hass)
        try:
            dongle.slave.write_mode = "ignore"
            with pytest.raises(HomeAssistantError):
                await hass.services.async_call(
                    "switch", "turn_on",
                    {"entity_id": "switch.inverter_tou_group_2_lever"},
                    blocking=True,
                )
            assert len(_writes_to(dongle, G2_TYPE_ADDR)) == 1  # no blind retry
            assert hass.states.get("switch.inverter_tou_group_2_lever").state == "unavailable"
            mismatch_notes = [
                m for m in messages
                if m["notification_id"] == NOTIFICATION_ID_CONTROL_MISMATCH
            ]
            assert mismatch_notes
            assert "stick" in mismatch_notes[0]["message"].lower()

            # A routine cooldown rejection uses the separate notification ID.
            with pytest.raises(ServiceValidationError):
                await hass.services.async_call(
                    "goodwe_eha", "set_tou_group",
                    {"group": 2, "enabled": True}, blocking=True,
                )
            stored = hass.data["persistent_notification"]
            assert NOTIFICATION_ID_CONTROL_MISMATCH in stored
            assert NOTIFICATION_ID_CONTROL_WRITE in stored

            dongle.slave.write_mode = "ok"
            await _settle(hass, entry, 1)
            assert hass.states.get("switch.inverter_tou_group_2_lever").state == "off"
        finally:
            unsub()

    async def test_service_verify_mismatch_marks_switch_unavailable(
        self, hass, dongle
    ):
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        dongle.slave.write_mode = "ignore"
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                "goodwe_eha", "set_tou_group",
                {"group": 2, "enabled": True}, blocking=True,
            )
        assert hass.states.get("switch.inverter_tou_group_2_lever").state == "unavailable"
        dongle.slave.write_mode = "ok"
        await _settle(hass, entry, 1)
        assert hass.states.get("switch.inverter_tou_group_2_lever").state == "off"

    async def test_wire_failure_not_notified_twice(self, hass, dongle):
        """A transient FC16 timeout retries once then notifies once."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        # The silent slave must trip the RESPONSE wait: set the pymodbus
        # comm_params.timeout (the wrapper's _timeout is ineffective once
        # the client is built, and timeout_connect is the CONNECT wait).
        entry.runtime_data.client._timeout = 0.05
        if entry.runtime_data.client._client is not None:
            entry.runtime_data.client._client.comm_params.timeout = 0.05
            entry.runtime_data.client._client.comm_params.timeout_connect = 0.05
        messages, unsub = _attach_notification_capture(hass)
        try:
            dongle.slave.write_mode = "silent"
            with pytest.raises(HomeAssistantError):
                # wait_for safety net: if the response timeout ever stops
                # firing, the test fails fast instead of hanging.
                await asyncio.wait_for(
                    hass.services.async_call(
                        "switch", "turn_on",
                        {"entity_id": "switch.inverter_tou_group_2_lever"},
                        blocking=True,
                    ),
                    timeout=10,
                )
            assert len(_writes_to(dongle, G2_TYPE_ADDR)) == 2
            failed = [m for m in messages if "failed twice" in m["message"].lower()]
            assert len(failed) == 1
            assert hass.states.get("switch.inverter_tou_group_2_lever").state != "unavailable"
        finally:
            unsub()

    async def test_protocol_rejection_fails_fast_without_retry(self, hass, dongle):
        """Deterministic EXC2 rejection fails in 1 attempt (no retry sleep)."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        messages, unsub = _attach_notification_capture(hass)
        try:
            dongle.slave.write_mode = "exc"
            with pytest.raises(HomeAssistantError):
                await hass.services.async_call(
                    "switch", "turn_on",
                    {"entity_id": "switch.inverter_tou_group_2_lever"},
                    blocking=True,
                )
            assert len(_writes_to(dongle, G2_TYPE_ADDR)) == 1
            rejected = [m for m in messages if "rejected by device" in m["message"].lower()]
            assert len(rejected) == 1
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
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                "goodwe_eha", "set_tou_group",
                {"group": 2, "enabled": False}, blocking=True,
            )
        assert _writes_to(dongle, G2_TYPE_ADDR) == [0xF97F]

    async def test_idempotent_service_write_is_noop(self, hass, dongle):
        entry = await setup_entry(hass, dongle, enable_control=True)
        _fast_writes(entry)
        # g1 is already ON (0xF97F); requesting enabled=True sends zero FC16s.
        await hass.services.async_call(
            "goodwe_eha", "set_tou_group",
            {"group": 1, "enabled": True}, blocking=True,
        )
        assert dongle.slave.received_writes == []
        assert entry.runtime_data.control.guard.writes_used == 0

    async def test_service_rejects_unconfigured_group_with_notification(
        self, hass, dongle
    ):
        await setup_entry(hass, dongle, enable_control=True)
        messages, unsub = _attach_notification_capture(hass)
        try:
            with pytest.raises(ServiceValidationError):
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
            with pytest.raises(ServiceValidationError):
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
            with pytest.raises(ServiceValidationError):
                await hass.services.async_call(
                    "goodwe_eha", "set_tou_group",
                    {"group": 1, "enabled": True}, blocking=True,
                )
        finally:
            unsub()
        assert dongle.slave.received_writes == []
        assert any("control" in m["message"].lower() for m in messages)

    @pytest.mark.parametrize("group", [0, 9, True, 1.5])
    async def test_service_schema_rejects_invalid_group(self, hass, dongle, group):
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

    async def test_service_multi_entry_targeting_and_ambiguity(self, hass, dongle):
        dongle2 = Dongle()
        await dongle2.start()
        try:
            entry1 = await setup_entry(hass, dongle, enable_control=True)
            entry2 = await setup_entry(hass, dongle2, enable_control=True)
            _fast_writes(entry1)
            _fast_writes(entry2)

            # Ambiguous without entry_id when two control entries are loaded.
            with pytest.raises(ServiceValidationError, match="multiple"):
                await hass.services.async_call(
                    "goodwe_eha", "set_tou_group",
                    {"group": 2, "enabled": True}, blocking=True,
                )
            assert dongle.slave.received_writes == []
            assert dongle2.slave.received_writes == []

            # Targeting entry2 writes only to dongle2.
            await hass.services.async_call(
                "goodwe_eha", "set_tou_group",
                {"group": 2, "enabled": True, "entry_id": entry2.entry_id},
                blocking=True,
            )
            assert dongle.slave.received_writes == []
            assert _writes_to(dongle2, G2_TYPE_ADDR) == [0xF97F]
        finally:
            await dongle2.close()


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
        # Debounce: switch must NOT appear on polls 1 or 2.
        await _settle(hass, entry, 1)
        assert hass.states.get("switch.inverter_tou_group_3_lever") is None
        await _settle(hass, entry, 1)
        assert hass.states.get("switch.inverter_tou_group_3_lever") is None
        await _settle(hass, entry, 1)  # poll 3 confirms
        switch = hass.states.get("switch.inverter_tou_group_3_lever")
        sensor = hass.states.get("sensor.inverter_tou_group_3")
        assert switch is not None
        assert sensor is not None
        assert switch.state == "on"
        notifications, unsub = _attach_notification_capture(hass)
        try:
            with pytest.raises(HomeAssistantError):
                await hass.services.async_call(
                    "switch", "turn_off",
                    {"entity_id": "switch.inverter_tou_group_3_lever"},
                    blocking=True,
                )
        finally:
            unsub()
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
        assert state is not None
        assert state.state == "unavailable"
        ent_reg = er.async_get(hass)
        assert ent_reg.async_get("switch.inverter_tou_group_2_lever") is not None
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
        for entity_id in SWITCH_ENTITY_IDS:
            state = hass.states.get(entity_id)
            assert state is None or state.state == "unavailable"


class TestReconfigurePlatformLifecycle:
    """loaded_platforms snapshot keeps unload/reload accurate across reconfigure."""

    async def test_reconfigure_disable_control_unloads_switch_platform_and_reenable_works(
        self, hass, dongle
    ):
        entry = await setup_entry(hass, dongle, enable_control=True)
        assert hass.states.get("switch.inverter_tou_group_1_lever").state == "on"

        # Disable control via reconfigure: switch platform must unload cleanly.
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
        assert result["reason"] == "reconfigure_successful"
        state_after_disable = hass.states.get("switch.inverter_tou_group_1_lever")
        assert state_after_disable is None or state_after_disable.state == "unavailable"

        # Re-enable control: switch returns and writes work again.
        result = await entry.start_reconfigure_flow(hass)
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
        assert result["reason"] == "reconfigure_successful"
        _fast_writes(entry)
        assert hass.states.get("switch.inverter_tou_group_1_lever").state == "on"
        await hass.services.async_call(
            "switch", "turn_off",
            {"entity_id": "switch.inverter_tou_group_1_lever"},
            blocking=True,
        )
        assert _writes_to(dongle, G1_TYPE_ADDR) == [0x067F]

    async def test_reconfigure_enable_control_with_switch_component_loaded_no_warning(
        self, hass, dongle, caplog
    ):
        assert await async_setup_component(hass, "switch", {})
        entry = await setup_entry(hass, dongle, enable_control=False)
        caplog.clear()
        result = await entry.start_reconfigure_flow(hass)
        await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "host": dongle.host,
                "port": dongle.port,
                "unit_id": 247,
                CONF_ENABLE_CONTROL: True,
            },
        )
        await hass.async_block_till_done()
        assert not any(
            "Ignored unload request" in rec.message for rec in caplog.records
        )
        assert hass.states.get("switch.inverter_tou_group_1_lever").state == "on"
