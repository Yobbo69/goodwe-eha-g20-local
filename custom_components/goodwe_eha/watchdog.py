"""Discovery watchdog for the TOU slot table (ticket #16).

Two layers, one module:

* :class:`SlotTableWatchdog` — the pure debounce/diff engine. It consumes
  decoded :class:`~custom_components.goodwe_eha.tou.SlotGroup` lists and
  emits :class:`WatchdogAction` values; no I/O, no HA, fully
  deterministic (tests drive ``evaluate()`` directly). Keys on
  **window/structure fields only** — the type byte (arm state)
  reflection is lagged (field-proven 2026-12-22), so arm toggles never
  produce actions. Debounce: an action fires only after
  ``WATCHDOG_CONFIRM_POLLS`` (3) consecutive polls confirm the same new
  structure; a flap that reverts before then resets the counter and
  never fires.

* :class:`TouWatchdogBridge` — the HA adapter (below). Spawned only
  under the ``enable_control`` opt-in (the ticket's gate), it subscribes
  to the slow-tier coordinator, runs the watchdog on every update, and
  translates actions into the ``goodwe_eha_tou_group_changed`` event,
  persistent notifications (cleared groups), and summary-sensor
  exposure (newly configured groups).

Split note: #15 originally shipped ``SlotTablePoller`` as "the
watchdog's hook", but #16 rides the SLOW TIER instead — the summary
sensors need an unconditional table read anyway (read-back is the
ticket's goal, not control), the ~10 s slow cadence is what makes the
ticket's "~30 s" debounce arithmetic work, and the poller's
12-register/60 s scope cannot discover groups 3-8. ``SlotTablePoller``
has been retired since nothing consumed it; the slow tier is the sole
poller.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable

from homeassistant.core import HomeAssistant, callback

from .const import (
    EVENT_TOU_GROUP_CHANGED,
    WATCHDOG_CONFIRM_POLLS,
)
from .coordinator import DATA_KEY_TOU_SLOTS, GoodWeSlowCoordinator
from .tou import SlotGroup, structure_key, structure_payload

_LOGGER = logging.getLogger(__name__)

#: Async notification callback (message -> None); #17 wires persistent
#: notifications; tests collect into a list; ``None`` = log-only.
NotifyCallback = Callable[[str], Any]


@dataclass(frozen=True)
class WatchdogAction:
    """One confirmed slot-table change the bridge must react to.

    ``kind`` is ``"configured"`` (empty -> set), ``"changed"`` (set ->
    different set), or ``"cleared"`` (set -> empty). ``old``/``new`` are
    JSON-safe decoded-state payloads (None on the respective side).
    """

    kind: str
    group: int
    old: dict | None
    new: dict | None


def _kind_of(old: SlotGroup | None, new: SlotGroup | None) -> str:
    if old is None and new is not None:
        return "configured"
    if old is not None and new is None:
        return "cleared"
    return "changed"


class SlotTableWatchdog:
    """Pure debounce/diff engine over decoded slot groups.

    State: the last CONFIRMED group per number (``SlotGroup`` or None
    when unconfigured) plus a per-group pending counter. The first
    ``evaluate()`` seeds the baseline silently — enabling control (or
    restarting HA) must not fire a burst of "configured" events for
    slots that were already set.
    """

    def __init__(
        self, confirmations: int = WATCHDOG_CONFIRM_POLLS
    ) -> None:
        """Store the debounce depth; state starts empty (unseeded)."""
        self._confirmations = confirmations
        self._confirmed: dict[int, SlotGroup | None] = {}
        self._pending: dict[int, int] = {}
        self._pending_key: dict[int, tuple | None] = {}
        self._seeded = False

    def evaluate(self, groups: list[SlotGroup]) -> list[WatchdogAction]:
        """Diff one poll's decoded groups against the confirmed state."""
        if not groups:
            return []
        actions: list[WatchdogAction] = []
        for group in groups:
            number = group.number
            current = group if group.configured else None
            if not self._seeded:
                self._confirmed[number] = current
                continue
            confirmed = self._confirmed.get(number)
            current_key = structure_key(current) if current is not None else None
            confirmed_key = (
                structure_key(confirmed) if confirmed is not None else None
            )
            if current_key == confirmed_key:
                self._pending[number] = 0
                self._pending_key.pop(number, None)
                continue
            if (
                number in self._pending_key
                and self._pending_key[number] == current_key
            ):
                self._pending[number] = self._pending.get(number, 0) + 1
            else:
                self._pending_key[number] = current_key
                self._pending[number] = 1
            if self._pending[number] >= self._confirmations:
                actions.append(
                    WatchdogAction(
                        kind=_kind_of(confirmed, current),
                        group=number,
                        old=structure_payload(confirmed) if confirmed else None,
                        new=structure_payload(current) if current else None,
                    )
                )
                self._confirmed[number] = current
                self._pending[number] = 0
                self._pending_key.pop(number, None)
        self._seeded = True
        return actions


class TouWatchdogBridge:
    """HA adapter: slow-tier updates -> events, notifications, sensors.

    Spawned only under the control opt-in (ticket #16's gate). Every
    slow-tier update runs the watchdog; confirmed actions become:

    * ``goodwe_eha_tou_group_changed`` event (group number + old/new
      decoded state) for ``configured`` and ``changed``;
    * a persistent notification for ``cleared`` (plus the event — an
      automation may still want to react);
    * group exposure for ``configured`` via the registered exposer
      hooks (the sensor platform's manager — #16 — and the switch
      platform's manager — #17's auto-add — share the list).
    """

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: GoodWeSlowCoordinator,
        *,
        notify: NotifyCallback | None = None,
        watchdog: SlotTableWatchdog | None = None,
    ) -> None:
        """Bind to the slow coordinator; side effects are injectable."""
        self._hass = hass
        self._coordinator = coordinator
        self._exposers: list[Callable[[SlotGroup], None]] = []
        self._notify = notify
        self._watchdog = watchdog if watchdog is not None else SlotTableWatchdog()
        self._unsub: Callable[[], None] | None = None

    @property
    def watchdog(self) -> SlotTableWatchdog:
        """The debounce engine behind this bridge."""
        return self._watchdog

    def add_group_exposer(self, exposer: Callable[[SlotGroup], None]) -> None:
        """Register a group-exposure hook (deduplicated append).

        Platforms register at their setup — the bridge is constructed
        in ``__init__`` before the platforms exist. Ticket #16 wires
        the sensor manager, ticket #17 the switch manager, onto the
        same list. Each hook is belt-and-braces: the managers also
        sync on every slow update themselves, and ``expose_group`` is
        idempotent.
        """
        if exposer not in self._exposers:
            self._exposers.append(exposer)

    def async_start(self) -> None:
        """Subscribe to slow-tier updates (idempotent).

        Seeds the baseline from whatever the slow tier already holds, so
        the first live poll diffs against setup-time state: slots that
        were already configured must not fire a burst of "configured"
        events once control is enabled.
        """
        if self._unsub is None:
            # First evaluate seeds the baseline silently (no actions).
            self._handle_update()

            @callback
            def _on_update(_: Any = None) -> None:
                self._handle_update()

            self._unsub = self._coordinator.async_add_listener(_on_update)

    async def async_stop(self) -> None:
        """Unsubscribe from the slow tier."""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def _handle_update(self) -> None:
        """One slow-tier update: evaluate, then dispatch (sync-safe)."""
        if not self._coordinator.last_update_success:
            return
        data = self._coordinator.serveable_data
        if not data:
            return
        groups: list[SlotGroup] | None = data.get(DATA_KEY_TOU_SLOTS)
        if groups is None:
            return
        actions = self._watchdog.evaluate(list(groups))
        if not actions:
            return
        # Coordinator listeners run on the event loop; dispatch async
        # side effects as a task so the listener stays synchronous.
        self._hass.async_create_task(self._dispatch(actions))

    async def _dispatch(self, actions: list[WatchdogAction]) -> None:
        """Fire events / notifications / sensor exposure for actions."""
        for action in actions:
            if action.kind == "configured":
                self._hass.bus.async_fire(
                    EVENT_TOU_GROUP_CHANGED,
                    {"group": action.group, "old": None, "new": action.new},
                )
                group = self._find_group(action.group)
                if group is not None:
                    for exposer in list(self._exposers):
                        try:
                            exposer(group)
                        except Exception:  # noqa: BLE001 — one platform must not starve the others
                            _LOGGER.warning(
                                "group exposer failed", exc_info=True
                            )
            elif action.kind == "changed":
                self._hass.bus.async_fire(
                    EVENT_TOU_GROUP_CHANGED,
                    {
                        "group": action.group,
                        "old": action.old,
                        "new": action.new,
                    },
                )
            elif action.kind == "cleared":
                self._hass.bus.async_fire(
                    EVENT_TOU_GROUP_CHANGED,
                    {"group": action.group, "old": action.old, "new": None},
                )
                message = (
                    f"TOU group {action.group} was cleared in the app; "
                    "its summary sensor is now unavailable "
                    "(never deleted)."
                )
                _LOGGER.warning("watchdog: %s", message)
                if self._notify is not None:
                    await self._notify(message)

    def _find_group(self, number: int) -> SlotGroup | None:
        """The current decoded group by number, from the last serveable data."""
        data = self._coordinator.serveable_data
        if not data:
            return None
        groups: list[SlotGroup] | None = data.get(DATA_KEY_TOU_SLOTS)
        if groups is None:
            return None
        for group in groups:
            if group.number == number:
                return group
        return None