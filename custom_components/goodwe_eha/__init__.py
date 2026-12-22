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
flow, default false) spawns the guarded write path and the slot-table
poll hook only when explicitly enabled — v0.1.0's shipped promise stays
true until the user opts in.
"""

from __future__ import annotations

import logging

from homeassistant.const import Platform
from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import (
    CONF_ENABLE_CONTROL,
    CONF_FAST_SCAN_INTERVAL,
    CONF_HOST,
    CONF_PORT,
    CONF_SLOW_SCAN_INTERVAL,
    CONF_UNIT_ID,
    DOMAIN,
    FAST_SCAN_INTERVAL,
    SLOW_SCAN_INTERVAL,
)
from .control import ControlWritePath, SlotTablePoller
from .watchdog import TouWatchdogBridge
from .coordinator import (
    GoodWeDiagnosticCoordinator,
    GoodWeEhaConfigEntry,
    GoodWeEhaRuntimeData,
    GoodWeFastCoordinator,
    GoodWeSlowCoordinator,
)
from .modbus import GoodWeModbusClient

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]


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
        control = ControlWritePath(client)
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
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await runtime.async_shutdown()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GoodWeEhaConfigEntry) -> bool:
    """Unload a config entry: stop both tiers and close the transport."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.async_shutdown()
    return unload_ok