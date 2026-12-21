"""The GoodWe EHA G20 local Modbus integration.

Local-only: speaks Modbus TCP (FC03 decimal addresses) directly to the
GoodWe dongle. No cloud, no SEMS API. See docs/adr/ for design decisions
and GLOSSARY.md for domain language.

Status: scaffold. Polling (fast/slow tiers), device modelling
(Inverter / Battery / Meter), and the sensor platform are not yet
implemented.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN

PLATFORMS: list[str] = []  # TODO: ["sensor"] once the sensor platform lands


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up GoodWe EHA G20 from a config entry."""
    # TODO: create the Modbus client + fast/slow coordinators, then:
    # await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    raise NotImplementedError("scaffold: coordinator + sensor platform pending")


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    return True