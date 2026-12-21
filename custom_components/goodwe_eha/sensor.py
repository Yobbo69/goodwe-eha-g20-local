"""Sensor platform: three devices carrying the ticket #2 tier entities.

Entity-naming / device-assignment conventions established here (ticket #2,
amended 2026-12-21) — the rest of the build follows them:

* Devices are assigned by physical role: **Battery**, **Inverter**,
  **Meter**. Device identifiers are ``(DOMAIN, "{entry_id}_{role}")``.
* Entity unique ids are ``"{entry_id}-{role}-{key}"`` (e.g.
  ``{entry_id}-battery-power``); with ``_attr_has_entity_name = True`` the
  friendly name comes from the translation key, so entity ids read
  ``sensor.{device}_{key}`` (e.g. ``sensor.battery_power``).
* The ticket-#1 SOC entity keeps its identity (unique id
  ``{entry_id}-battery-soc``, entity id ``sensor.battery_state_of_charge``)
  across the re-tier to slow — the entity stays, only its coordinator
  changes. No duplicate SOC entity is ever created.
* Enum sensors (battery mode, work mode) expose the decoded **label
  string** as state (not an ENUM device class): the decode layer's
  unknown-code fallback stays visible instead of tripping HA's strict
  options validation.
* Sign conventions are documented in entity descriptions: battery power
  negative = charge; grid-exchange sign is flagged PENDING cross-check
  against the SEMS app (ticket #2).

Availability follows each entity's own tier coordinator: after 3
consecutive read failures on that tier the entity goes unavailable and
the last value is no longer served (never stale-as-fresh).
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
from .coordinator import (
    DATA_KEY_BATTERY_CURRENT,
    DATA_KEY_BATTERY_MODE,
    DATA_KEY_BATTERY_POWER,
    DATA_KEY_GRID_EXCHANGE,
    DATA_KEY_INVERTER_POWER,
    DATA_KEY_PV_POWER,
    DATA_KEY_SOC,
    DATA_KEY_WORK_MODE,
    GoodWeEhaConfigEntry,
    GoodWeEhaRuntimeData,
    GoodWeSlowCoordinator,
    GoodWeTierCoordinator,
)

# Device models per ADR-0002 / field hardware.
BATTERY_MODEL = "GW9.0-BAT-D-G20"
INVERTER_MODEL = "GW9.999K-EHA-G20"


def _device_info(entry: GoodWeEhaConfigEntry, role: str, model: str | None = None):
    """DeviceInfo for one role device, per the naming conventions above."""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry.entry_id}_{role}")},
        name=role.capitalize(),
        manufacturer="GoodWe",
        model=model,
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GoodWeEhaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the GoodWe EHA sensors from a config entry."""
    del hass
    runtime: GoodWeEhaRuntimeData = entry.runtime_data
    async_add_entities(
        [
            # Battery device — fast tier.
            BatteryPowerSensor(runtime.fast, entry),
            BatteryCurrentSensor(runtime.fast, entry),
            BatteryModeSensor(runtime.fast, entry),
            # Battery device — slow tier (re-tiered from fast, ticket #2).
            BatterySocSensor(runtime.slow, entry),
            # Inverter device — fast tier.
            PvPowerSensor(runtime.fast, entry),
            InverterPowerSensor(runtime.fast, entry),
            # Inverter device — slow tier.
            WorkModeSensor(runtime.slow, entry),
            # Meter device — fast tier.
            GridExchangeSensor(runtime.fast, entry),
        ]
    )


class _TierSensor(CoordinatorEntity[GoodWeTierCoordinator], SensorEntity):
    """Base: availability + fresh-value guard bound to one tier."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: GoodWeTierCoordinator,
        entry: GoodWeEhaConfigEntry,
        role: str,
        key: str,
    ) -> None:
        """Bind to the tier coordinator; unique id per the convention."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}-{role}-{key}"
        self._device_key = f"{entry.entry_id}_{role}"

    @property
    def available(self) -> bool:
        """False once this tier has spent its failure budget."""
        return self.coordinator.is_available

    @property
    def data_key(self) -> str:
        """Coordinator data key this entity serves."""
        raise NotImplementedError

    @property
    def native_value(self):
        """Fresh value from this tier, or None — stale is never served."""
        data = self.coordinator.serveable_data
        if data is None:
            return None
        return data[self.data_key]


class BatteryPowerSensor(_TierSensor):
    """Battery power (35182, int32 W). Negative = charge (documented)."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "W"
    _attr_translation_key = "battery_power"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "battery", "power")
        self._attr_device_info = _device_info(entry, "battery", BATTERY_MODEL)

    @property
    def data_key(self) -> str:
        return DATA_KEY_BATTERY_POWER


class BatteryCurrentSensor(_TierSensor):
    """Battery current (35181, int16 x0.1 A). Negative = charge."""

    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "A"
    _attr_suggested_display_precision = 1
    _attr_translation_key = "battery_current"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "battery", "current")
        self._attr_device_info = _device_info(entry, "battery", BATTERY_MODEL)

    @property
    def data_key(self) -> str:
        return DATA_KEY_BATTERY_CURRENT


class BatteryModeSensor(_TierSensor):
    """Battery mode (35184): label string — none/standby/discharging/charging."""

    _attr_state_class = None
    _attr_translation_key = "battery_mode"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "battery", "mode")
        self._attr_device_info = _device_info(entry, "battery", BATTERY_MODEL)

    @property
    def data_key(self) -> str:
        return DATA_KEY_BATTERY_MODE


class BatterySocSensor(_TierSensor):
    """State of charge (37007, plain integer percent).

    Re-tiered fast -> slow by the ticket #2 amendment: the entity keeps
    its ticket-#1 identity (unique id, entity id); only the coordinator
    (and thus the update cadence) changes.
    """

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "%"
    _attr_translation_key = "battery_soc"

    def __init__(self, coordinator: GoodWeSlowCoordinator, entry) -> None:
        super().__init__(coordinator, entry, "battery", "soc")
        self._attr_device_info = _device_info(entry, "battery", BATTERY_MODEL)

    @property
    def data_key(self) -> str:
        return DATA_KEY_SOC


class PvPowerSensor(_TierSensor):
    """PV total power (35301, uint32 W)."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "W"
    _attr_translation_key = "inverter_pv_power"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "inverter", "pv_power")
        self._attr_device_info = _device_info(entry, "inverter", INVERTER_MODEL)

    @property
    def data_key(self) -> str:
        return DATA_KEY_PV_POWER


class InverterPowerSensor(_TierSensor):
    """Total inverter active power (35137, int32 W)."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "W"
    _attr_translation_key = "inverter_power"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "inverter", "power")
        self._attr_device_info = _device_info(entry, "inverter", INVERTER_MODEL)

    @property
    def data_key(self) -> str:
        return DATA_KEY_INVERTER_POWER


class WorkModeSensor(_TierSensor):
    """Inverter work mode (35187): label string per the confirmed map
    (0 wait, 1 on-grid, 2 off-grid, 3 fault, 4 flash, 5 self-check)."""

    _attr_translation_key = "inverter_work_mode"

    def __init__(self, coordinator: GoodWeSlowCoordinator, entry) -> None:
        super().__init__(coordinator, entry, "inverter", "work_mode")
        self._attr_device_info = _device_info(entry, "inverter", INVERTER_MODEL)

    @property
    def data_key(self) -> str:
        return DATA_KEY_WORK_MODE


class GridExchangeSensor(_TierSensor):
    """Grid exchange power (35139, int32 W).

    Sign convention PENDING cross-check against the SEMS app (ticket #2):
    the official map calls this "Total on-grid active power"; whether
    positive means import or export on this installation is not yet
    field-confirmed. Flagged in the entity description until then.
    """

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "W"
    _attr_translation_key = "meter_grid_exchange"

    def __init__(self, coordinator, entry) -> None:
        super().__init__(coordinator, entry, "meter", "grid_exchange")
        self._attr_device_info = _device_info(entry, "meter")

    @property
    def data_key(self) -> str:
        return DATA_KEY_GRID_EXCHANGE