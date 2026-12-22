"""Ticket #16 — HA platform seam (PHACC): TOU summary sensors, the two
raw-only config sensors, and the control-gated discovery watchdog.

Seams under test here (the pure decode + slow-tier + watchdog-core
seams live in test_tou_decode.py / test_tou_readback.py /
test_tou_watchdog.py):

* Summary sensors: one per CONFIGURED group (fake-slave seed: groups
  1-2 configured, 3-8 empty), state = the human summary, attributes =
  the full decoded view. No entity for empty groups.
* Lifecycle: a group cleared in the app makes its sensor UNAVAILABLE
  (never deleted — no registry surgery); a newly configured group gets
  its sensor on the next slow poll.
* 47606/47616: always-on raw-only config sensors (ticket #16 kill
  criteria — per-mille scale never field-cross-checked).
* Watchdog (enable_control opt-in): ``goodwe_eha_tou_group_changed``
  event after 3 confirming polls, flapping suppressed, cleared group
  -> persistent notification, type-byte (arm) changes invisible.
"""

from __future__ import annotations

import pytest
from homeassistant.helpers import entity_registry as er

from custom_components.goodwe_eha.const import (
    EVENT_TOU_GROUP_CHANGED,
    MAX_GRID_CHARGE_POWER_ADDRESS,
    PARALLEL_STRONG_CHARGE_ADDRESS,
)

from .helpers import setup_entry

# Entity ids for the two raw config sensors + the two configured groups
# in the fake-slave seed (g1 discharge, g2 charge). Groups 3-8 are empty
# in the seed and must NOT have entities.
TOU_ENTITY_IDS = [
    "sensor.inverter_max_grid_charge_power_raw",
    "sensor.inverter_parallel_strong_charge_raw",
    "sensor.inverter_tou_group_1",
    "sensor.inverter_tou_group_2",
]

G1_REGS = [0x121F, 0x1500, 0xF97F, 0x0352, 0x0028, 0x1FFF]
G2_REGS = [0x0B01, 0x0F3B, 0x067F, 0xFC18, 0x0064, 0x0FFF]
G3_REGS = [0x0800, 0x0900, 0xF97F, 0x0320, 0x0028, 0x0FFF]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable loading of the custom integration under test."""
    del enable_custom_integrations


def _write_group(dongle, number: int, regs: list[int]) -> None:
    """Seed one group's six registers on the fake slave."""
    base = 47547 + (number - 1) * 6
    for offset, value in enumerate(regs):
        dongle.slave.registers[base + offset] = value


async def _refresh_slow(hass, entry) -> None:
    """One explicit slow-tier cycle + let dispatched tasks settle."""
    await entry.runtime_data.slow.async_refresh()
    await hass.async_block_till_done()


class TestRawConfigSensors:
    """47606/47616: always-on, raw-only, documented uncertainty."""

    async def test_sensors_exist_with_raw_values(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        grid = hass.states.get("sensor.inverter_max_grid_charge_power_raw")
        parallel = hass.states.get("sensor.inverter_parallel_strong_charge_raw")
        assert grid is not None
        assert parallel is not None
        assert grid.state == "0"  # observed single-state seed
        assert parallel.state == "500"
        ent_reg = er.async_get(hass)
        for eid in (
            "sensor.inverter_max_grid_charge_power_raw",
            "sensor.inverter_parallel_strong_charge_raw",
        ):
            entity = ent_reg.async_get(eid)
            assert entity is not None
        # Raw-only: no unit of measurement on either sensor.
        for eid in (
            "sensor.inverter_max_grid_charge_power_raw",
            "sensor.inverter_parallel_strong_charge_raw",
        ):
            assert hass.states.get(eid).attributes.get(
                "unit_of_measurement"
            ) is None

    async def test_raw_only_note_documents_scale_uncertainty(self, hass, dongle):
        await setup_entry(hass, dongle)
        state = hass.states.get("sensor.inverter_parallel_strong_charge_raw")
        assert state is not None
        note = state.attributes.get("note", "")
        assert "raw" in note.lower()
        assert "per-mille" in note or "scale" in note.lower()

    async def test_values_pass_through_unscaled(self, hass, dongle):
        """Raw-only means NO decode: a register change renders 1:1."""
        entry = await setup_entry(hass, dongle)
        dongle.slave.registers[PARALLEL_STRONG_CHARGE_ADDRESS] = 750
        dongle.slave.registers[MAX_GRID_CHARGE_POWER_ADDRESS] = 12
        await _refresh_slow(hass, entry)
        assert (
            hass.states.get("sensor.inverter_parallel_strong_charge_raw").state
            == "750"
        )
        assert (
            hass.states.get("sensor.inverter_max_grid_charge_power_raw").state
            == "12"
        )


class TestSummarySensors:
    """One summary sensor per configured group; none for empty groups."""

    async def test_only_configured_groups_get_entities(self, hass, dongle):
        await setup_entry(hass, dongle)
        ent_reg = er.async_get(hass)
        entry_entities = {
            e.entity_id
            for e in ent_reg.entities.values()
            if e.config_entry_id is not None and "tou_group" in e.entity_id
        }
        assert entry_entities == {
            "sensor.inverter_tou_group_1",
            "sensor.inverter_tou_group_2",
        }

    async def test_state_is_human_summary(self, hass, dongle):
        await setup_entry(hass, dongle)
        g1 = hass.states.get("sensor.inverter_tou_group_1")
        g2 = hass.states.get("sensor.inverter_tou_group_2")
        assert g1 is not None and g2 is not None
        assert (
            g1.state == "ON · 18:31–21:00 · daily · discharge 85% · floor 40%"
        )
        assert (
            g2.state == "OFF · 11:01–15:59 · daily · charge 100% · target 100%"
        )

    async def test_attributes_carry_full_decoded_view(self, hass, dongle):
        await setup_entry(hass, dongle)
        attrs = hass.states.get("sensor.inverter_tou_group_1").attributes
        assert attrs["group"] == 1
        assert attrs["start"] == "18:31"
        assert attrs["end"] == "21:00"
        assert attrs["days"] == "daily"
        assert attrs["direction"] == "discharge"
        assert attrs["param1_pct"] == pytest.approx(85.0)
        assert attrs["param2"] == 40
        assert attrs["months"] == "all year + bit 12 set"
        assert attrs["registers"] == G1_REGS
        assert attrs["armed"] is True

    async def test_cleared_group_goes_unavailable_never_deleted(
        self, hass, dongle
    ):
        """Acceptance criterion: cleared -> unavailable, entity stays."""
        entry = await setup_entry(hass, dongle)
        _write_group(dongle, 1, [0x0000] * 6)
        await _refresh_slow(hass, entry)
        state = hass.states.get("sensor.inverter_tou_group_1")
        assert state is not None  # never deleted — no registry surgery
        assert state.state == "unavailable"
        # The other group is untouched.
        assert (
            hass.states.get("sensor.inverter_tou_group_2").state != "unavailable"
        )

    async def test_new_group_gets_sensor_on_next_poll(self, hass, dongle):
        """Read-back is unconditional: a group configured in the app
        appears without the control opt-in (the watchdog's gated job is
        the event + notification, tested below)."""
        entry = await setup_entry(hass, dongle)
        assert hass.states.get("sensor.inverter_tou_group_3") is None
        _write_group(dongle, 3, G3_REGS)
        await _refresh_slow(hass, entry)
        state = hass.states.get("sensor.inverter_tou_group_3")
        assert state is not None
        assert (
            state.state
            == "ON · 08:00–09:00 · daily · discharge 80% · floor 40%"
        )

    async def test_recleared_group_returns_when_reconfigured(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        _write_group(dongle, 1, [0x0000] * 6)
        await _refresh_slow(hass, entry)
        assert hass.states.get("sensor.inverter_tou_group_1").state == "unavailable"
        _write_group(dongle, 1, G1_REGS)
        await _refresh_slow(hass, entry)
        state = hass.states.get("sensor.inverter_tou_group_1")
        assert state.state != "unavailable"
        assert "discharge 85%" in state.state


class TestWatchdogBridge:
    """Control-gated: event + persistent notification semantics."""

    async def test_no_bridge_without_opt_in(self, hass, dongle):
        entry = await setup_entry(hass, dongle)
        assert entry.runtime_data.tou_bridge is None

    async def test_bridge_spawns_under_opt_in(self, hass, dongle):
        entry = await setup_entry(hass, dongle, enable_control=True)
        assert entry.runtime_data.tou_bridge is not None

    async def test_new_group_fires_event_after_three_confirmations(
        self, hass, dongle
    ):
        entry = await setup_entry(hass, dongle, enable_control=True)
        events: list = []
        hass.bus.async_listen(EVENT_TOU_GROUP_CHANGED, events.append)

        _write_group(dongle, 4, G3_REGS)
        await _refresh_slow(hass, entry)
        await _refresh_slow(hass, entry)
        assert events == []  # debounce: 2 confirming polls is not enough
        await _refresh_slow(hass, entry)
        assert len(events) == 1
        data = events[0].data
        assert data["group"] == 4
        assert data["old"] is None
        assert data["new"]["start"] == "08:00"
        # Confirmed state stays quiet.
        await _refresh_slow(hass, entry)
        assert len(events) == 1

    async def test_flapping_window_change_never_fires(self, hass, dongle):
        entry = await setup_entry(hass, dongle, enable_control=True)
        events: list = []
        hass.bus.async_listen(EVENT_TOU_GROUP_CHANGED, events.append)

        moved = list(G1_REGS)
        moved[0] = 0x1230  # 18:48 instead of 18:31
        _write_group(dongle, 1, moved)
        await _refresh_slow(hass, entry)  # pending 1
        await _refresh_slow(hass, entry)  # pending 2
        _write_group(dongle, 1, G1_REGS)  # reverted before confirmation
        await _refresh_slow(hass, entry)
        assert events == []  # acceptance: flapping < 3 polls -> no event

    async def test_window_change_fires_with_old_and_new_payload(
        self, hass, dongle
    ):
        entry = await setup_entry(hass, dongle, enable_control=True)
        events: list = []
        hass.bus.async_listen(EVENT_TOU_GROUP_CHANGED, events.append)

        moved = list(G2_REGS)
        moved[1] = 0x0F59  # end 15:89 -> structure change
        _write_group(dongle, 2, moved)
        for _ in range(3):
            await _refresh_slow(hass, entry)
        assert len(events) == 1
        data = events[0].data
        assert data["group"] == 2
        assert data["old"]["end"] == "15:59"
        assert data["new"]["end"] == "15:89"

    async def test_cleared_group_fires_notification_and_event(
        self, hass, dongle
    ):
        entry = await setup_entry(hass, dongle, enable_control=True)
        events: list = []
        notifications: list = []
        hass.bus.async_listen(EVENT_TOU_GROUP_CHANGED, events.append)
        # Capture the persistent-notification dispatcher signal the
        # bridge's notify callback (wired in __init__) fires — no
        # component setup or monkeypatching needed.
        from homeassistant.components.persistent_notification import (
            SIGNAL_PERSISTENT_NOTIFICATIONS_UPDATED,
        )
        from homeassistant.core import callback
        from homeassistant.helpers.dispatcher import async_dispatcher_connect

        @callback
        def _capture(update_type, changed):
            notifications.extend(changed.values())

        unsub = async_dispatcher_connect(
            hass, SIGNAL_PERSISTENT_NOTIFICATIONS_UPDATED, _capture
        )
        try:
            _write_group(dongle, 2, [0x0000] * 6)
            for _ in range(3):
                await _refresh_slow(hass, entry)
        finally:
            unsub()

        assert len(notifications) == 1
        assert "group 2" in notifications[0]["message"].lower()
        assert len(events) == 1
        assert events[0].data["new"] is None
        # And the sensor went unavailable (data-driven, never deleted).
        assert hass.states.get("sensor.inverter_tou_group_2").state == "unavailable"

    async def test_failed_slow_polls_do_not_replay_stale_watchdog_data(
        self, hass, dongle
    ):
        """Failure #1 and failure #3 notify listeners with stale data; watchdog ignores them."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        events: list = []
        hass.bus.async_listen(EVENT_TOU_GROUP_CHANGED, events.append)

        # Single transient poll with group 4 configured (pending 1/3).
        _write_group(dongle, 4, G3_REGS)
        await _refresh_slow(hass, entry)
        assert events == []

        # Outage: 3 consecutive failures fire listeners on #1 and #3.
        # If stale coordinator.data were replayed, pending would hit 3/3.
        dongle.slave.registers.pop(35187, None)
        for _ in range(3):
            await _refresh_slow(hass, entry)
        assert entry.runtime_data.slow.last_update_success is False
        assert events == []

    async def test_type_byte_change_is_invisible(self, hass, dongle):
        """Arm-state reflection is lagged — discovery must not key on it."""
        entry = await setup_entry(hass, dongle, enable_control=True)
        events: list = []
        hass.bus.async_listen(EVENT_TOU_GROUP_CHANGED, events.append)

        disarmed = list(G1_REGS)
        disarmed[2] = 0x067F  # type byte OFF, same structure
        _write_group(dongle, 1, disarmed)
        for _ in range(5):
            await _refresh_slow(hass, entry)
        assert events == []
        # The summary sensor still shows the new arm state (read-back).
        assert (
            hass.states.get("sensor.inverter_tou_group_1").state.startswith(
                "OFF · "
            )
        )

    async def test_bridge_stops_with_entry(self, hass, dongle):
        entry = await setup_entry(hass, dongle, enable_control=True)
        bridge = entry.runtime_data.tou_bridge
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        # Unsubscribed: a late evaluate changes nothing observable.
        assert bridge._unsub is None