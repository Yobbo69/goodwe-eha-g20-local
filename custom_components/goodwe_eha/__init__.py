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

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import CONF_HOST, CONF_PORT, CONF_UNIT_ID, DOMAIN
from .coordinator import GoodWeEhaConfigEntry, GoodWeEhaCoordinator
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
    coordinator = GoodWeEhaCoordinator(hass, client, config_entry=entry)
    entry.runtime_data = coordinator

    try:
        # First refresh doubles as the connectivity check; on failure HA
        # retries the entry with backoff (ConfigEntryNotReady).
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady as err:
        await coordinator.async_shutdown()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
        ) from err
    except BaseException:
        await coordinator.async_shutdown()
        raise

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GoodWeEhaConfigEntry) -> bool:
    """Unload a config entry: stop polling and close transport."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.async_shutdown()
    return unload_ok
