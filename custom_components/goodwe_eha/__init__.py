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

Read-only: no writable entities, no writes to the device.
"""

from __future__ import annotations

import logging

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import (
    CONF_FAST_SCAN_INTERVAL,
    CONF_HOST,
    CONF_PORT,
    CONF_SLOW_SCAN_INTERVAL,
    CONF_UNIT_ID,
    DOMAIN,
    FAST_SCAN_INTERVAL,
    SLOW_SCAN_INTERVAL,
)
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


async def async_setup_entry(hass: HomeAssistant, entry: GoodWeEhaConfigEntry) -> bool:
    """Set up GoodWe EHA G20 from a config entry."""
    fast_interval = entry.options.get(CONF_FAST_SCAN_INTERVAL, FAST_SCAN_INTERVAL)
    slow_interval = entry.options.get(CONF_SLOW_SCAN_INTERVAL, SLOW_SCAN_INTERVAL)
    client = GoodWeModbusClient(
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data[CONF_UNIT_ID],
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
        slow=GoodWeSlowCoordinator(
            hass,
            client,
            config_entry=entry,
            scan_interval=slow_interval,
            owns_client=False,
        ),
        diagnostic=GoodWeDiagnosticCoordinator(
            hass,
            client,
            config_entry=entry,
            scan_interval=slow_interval,
            owns_client=False,
        ),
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