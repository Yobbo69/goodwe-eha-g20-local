"""Sensor platform: Battery device with a single SOC sensor (fast tier).

Tracer-bullet scope (ticket #1): one entity — state of charge from decimal
address 37007, plain integer percent. No other registers, no writes.
"""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import DATA_KEY_SOC, GoodWeEhaConfigEntry, GoodWeEhaCoordinator

# Battery model per ADR-0002 / field hardware (GoodWe GW9.0-BAT-D-G20).
BATTERY_MODEL = "GW9.0-BAT-D-G20"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GoodWeEhaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the GoodWe EHA sensors from a config entry."""
    del hass
    coordinator = entry.runtime_data
    async_add_entities([BatterySocSensor(coordinator, entry)])


class BatterySocSensor(CoordinatorEntity[GoodWeEhaCoordinator], SensorEntity):
    """State of charge of the battery, plain integer percent.

    Availability follows the coordinator's fail-safe budget: after 3
    consecutive read failures the entity goes unavailable and the last
    value is no longer served (never stale-as-fresh).
    """

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "%"
    _attr_has_entity_name = True
    _attr_translation_key = "battery_soc"

    def __init__(
        self, coordinator: GoodWeEhaCoordinator, entry: GoodWeEhaConfigEntry
    ) -> None:
        """Bind the sensor to the fast-tier coordinator and its entry."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}-battery-soc"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_battery")},
            name="Battery",
            manufacturer="GoodWe",
            model=BATTERY_MODEL,
        )

    @property
    def available(self) -> bool:
        """False once the coordinator has spent its failure budget."""
        return self.coordinator.is_available

    @property
    def native_value(self) -> int | None:
        """Fresh SOC percent, or None — the stale value is never served."""
        data = self.coordinator.serveable_data
        if data is None:
            return None
        return data[DATA_KEY_SOC]
