"""The GoodWe EHA G20 local integration.

Local-only: speaks Modbus TCP (FC03 decimal addresses) directly to the
GoodWe dongle. No cloud, no SEMS API. See docs/adr/ for design decisions,
docs/registers.md for the register map, and GLOSSARY.md for domain
language.

Three-tier polling (tickets #2, #4 and #5, configurable via the options
flow):
- fast tier (~2 s default): second-scale-changing power-flow values —
  battery power/current/mode, PV power, inverter power, grid exchange;
- slow tier (~10 s default): state of charge (SOC), inverter work mode,
  the 44 ticket #4 telemetry entities (PV strings + MPPT powers,
  per-phase V/I/freq/power, load powers raw-only, meter energy/power/V/I,
  BMS SOH + raw-only detail), and the ticket #5 read-only config/status
  sensors;
- diagnostic tier (ticket #5, slow cadence): the 35 undocumented-region
  addresses that moved during the 2026-12-21 multi-sample scan, exposed
  as DIAGNOSTIC-category entities that are disabled by default.

All tiers share ONE Modbus TCP client (single connection to the dongle;
the client serializes reads). Fail-safe per tier: 3 consecutive read
failures make that tier's entities unavailable and back off; only
transport errors close the shared socket. Stale values are never served
as fresh. The diagnostic tier's failure budget is isolated from the
slow tier so undocumented-region drift never blanks core telemetry.

Read-only by default: no writable entities, no writes to the device. The
opt-in control surface (ticket #15, ``enable_control`` via the reconfigure
flow, default false) spawns the guarded write path, the slot-table poll
hook, the discovery watchdog and — ticket #17 — the TOU lever switches +
the ``set_tou_group`` service only when explicitly enabled; v0.1.0's
shipped promise stays true until the user opts in.
"""

from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_ENABLE_CONTROL,
    CONF_FAST_SCAN_INTERVAL,
    CONF_HOST,
    CONF_PORT,
    CONF_SLOW_SCAN_INTERVAL,
    CONF_UNIT_ID,
    DOMAIN,
    FAST_SCAN_INTERVAL,
    SERVICE_SET_TOU_GROUP,
    SLOW_SCAN_INTERVAL,
    TOU_GROUPS_TOTAL,
    TOU_SLOT_REGISTERS,
    TOU_SLOT_TABLE_ADDRESS,
    TOU_TYPE_BYTE_OFFSET,
)
from .control import ControlWriteError, ControlWritePath, SlotTablePoller
from .watchdog import TouWatchdogBridge
from .coordinator import (
    DATA_KEY_TOU_SLOTS,
    GoodWeDiagnosticCoordinator,
    GoodWeEhaConfigEntry,
    GoodWeEhaRuntimeData,
    GoodWeFastCoordinator,
    GoodWeSlowCoordinator,
)
from .modbus import GoodWeModbusClient, GoodWeModbusError

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]


def _platforms_for(entry: GoodWeEhaConfigEntry) -> list[Platform]:
    """The platforms this entry loads: sensor always, switch under opt-in.

    Ticket #17: the lever-switch platform is the write surface, so it
    is forwarded only when ``enable_control`` is true — with control
    off the entry keeps the v0.1.0 read-only promise (zero switch
    entities, zero write function codes).
    """
    platforms = list(PLATFORMS)
    if _control_enabled(entry):
        platforms.append(Platform.SWITCH)
    return platforms


def _control_enabled(entry: GoodWeEhaConfigEntry) -> bool:
    """True when the entry opted into the control surface (default false)."""
    return bool(entry.data.get(CONF_ENABLE_CONTROL, False))


def _make_tou_notify(hass: HomeAssistant):
    """Persistent-notification sink for the #16 watchdog (ticket #16).

    A stable notification id keeps the tray tidy: a second cleared-group
    notification replaces the first (the event bus carries full history
    for automation consumers).
    """

    async def _notify(message: str) -> None:
        persistent_notification.async_create(
            hass,
            message,
            title="GoodWe EHA G20",
            notification_id="goodwe_eha_tou_group_cleared",
        )

    return _notify


def _make_control_notify(hass: HomeAssistant):
    """Persistent-notification sink for control write-path errors (#17).

    A stable notification id keeps the tray tidy: every control write
    rejection/failure (whitelist, cooldown, budget, verify mismatch,
    wire failure) replaces the previous one. The switches and the
    ``set_tou_group`` service never notify twice for one event — the
    write path owns the notification.
    """

    async def _notify(message: str) -> None:
        persistent_notification.async_create(
            hass,
            message,
            title="GoodWe EHA G20",
            notification_id="goodwe_eha_control_write",
        )

    return _notify


#: Schema for ``goodwe_eha.set_tou_group`` (ticket #17). The group range
#: spans the full 8-group layout; an unconfigured group is rejected at
#: runtime with a notification (not a schema error) — the schema only
#: enforces the layout bounds.
_SET_TOU_GROUP_SCHEMA = vol.Schema(
    {
        vol.Required("group"): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=TOU_GROUPS_TOTAL)
        ),
        vol.Required("enabled"): cv.boolean,
    }
)


def _loaded_entry(hass: HomeAssistant) -> GoodWeEhaConfigEntry | None:
    """The first LOADED entry of this domain (one-dongle reality)."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if (
            entry.state is ConfigEntryState.LOADED
            and entry.runtime_data is not None
        ):
            return entry
    return None


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the domain: register ``set_tou_group`` (ticket #17).

    The service is the automation-facing lever API. It never bypasses
    #15's guarded write path: whitelist, per-register cooldown, daily
    budget and write-then-verify all apply, and every rejection or
    failure surfaces via log + persistent notification (the write
    path's notify sink). Success feedback is the switch state (the
    read-back) — HA services return no value.
    """
    del config
    notify_control = _make_control_notify(hass)

    async def _handle_set_tou_group(call: ServiceCall) -> None:
        group_number: int = call.data["group"]
        enabled: bool = call.data["enabled"]
        entry = _loaded_entry(hass)
        if entry is None:
            _LOGGER.warning("set_tou_group: no loaded entry; not writing")
            await notify_control(
                "set_tou_group: no loaded GoodWe EHA entry; no write attempted."
            )
            return
        runtime = entry.runtime_data
        control = runtime.control
        if control is None:
            _LOGGER.warning(
                "set_tou_group: control disabled; group %d untouched",
                group_number,
            )
            await notify_control(
                "set_tou_group: control is not enabled for this entry "
                "(enable_control option); no write attempted."
            )
            return
        data = runtime.slow.serveable_data
        groups = (data or {}).get(DATA_KEY_TOU_SLOTS) or ()
        group = next((g for g in groups if g.number == group_number), None)
        if group is None or not group.configured:
            _LOGGER.warning(
                "set_tou_group: group %d not configured; untouched",
                group_number,
            )
            await notify_control(
                f"set_tou_group: TOU group {group_number} is not configured; "
                "no write attempted."
            )
            return
        address = (
            TOU_SLOT_TABLE_ADDRESS
            + (group_number - 1) * TOU_SLOT_REGISTERS
            + TOU_TYPE_BYTE_OFFSET
        )
        word = group.on_word if enabled else group.off_word
        try:
            verified = await control.write(address, word)
        except ControlWriteError:
            # The write path already notified with the specific reason
            # (whitelist / cooldown / budget / verify mismatch).
            return
        except GoodWeModbusError as err:
            # Both wire attempts failed; the path already notified.
            _LOGGER.warning("set_tou_group: wire failure: %s", err)
            return
        _LOGGER.info(
            "set_tou_group: group %d %s (0x%04X) verified",
            group_number,
            "armed" if enabled else "disarmed",
            verified,
        )

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_TOU_GROUP,
        _handle_set_tou_group,
        schema=_SET_TOU_GROUP_SCHEMA,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: GoodWeEhaConfigEntry) -> bool:
    """Set up GoodWe EHA G20 from a config entry."""
    fast_interval = entry.options.get(CONF_FAST_SCAN_INTERVAL, FAST_SCAN_INTERVAL)
    slow_interval = entry.options.get(CONF_SLOW_SCAN_INTERVAL, SLOW_SCAN_INTERVAL)
    client = GoodWeModbusClient(
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data[CONF_UNIT_ID],
    )
    # Control surface (ticket #15): spawned only under the opt-in. The
    # write path and the slot-table poll hook are library-level; the
    # entities that consume them (#16 readback/watchdog, #17 levers)
    # attach through the same runtime data.
    control: ControlWritePath | None = None
    slot_poller: SlotTablePoller | None = None
    tou_bridge: TouWatchdogBridge | None = None
    slow = GoodWeSlowCoordinator(
        hass,
        client,
        config_entry=entry,
        scan_interval=slow_interval,
        owns_client=False,
    )
    if _control_enabled(entry):
        control = ControlWritePath(client, notify=_make_control_notify(hass))
        slot_poller = SlotTablePoller(client)
        # Ticket #16: the discovery watchdog rides the SLOW TIER (the
        # existing poller) rather than #15's 60 s/12-register hook — see
        # the split note in watchdog.py. The summary sensors are
        # unconditional read-back (sensor.py); the gated part is the
        # event + notification dispatch wired here.
        tou_bridge = TouWatchdogBridge(
            hass, slow, notify=_make_tou_notify(hass)
        )
    runtime = GoodWeEhaRuntimeData(
        client=client,
        fast=GoodWeFastCoordinator(
            hass,
            client,
            config_entry=entry,
            scan_interval=fast_interval,
            owns_client=False,
        ),
        slow=slow,
        diagnostic=GoodWeDiagnosticCoordinator(
            hass,
            client,
            config_entry=entry,
            scan_interval=slow_interval,
            owns_client=False,
        ),
        control=control,
        slot_poller=slot_poller,
        tou_bridge=tou_bridge,
    )
    entry.runtime_data = runtime

    try:
        # The fast tier's first refresh doubles as the connectivity check;
        # on failure HA retries the entry with backoff (ConfigEntryNotReady).
        await runtime.fast.async_config_entry_first_refresh()
    except ConfigEntryNotReady as err:
        await runtime.async_shutdown()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
        ) from err
    except BaseException:
        await runtime.async_shutdown()
        raise

    try:
        # The slow tier must not gate entry setup: if only its registers
        # fail (e.g. EXC2 on one address), the fast power flow still works
        # and HA will keep polling the slow tier on its own schedule.
        await runtime.slow.async_config_entry_first_refresh()
    except ConfigEntryNotReady:
        _LOGGER.warning(
            "slow-tier first refresh failed; entities will populate on the "
            "next slow poll"
        )
    except Exception:
        _LOGGER.warning("slow-tier first refresh failed unexpectedly", exc_info=True)
    except BaseException:
        await runtime.async_shutdown()
        raise

    try:
        # Same for the diagnostic tier (ticket #5): undocumented-region
        # reads never gate setup — its entities are disabled by default
        # and populate on the next poll.
        await runtime.diagnostic.async_config_entry_first_refresh()
    except ConfigEntryNotReady:
        _LOGGER.warning(
            "diagnostic-tier first refresh failed; entities will populate "
            "on the next poll"
        )
    except Exception:
        _LOGGER.warning(
            "diagnostic-tier first refresh failed unexpectedly", exc_info=True
        )
    except BaseException:
        await runtime.async_shutdown()
        raise

    if slot_poller is not None:
        # Slot-table readback hook (ticket #15) runs only under the
        # opt-in; #16's watchdog rides the slow tier instead (split note
        # in watchdog.py) and starts below.
        slot_poller.async_start()
    if tou_bridge is not None:
        # Ticket #16: subscribe before platform setup so the baseline
        # seeds from the first-refresh data (no event burst for slots
        # that were already configured).
        tou_bridge.async_start()

    try:
        await hass.config_entries.async_forward_entry_setups(
            entry, _platforms_for(entry)
        )
    except BaseException:
        await runtime.async_shutdown()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GoodWeEhaConfigEntry) -> bool:
    """Unload a config entry: stop both tiers and close the transport."""
    unload_ok = await hass.config_entries.async_unload_platforms(
        entry, _platforms_for(entry)
    )
    if unload_ok:
        await entry.runtime_data.async_shutdown()
    return unload_ok