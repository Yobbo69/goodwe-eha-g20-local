"""TOU lever switches + ``set_tou_group`` service wiring (ticket #17).

The control-gated write surface: one switch per CONFIGURED time group
(the platform is loaded only under the ``enable_control`` opt-in, so
control-off entries keep the v0.1.0 read-only promise — zero write
function codes, zero dead controls for the empty groups 3-8).

Design settled in the 2026-12-22 grilling; field evidence in vault
A.4 / the 2026-12-22 soak (group-2 lever verified bidirectionally,
group-1 lever verified inside its discharge window, 19:46-19:49):

* **Arm semantics.** The type byte arms the slot; the window gates
  activation (the 10:35 pre-arm test: arming 26 min early charged
  nothing until 11:01). The switch is "arm this time group", never
  "charge/discharge now" — automations may pre-arm safely.
* **State = read-back.** The switch shows the type byte decoded from
  the slow-tier poll at its cadence — the inverter register is the
  only truth (the app renders a stale cloud copy, vault 2026-12-22).
  No optimistic state: after a verified write the switch follows on
  the next slow poll (~10 s), which is the ticket's honesty rule.
* **Derived lever words.** ON/OFF words come from the library encoding
  (``tou.SlotGroup.on_word`` / ``off_word``: enabled = 255 - type,
  disabled = raw type) with the week bits preserved — never a
  hardcoded ``0xF9``.
* **Guards are non-negotiable.** Every write travels #15's guarded
  path (whitelist, per-register cooldown, daily budget,
  write-then-verify). Neither the switch nor the service can bypass
  them; the write path's notify callback (wired in ``__init__``)
  surfaces every rejection as a persistent notification.
* **Failure semantics.** A verify mismatch (the suspected SEMS revert
  signature) marks the switch unavailable — never blind-retried; the
  next read-back recovers it (HA filters unavailable entities out of
  toggle calls, so the mark must not be sticky) and the notification
  is the durable record. A group cleared in the app goes unavailable
  through its data-driven ``available``; entities are never deleted
  (no registry surgery).
* **Auto-add.** The control-gated watchdog (#16) confirms newly
  configured groups and exposes their switch through the same
  exposer list that exposes the summary sensor; the manager also
  syncs on every slow poll so a group configured while the slow tier
  was down still gets its switch (appearance is harmless — the
  event/notification side stays debounced in the watchdog).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    TOU_SLOT_REGISTERS,
    TOU_SLOT_TABLE_ADDRESS,
    TOU_TYPE_BYTE_OFFSET,
)
from .coordinator import (
    DATA_KEY_TOU_SLOTS,
    GoodWeEhaConfigEntry,
    GoodWeTierCoordinator,
)
from .control import ControlWriteError, ControlWritePath, WriteVerifyMismatch
from .modbus import GoodWeModbusError
from .sensor import _device_info
from .tou import SlotGroup

_LOGGER = logging.getLogger(__name__)


def _type_byte_address(group_number: int) -> int:
    """The +2 mode-register address of one time group (the lever)."""
    return (
        TOU_SLOT_TABLE_ADDRESS
        + (group_number - 1) * TOU_SLOT_REGISTERS
        + TOU_TYPE_BYTE_OFFSET
    )


class TouGroupSwitch(CoordinatorEntity[GoodWeTierCoordinator], SwitchEntity):
    """One TOU time-group lever switch (ticket #17).

    State is the arm read-back from the type byte (slow-tier cadence);
    writes go through #15's guarded path with the week bits and the
    schedule type preserved. Availability is data-driven like the
    summary sensor: a cleared group flips it unavailable (entity
    kept), and a verify mismatch marks it unavailable until the next
    read-back recovers it.
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: GoodWeTierCoordinator,
        entry: GoodWeEhaConfigEntry,
        group_number: int,
    ) -> None:
        """Bind to the slow tier; identity is keyed by group number."""
        super().__init__(coordinator)
        self._group_number = group_number
        self._attr_unique_id = (
            f"{entry.entry_id}-inverter-tou_group_{group_number}_lever"
        )
        self._attr_device_info = _device_info(entry, "inverter")
        self._attr_translation_key = f"tou_group_{group_number}_lever"
        # Set on a verify mismatch (the write did not stick); cleared
        # by the next successful write. While set, the switch is
        # unavailable — the ticket's no-blind-retry rule.
        self._write_failed = False

    @property
    def _control(self) -> ControlWritePath | None:
        """The entry's guarded write path (None = control off)."""
        entry = self.coordinator.config_entry
        runtime = getattr(entry, "runtime_data", None)
        return getattr(runtime, "control", None)

    def _group(self) -> SlotGroup | None:
        """The live decoded group, or None while the tier is unavailable."""
        data = self.coordinator.serveable_data
        if data is None:
            return None
        for group in data.get(DATA_KEY_TOU_SLOTS) or ():
            if group.number == self._group_number:
                return group
        return None

    @callback
    def _handle_coordinator_update(self) -> None:
        """A fresh read-back arrived: any mismatch mark is stale.

        The ticket's no-blind-retry rule forbids re-writing, not
        re-observing: once the next slow poll lands, the switch
        recovers and shows the register truth (the read-back). HA
        filters unavailable entities out of toggle service calls, so
        a sticky mark would be a death sentence — the notification
        is the durable record of the mismatch, the blip is the
        signal.
        """
        self._write_failed = False
        super()._handle_coordinator_update()

    @property
    def available(self) -> bool:
        """Tier available, control present, group configured, write healthy."""
        group = self._group()
        return (
            not self._write_failed
            and self.coordinator.is_available
            and self._control is not None
            and group is not None
            and group.configured
        )

    @property
    def is_on(self) -> bool:
        """The arm read-back from the type byte (False while unavailable)."""
        group = self._group()
        return bool(group is not None and group.configured and group.armed)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Arm the slot: write the enabled type byte, week bits preserved."""
        await self._lever_write(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disarm the slot: write the disabled type byte, week bits preserved."""
        await self._lever_write(False)

    async def _lever_write(self, enable: bool) -> None:
        """One guarded lever write; failures follow the ticket's semantics.

        The write path owns the notification for every rejection and
        failure (its notify callback is wired to a persistent
        notification in ``__init__``), so this method only adds the
        switch-local state: a verify mismatch marks the switch
        unavailable, any successful write recovers it.
        """
        group = self._group()
        if group is None or not group.configured:
            _LOGGER.warning(
                "lever write skipped: TOU group %d is not configured",
                self._group_number,
            )
            return
        control = self._control
        if control is None:
            _LOGGER.warning(
                "lever write skipped: control is not enabled (group %d)",
                self._group_number,
            )
            return
        address = _type_byte_address(group.number)
        word = group.on_word if enable else group.off_word
        try:
            await control.write(address, word)
        except WriteVerifyMismatch:
            # The value did not stick (suspected SEMS/cloud revert):
            # unavailable until a later write succeeds. Never blind
            # retry (the write path already notified).
            self._write_failed = True
            self.async_write_ha_state()
            return
        except ControlWriteError:
            # Cooldown / budget / whitelist rejection: the write path
            # already notified with the specific reason.
            return
        except GoodWeModbusError as err:
            # Both wire attempts failed: the write path already
            # notified; the switch stays available (state follows the
            # next read-back, which will show the untouched register).
            _LOGGER.warning("lever write failed on the wire: %s", err)
            return
        self._write_failed = False
        self.async_write_ha_state()


class TouSwitchManager:
    """Owns the lever-switch lifecycle for the TOU slot table.

    Mirrors :class:`~.sensor.TouSensorManager`: exposure is
    deliberately NOT debounced here (a switch appearing for a group
    that flaps in the app is harmless — the event/notification side
    stays debounced in the control-gated watchdog), and switches are
    never removed (a cleared group's switch goes unavailable through
    its data-driven ``available``).
    """

    def __init__(
        self,
        coordinator: GoodWeTierCoordinator,
        entry: GoodWeEhaConfigEntry,
        async_add_entities: AddEntitiesCallback,
    ) -> None:
        """Bind to the slow tier and the platform's add-entities callback."""
        self._coordinator = coordinator
        self._entry = entry
        self._async_add_entities = async_add_entities
        self._exposed: set[int] = set()
        self._unsub: Callable[[], None] | None = None

    def async_start(self) -> None:
        """Initial sync + subscribe to slow-tier updates (idempotent)."""
        self._sync()
        if self._unsub is None:

            @callback
            def _on_update(_: Any = None) -> None:
                self._sync()

            self._unsub = self._coordinator.async_add_listener(_on_update)

    async def async_stop(self) -> None:
        """Unsubscribe from the slow tier."""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def expose_group(self, group: SlotGroup) -> None:
        """Idempotent single-group exposure (the watchdog's hook)."""
        if group.number in self._exposed:
            return
        self._exposed.add(group.number)
        self._async_add_entities(
            [TouGroupSwitch(self._coordinator, self._entry, group.number)]
        )

    def _sync(self) -> None:
        """Ensure every configured group has a switch (never removes)."""
        data = self._coordinator.data
        if not data:
            return
        groups: list[SlotGroup] | None = data.get(DATA_KEY_TOU_SLOTS)
        if groups is None:
            return
        new = [g for g in groups if g.configured and g.number not in self._exposed]
        if not new:
            return
        for group in new:
            self._exposed.add(group.number)
        self._async_add_entities(
            [
                TouGroupSwitch(self._coordinator, self._entry, g.number)
                for g in new
            ]
        )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GoodWeEhaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the TOU lever switches from a config entry.

    Only reached under the ``enable_control`` opt-in (the platform is
    loaded conditionally in ``__init__``), so the manager can assume a
    write path exists — switches still degrade to read-back-only
    availability if one is somehow missing.
    """
    del hass
    runtime = entry.runtime_data
    manager = TouSwitchManager(runtime.slow, entry, async_add_entities)
    manager.async_start()
    # Keep the manager reachable so entry shutdown unsubscribes its
    # slow-tier listener (platforms unload before runtime shutdown).
    runtime.tou_switch_manager = manager
    if runtime.tou_bridge is not None:
        # Ticket #17: the switch auto-add hangs off the same watchdog
        # exposer list as the summary sensor (confirmed groups only).
        runtime.tou_bridge.add_group_exposer(manager.expose_group)
