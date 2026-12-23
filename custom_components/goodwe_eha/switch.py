"""Control-gated lever switches: TOU time groups (#17) + fast charge (#30).

The control-gated write surface: one switch per CONFIGURED time group
plus the fast-charge lever (the platform is loaded only under the
``enable_control`` opt-in, so control-off entries keep the v0.1.0
read-only promise — zero write function codes, zero dead controls for
the empty groups 3-8).

Design settled in the 2026-12-22 grilling; field evidence in vault
A.4 / the 2026-12-22 soak (group-2 lever verified bidirectionally,
group-1 lever verified inside its discharge window, 19:46-19:49):

* **Arm semantics.** The type byte arms the slot; the window gates
  activation (the 10:35 pre-arm test: arming 26 min early charged
  nothing until 11:01). The switch is "arm this time group", never
  "charge/discharge now" — automations may pre-arm safely.
* **State = read-back.** The switch shows the type byte decoded from
  the slow-tier poll — the inverter register is the only truth (the app
  renders a stale cloud copy, vault 2026-12-22). After a verified write,
  the switch requests an immediate slow-tier refresh so both the switch
  and summary sensor reflect the verified register without UI snap-back.
* **Fresh read-modify-write.** Writes go through
  ``ControlWritePath.write_lever`` which reads the live mode register
  inside the write lock immediately before deriving ON/OFF words from
  the library encoding (disabled = raw type, enabled = 255 - type) with
  ``week_bits`` preserved — never a hardcoded ``0xF9`` and never stale
  ``week_bits`` from an old slow poll.
* **Guards are non-negotiable.** Every write travels #15's guarded
  path (whitelist, per-register cooldown, rolling 24h budget,
  write-then-verify). Neither the switch nor the service can bypass
  them; the write path's notify callbacks (wired in ``__init__``)
  surface every rejection/mismatch as a persistent notification, and
  failures also raise ``HomeAssistantError``.
* **Failure semantics.** A verify mismatch (the suspected SEMS revert
  signature) marks the switch unavailable — never blind-retried; the
  next slow read-back recovers it (HA filters unavailable entities out of
  toggle calls, so the mark must not be sticky) and the dedicated
  mismatch notification is the durable record. A group cleared in the
  app goes unavailable through its data-driven ``available``; entities
  are never deleted (no registry surgery).
* **Debounced auto-add.** At initial setup, every already-configured
  group gets a switch immediately. Once the initial snapshot has been
  synced and the watchdog is active, newly appearing groups wait for
  #16's 3-poll debounced watchdog confirmation before creating a
  permanent switch entity in the registry.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .control import ControlWriteError, ControlWritePath, WriteVerifyMismatch
from .coordinator import (
    DATA_KEY_FAST_CHARGE_ENABLE_RAW,
    DATA_KEY_FAST_CHARGE_STOP_SOC,
    DATA_KEY_TOU_SLOTS,
    GoodWeEhaConfigEntry,
    GoodWeTierCoordinator,
)
from .fastcharge import disable_fast_charge, enable_fast_charge
from .modbus import GoodWeModbusError
from .sensor import _device_info
from .tou import SlotGroup, type_byte_address

# Coordinators handle all polling, so no entity-level parallel updates needed.
PARALLEL_UPDATES = 0

_LOGGER = logging.getLogger(__name__)


class TouGroupSwitch(CoordinatorEntity[GoodWeTierCoordinator], SwitchEntity):
    """One TOU time-group lever switch (ticket #17).

    State is the arm read-back from the type byte (slow-tier cadence);
    writes go through #15's guarded ``write_lever`` path with fresh
    ``week_bits`` and schedule type preserved. Availability is
    data-driven like the summary sensor: a cleared group flips it
    unavailable (entity kept), and a verify mismatch marks it
    unavailable until the next slow-tier read-back recovers it.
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
        # Set on a verify mismatch (the write did not stick) so the
        # switch blips unavailable; cleared observationally on the next
        # slow-tier coordinator update (or a later successful write).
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
    def mark_write_failed(self) -> None:
        """Mark the switch unavailable after a verify mismatch (service or switch)."""
        self._write_failed = True
        self.async_write_ha_state()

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
        """One guarded lever write; failures notify and raise HomeAssistantError."""
        group = self._group()
        if group is None or not group.configured:
            message = f"TOU group {self._group_number} is not configured"
            _LOGGER.warning("lever write skipped: %s", message)
            raise HomeAssistantError(message)
        control = self._control
        if control is None:
            message = f"control is not enabled (group {self._group_number})"
            _LOGGER.warning("lever write skipped: %s", message)
            raise HomeAssistantError(message)
        address = type_byte_address(group.number)
        try:
            await control.write_lever(address, enable)
        except WriteVerifyMismatch as err:
            # The value did not stick (suspected SEMS/cloud revert):
            # blip unavailable until the next slow-tier read-back
            # recovers it. Never blind-retry (write path notified).
            self._write_failed = True
            self.async_write_ha_state()
            raise HomeAssistantError(str(err)) from err
        except ControlWriteError as err:
            # Cooldown / budget / whitelist / invalid-state rejection:
            # the write path already notified with the specific reason.
            raise HomeAssistantError(str(err)) from err
        except GoodWeModbusError as err:
            # Wire failure: the write path already notified; the switch
            # stays available (state follows the read-back).
            _LOGGER.warning("lever write failed on the wire: %s", err)
            raise HomeAssistantError(str(err)) from err
        self._write_failed = False
        await self.coordinator.async_request_refresh()


class FastChargeSwitch(CoordinatorEntity[GoodWeTierCoordinator], SwitchEntity):
    """Fast-charge lever switch (ticket #30 / T12).

    State = the 47545 read-back at slow-tier cadence. **Enabled is not
    charging**: the register does not self-reset after the firmware
    auto-stop (field-proven 2026-12-23, vault A.6), so the switch can
    read ON while the function sits idle. The enabled≠charging copy
    lives in the set_fast_charge service description and registers.md
    (hassfest forbids entity ``description`` translations).

    Turn-on consumes the stop-SOC slider snapshot (the runtime holder
    the number platform maintains; falls back to the device's current
    47546 when the slider is unavailable) and writes the target (47546)
    BEFORE the enable (47545=1) through #15's guarded path — a failed
    target write aborts before the enable, so fast charge never engages
    on a stale target. Turn-off writes 47545=0 only (restore-to-0).
    Skip-if-unchanged: enabling when the device already holds both
    values sends zero FC16 (SEMS write endurance).
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: GoodWeTierCoordinator,
        entry: GoodWeEhaConfigEntry,
    ) -> None:
        """Bind to the slow tier; identity is fixed (no discovery)."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}-inverter-fast_charge_lever"
        self._attr_device_info = _device_info(entry, "inverter")
        self._attr_translation_key = "fast_charge_lever"
        # Set on a verify mismatch; cleared on the next slow-tier
        # read-back (same non-sticky blip semantics as TouGroupSwitch).
        self._write_failed = False

    @property
    def _control(self) -> ControlWritePath | None:
        """The entry's guarded write path (None = control off)."""
        entry = self.coordinator.config_entry
        runtime = getattr(entry, "runtime_data", None)
        return getattr(runtime, "control", None)

    @property
    def _current_enable(self) -> int | None:
        """The raw 47545 read-back (None while the tier is unavailable)."""
        data = self.coordinator.serveable_data
        if data is None:
            return None
        return data.get(DATA_KEY_FAST_CHARGE_ENABLE_RAW)

    @property
    def _current_stop_soc(self) -> int | None:
        """The raw 47546 read-back (fallback target when no slider)."""
        data = self.coordinator.serveable_data
        if data is None:
            return None
        return data.get(DATA_KEY_FAST_CHARGE_STOP_SOC)

    @callback
    def mark_write_failed(self) -> None:
        """Mark the switch unavailable after a verify mismatch."""
        self._write_failed = True
        self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        """A fresh read-back arrived: any mismatch mark is stale."""
        self._write_failed = False
        super()._handle_coordinator_update()

    @property
    def available(self) -> bool:
        """Tier available, control present, read-back known, write healthy."""
        return (
            not self._write_failed
            and self.coordinator.is_available
            and self._control is not None
            and self._current_enable is not None
        )

    @property
    def is_on(self) -> bool:
        """The 47545 read-back (False while unavailable)."""
        return self._current_enable == 1

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable fast charge: slider snapshot target first, then 47545=1."""
        entry = self.coordinator.config_entry
        runtime = getattr(entry, "runtime_data", None)
        target = getattr(runtime, "fast_charge_target", None)
        if target is None:
            # Slider unavailable/disabled: keep the device's current target.
            target = self._current_stop_soc
        await self._lever_write(True, target)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable fast charge: 47545=0 only (restore-to-0)."""
        await self._lever_write(False, None)

    async def _lever_write(self, enable: bool, stop_soc: int | None) -> None:
        """One guarded enable/disable cycle; failures raise HomeAssistantError."""
        control = self._control
        if control is None:
            message = "control is not enabled (fast-charge lever)"
            _LOGGER.warning("fast-charge write skipped: %s", message)
            raise HomeAssistantError(message)
        try:
            if enable:
                await enable_fast_charge(
                    control,
                    stop_soc=stop_soc,
                    current_stop_soc=self._current_stop_soc,
                    current_enable=self._current_enable,
                )
            else:
                await disable_fast_charge(control, current_enable=self._current_enable)
        except WriteVerifyMismatch as err:
            # The value did not stick (suspected SEMS/cloud revert): blip
            # unavailable until the next slow-tier read-back recovers it.
            # Never blind-retry (write path notified).
            self._write_failed = True
            self.async_write_ha_state()
            raise HomeAssistantError(str(err)) from err
        except (ControlWriteError, ValueError) as err:
            # Cooldown / budget / whitelist rejection (write path already
            # notified) or a validation reject (raised before any write).
            raise HomeAssistantError(str(err)) from err
        except GoodWeModbusError as err:
            # Wire failure: the write path already notified; the switch
            # stays available (state follows the read-back).
            _LOGGER.warning("fast-charge write failed on the wire: %s", err)
            raise HomeAssistantError(str(err)) from err
        self._write_failed = False
        await self.coordinator.async_request_refresh()


class TouSwitchManager:
    """Owns the lever-switch lifecycle for the TOU slot table.

    At startup, every already-configured group gets a switch on the
    first successful slow-tier snapshot. Once that initial sync lands
    and ``use_watchdog`` is True, runtime additions are gated on the
    3-poll debounced watchdog calling :meth:`expose_group`, preventing a
    single transient non-zero poll from creating a permanent switch
    entity. Switches are never removed (a cleared group's switch goes
    unavailable through its data-driven ``available``).
    """

    def __init__(
        self,
        coordinator: GoodWeTierCoordinator,
        entry: GoodWeEhaConfigEntry,
        async_add_entities: AddEntitiesCallback,
        *,
        use_watchdog: bool = True,
    ) -> None:
        """Bind to the slow tier and the platform's add-entities callback."""
        self._coordinator = coordinator
        self._entry = entry
        self._async_add_entities = async_add_entities
        self._use_watchdog = use_watchdog
        self._exposed: set[int] = set()
        self._entities: dict[int, TouGroupSwitch] = {}
        self._initial_synced = False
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

    def mark_write_failed(self, group_number: int) -> None:
        """Propagate a service-triggered verify mismatch to its switch entity."""
        entity = self._entities.get(group_number)
        if entity is not None:
            entity.mark_write_failed()

    def _create_entity(self, group_number: int) -> TouGroupSwitch:
        """Construct and track a single lever switch entity."""
        entity = TouGroupSwitch(self._coordinator, self._entry, group_number)
        self._exposed.add(group_number)
        self._entities[group_number] = entity
        return entity

    def expose_group(self, group: SlotGroup) -> None:
        """Idempotent single-group exposure (the watchdog's hook)."""
        if group.number in self._exposed:
            return
        self._async_add_entities([self._create_entity(group.number)])

    def _sync(self) -> None:
        """Expose configured groups initially (and on updates when no watchdog)."""
        if not self._coordinator.last_update_success:
            return
        if self._use_watchdog and self._initial_synced:
            return
        data = self._coordinator.serveable_data
        if not data:
            return
        groups: list[SlotGroup] | None = data.get(DATA_KEY_TOU_SLOTS)
        if groups is None:
            return
        self._initial_synced = True
        new = [g for g in groups if g.configured and g.number not in self._exposed]
        if not new:
            return
        self._async_add_entities([self._create_entity(g.number) for g in new])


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
    manager = TouSwitchManager(
        runtime.slow,
        entry,
        async_add_entities,
        use_watchdog=runtime.tou_bridge is not None,
    )
    manager.async_start()
    # Keep the manager reachable so entry shutdown unsubscribes its
    # slow-tier listener (platforms unload before runtime shutdown).
    runtime.tou_switch_manager = manager
    if runtime.tou_bridge is not None:
        # Ticket #17: the switch auto-add hangs off the same watchdog
        # exposer list as the summary sensor (confirmed groups only).
        runtime.tou_bridge.add_group_exposer(manager.expose_group)
    # Ticket #30 (T12): the fast-charge lever is a single static entity
    # (47545/47546 always exist — no discovery needed), so it joins the
    # same opt-in-gated switch platform without a manager.
    async_add_entities([FastChargeSwitch(runtime.slow, entry)])
