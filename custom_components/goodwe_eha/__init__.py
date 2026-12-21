"""The GoodWe EHA G20 local integration.

Local-only: speaks Modbus TCP (FC03 decimal addresses) directly to the
GoodWe dongle. No cloud, no SEMS API. See docs/adr/ for design decisions
and GLOSSARY.md for domain language.

Tracer bullet (ticket #1): fast-tier (~2 s) polling of ONE exact-address
FC03 batch — battery SOC at decimal address 37007 — exposed as a single
sensor on a Battery device. Fail-safe: 3 consecutive read failures make
the sensor unavailable and reconnect with backoff; stale values are never
served as fresh.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import CONF_HOST, CONF_PORT, CONF_UNIT_ID, DOMAIN
from .coordinator import GoodWeEhaCoordinator
from .modbus import GoodWeModbusClient

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[str] = ["sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up GoodWe EHA G20 from a config entry."""
    client = GoodWeModbusClient(
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data[CONF_UNIT_ID],
    )
    coordinator = GoodWeEhaCoordinator(
        hass, client, entry.data[CONF_UNIT_ID], config_entry=entry
    )
    entry.runtime_data = coordinator

    try:
        # First refresh doubles as the connectivity check; on failure HA
        # retries the entry with backoff (ConfigEntryNotReady).
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await coordinator.async_shutdown()
        entry.runtime_data = None
        raise ConfigEntryNotReady(
            f"dongle at {entry.data[CONF_HOST]}:{entry.data[CONF_PORT]} did not answer"
        ) from None

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry: stop polling, cancel reconnect, close transport."""
    unload_ok = True
    for platform in PLATFORMS:
        unload_ok &= await hass.config_entries.async_forward_entry_unload(
            entry, platform
        )
    coordinator: GoodWeEhaCoordinator | None = entry.runtime_data
    if coordinator is not None:
        await coordinator.async_shutdown()
        entry.runtime_data = None
    return unload_ok