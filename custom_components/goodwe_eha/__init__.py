"""The GoodWe EHA G20 local integration.

Local-only: speaks Modbus TCP (FC03 decimal addresses) directly to the
GoodWe dongle. No cloud, no SEMS API. See docs/adr/ for design decisions
and GLOSSARY.md for domain language.

Two-tier polling (ticket #2, amended 2026-12-21):
- fast tier (~2 s): second-scale-changing power-flow values — battery
  power/current/mode, PV power, inverter power, grid exchange;
- slow tier (~10 s, independently configurable): state of charge (SOC)
  and inverter work mode — the mechanism tickets #4/#5 will fill.

Both tiers share ONE Modbus TCP client (single connection to the dongle;
the client serializes reads). Fail-safe per tier: 3 consecutive read
failures make that tier's entities unavailable and reconnect with
backoff; stale values are never served as fresh.

Read-only: no writable entities, no writes to the device.
"""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import CONF_HOST, CONF_PORT, CONF_UNIT_ID, DOMAIN
from .coordinator import (
    GoodWeEhaConfigEntry,
    GoodWeEhaRuntimeData,
    GoodWeFastCoordinator,
    GoodWeSlowCoordinator,
)
from .modbus import GoodWeModbusClient

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[str] = ["sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: GoodWeEhaConfigEntry) -> bool:
    """Set up GoodWe EHA G20 from a config entry."""
    client = GoodWeModbusClient(
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data[CONF_UNIT_ID],
    )
    runtime = GoodWeEhaRuntimeData(
        client=client,
        fast=GoodWeFastCoordinator(hass, client, config_entry=entry),
        slow=GoodWeSlowCoordinator(hass, client, config_entry=entry),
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
    except BaseException:
        _LOGGER.warning("slow-tier first refresh failed unexpectedly", exc_info=True)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GoodWeEhaConfigEntry) -> bool:
    """Unload a config entry: stop both tiers and close the transport."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.async_shutdown()
    return unload_ok