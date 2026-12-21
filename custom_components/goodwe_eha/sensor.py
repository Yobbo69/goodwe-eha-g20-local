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

Ticket #4 (2026-12-21) extends the slow tier with 44 telemetry
entities (PV strings + MPPT powers, per-phase V/I/freq/power, rated
power and load powers, meter energy/power/V/I, BMS SOH + raw detail).
They are declared as a spec table (`_SensorSpec` / `_SLOW_TIER_SPECS`)
below instead of per-entity classes; raw-only registers carry no
device class and no unit, and their descriptions document the
unresolved scale (GLOSSARY: raw-only register rule).
"""

from __future__ import annotations

from dataclasses import dataclass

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
    DATA_KEY_BMS_MAX_CHARGE_CURRENT_RAW,
    DATA_KEY_BMS_MAX_DISCHARGE_CURRENT_RAW,
    DATA_KEY_BMS_POWER_RAW,
    DATA_KEY_BMS_RATED_CAPACITY_RAW,
    DATA_KEY_BMS_SOH,
    DATA_KEY_GRID_EXCHANGE,
    DATA_KEY_INVERTER_POWER,
    DATA_KEY_LOAD_BACKUP_RAW,
    DATA_KEY_LOAD_TOTAL_RAW,
    DATA_KEY_METER_ENERGY_BUY,
    DATA_KEY_METER_ENERGY_SELL,
    DATA_KEY_METER_POWER_R,
    DATA_KEY_METER_POWER_S,
    DATA_KEY_METER_POWER_T,
    DATA_KEY_METER_POWER_TOTAL,
    DATA_KEY_METER_CURRENT_R,
    DATA_KEY_METER_CURRENT_S,
    DATA_KEY_METER_CURRENT_T,
    DATA_KEY_METER_VOLTAGE_R,
    DATA_KEY_METER_VOLTAGE_S,
    DATA_KEY_METER_VOLTAGE_T,
    DATA_KEY_MPPT1_POWER,
    DATA_KEY_MPPT2_POWER,
    DATA_KEY_MPPT3_POWER,
    DATA_KEY_MPPT4_POWER,
    DATA_KEY_PER_PHASE_CURRENT_R,
    DATA_KEY_PER_PHASE_CURRENT_S,
    DATA_KEY_PER_PHASE_CURRENT_T,
    DATA_KEY_PER_PHASE_FREQUENCY_R,
    DATA_KEY_PER_PHASE_FREQUENCY_S,
    DATA_KEY_PER_PHASE_FREQUENCY_T,
    DATA_KEY_PER_PHASE_POWER_R,
    DATA_KEY_PER_PHASE_POWER_S,
    DATA_KEY_PER_PHASE_POWER_T,
    DATA_KEY_PER_PHASE_VOLTAGE_R,
    DATA_KEY_PER_PHASE_VOLTAGE_S,
    DATA_KEY_PER_PHASE_VOLTAGE_T,
    DATA_KEY_PV1_CURRENT,
    DATA_KEY_PV1_VOLTAGE,
    DATA_KEY_PV2_CURRENT,
    DATA_KEY_PV2_VOLTAGE,
    DATA_KEY_PV3_CURRENT,
    DATA_KEY_PV3_VOLTAGE,
    DATA_KEY_PV4_CURRENT,
    DATA_KEY_PV4_VOLTAGE,
    DATA_KEY_PV_POWER,
    DATA_KEY_RATED_POWER_RAW,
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
            # Ticket #4 slow-tier telemetry (PV strings, per-phase,
            # loads, meter detail, BMS detail) — spec-driven table.
            *(_SpecSensor(runtime.slow, entry, spec)
              for spec in _SLOW_TIER_SPECS),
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


# ---------------------------------------------------------------------------
# Ticket #4: slow-tier telemetry entities.
#
# 44 new entities share one shape (role device + translation key + data
# key + numeric attributes), so they are declared as a spec table and
# instantiated through _SpecSensor instead of 44 near-identical
# classes. Raw-only entities (GLOSSARY) carry NO device class and NO
# unit — plain integers whose descriptions document the unresolved
# scale/convention.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _SensorSpec:
    """Static shape of one ticket #4 sensor entity."""

    role: str
    key: str
    translation_key: str
    data_key: str
    device_class: SensorDeviceClass | None = None
    unit: str | None = None
    precision: int | None = None
    state_class: SensorStateClass | None = SensorStateClass.MEASUREMENT


_ROLE_MODELS = {"battery": BATTERY_MODEL, "inverter": INVERTER_MODEL}


class _SpecSensor(_TierSensor):
    """One entity built from a _SensorSpec (ticket #4 entity table)."""

    def __init__(
        self, coordinator: GoodWeTierCoordinator, entry, spec: _SensorSpec
    ) -> None:
        super().__init__(coordinator, entry, spec.role, spec.key)
        self._spec = spec
        self._attr_translation_key = spec.translation_key
        self._attr_device_class = spec.device_class
        self._attr_native_unit_of_measurement = spec.unit
        self._attr_suggested_display_precision = spec.precision
        self._attr_state_class = spec.state_class
        self._attr_device_info = _device_info(
            entry, spec.role, _ROLE_MODELS.get(spec.role)
        )

    @property
    def data_key(self) -> str:
        return self._spec.data_key


def _pv_string_specs(string_no: int) -> list[_SensorSpec]:
    """PV string V/I specs for one MPPT input (x0.1 V/A, verified)."""
    voltage_key, current_key = {
        1: (DATA_KEY_PV1_VOLTAGE, DATA_KEY_PV1_CURRENT),
        2: (DATA_KEY_PV2_VOLTAGE, DATA_KEY_PV2_CURRENT),
        3: (DATA_KEY_PV3_VOLTAGE, DATA_KEY_PV3_CURRENT),
        4: (DATA_KEY_PV4_VOLTAGE, DATA_KEY_PV4_CURRENT),
    }[string_no]
    return [
        _SensorSpec(
            "inverter",
            f"pv{string_no}_voltage",
            f"inverter_pv{string_no}_voltage",
            voltage_key,
            device_class=SensorDeviceClass.VOLTAGE,
            unit="V",
            precision=1,
        ),
        _SensorSpec(
            "inverter",
            f"pv{string_no}_current",
            f"inverter_pv{string_no}_current",
            current_key,
            device_class=SensorDeviceClass.CURRENT,
            unit="A",
            precision=1,
        ),
    ]


def _phase_specs(phase: str) -> list[_SensorSpec]:
    """Per-phase V/I/freq/power specs for one phase letter ('r'/'s'/'t').

    This installation is single-phase: R carries the real values, S/T
    read 0 — the entities exist for all phases and stay 0.
    """
    voltage_key, current_key, frequency_key, power_key = {
        "r": (
            DATA_KEY_PER_PHASE_VOLTAGE_R,
            DATA_KEY_PER_PHASE_CURRENT_R,
            DATA_KEY_PER_PHASE_FREQUENCY_R,
            DATA_KEY_PER_PHASE_POWER_R,
        ),
        "s": (
            DATA_KEY_PER_PHASE_VOLTAGE_S,
            DATA_KEY_PER_PHASE_CURRENT_S,
            DATA_KEY_PER_PHASE_FREQUENCY_S,
            DATA_KEY_PER_PHASE_POWER_S,
        ),
        "t": (
            DATA_KEY_PER_PHASE_VOLTAGE_T,
            DATA_KEY_PER_PHASE_CURRENT_T,
            DATA_KEY_PER_PHASE_FREQUENCY_T,
            DATA_KEY_PER_PHASE_POWER_T,
        ),
    }[phase]
    return [
        _SensorSpec(
            "inverter",
            f"phase_{phase}_voltage",
            f"inverter_phase_{phase}_voltage",
            voltage_key,
            device_class=SensorDeviceClass.VOLTAGE,
            unit="V",
            precision=1,
        ),
        _SensorSpec(
            "inverter",
            f"phase_{phase}_current",
            f"inverter_phase_{phase}_current",
            current_key,
            device_class=SensorDeviceClass.CURRENT,
            unit="A",
            precision=1,
        ),
        _SensorSpec(
            "inverter",
            f"phase_{phase}_frequency",
            f"inverter_phase_{phase}_frequency",
            frequency_key,
            device_class=SensorDeviceClass.FREQUENCY,
            unit="Hz",
            precision=2,
        ),
        _SensorSpec(
            "inverter",
            f"phase_{phase}_power",
            f"inverter_phase_{phase}_power",
            power_key,
            device_class=SensorDeviceClass.POWER,
            unit="W",
        ),
    ]


def _meter_power_specs() -> list[_SensorSpec]:
    """Meter per-phase + total active power specs (int32 W)."""
    return [
        _SensorSpec(
            "meter",
            f"power_{phase}",
            f"meter_power_{phase}",
            data_key,
            device_class=SensorDeviceClass.POWER,
            unit="W",
        )
        for phase, data_key in (
            ("r", DATA_KEY_METER_POWER_R),
            ("s", DATA_KEY_METER_POWER_S),
            ("t", DATA_KEY_METER_POWER_T),
            ("total", DATA_KEY_METER_POWER_TOTAL),
        )
    ]


def _meter_vi_specs() -> list[_SensorSpec]:
    """Meter per-phase voltage/current specs (x0.1, verified)."""
    specs = []
    for kind, dc, unit, data_keys in (
        (
            "voltage",
            SensorDeviceClass.VOLTAGE,
            "V",
            (
                DATA_KEY_METER_VOLTAGE_R,
                DATA_KEY_METER_VOLTAGE_S,
                DATA_KEY_METER_VOLTAGE_T,
            ),
        ),
        (
            "current",
            SensorDeviceClass.CURRENT,
            "A",
            (
                DATA_KEY_METER_CURRENT_R,
                DATA_KEY_METER_CURRENT_S,
                DATA_KEY_METER_CURRENT_T,
            ),
        ),
    ):
        for phase, data_key in zip(("r", "s", "t"), data_keys):
            specs.append(
                _SensorSpec(
                    "meter",
                    f"{kind}_{phase}",
                    f"meter_{kind}_{phase}",
                    data_key,
                    device_class=dc,
                    unit=unit,
                    precision=1,
                )
            )
    return specs


# Raw-only spec helper: no device class, no unit, no state class —
# plain integers per the GLOSSARY raw-only register rule.
def _raw_spec(role: str, key: str, translation_key: str, data_key: str):
    return _SensorSpec(
        role, key, translation_key, data_key, state_class=None
    )


def _mppt_power_specs() -> list[_SensorSpec]:
    return [
        _SensorSpec(
            "inverter",
            f"mppt{n}_power",
            f"inverter_mppt{n}_power",
            data_key,
            device_class=SensorDeviceClass.POWER,
            unit="W",
        )
        for n, data_key in (
            (1, DATA_KEY_MPPT1_POWER),
            (2, DATA_KEY_MPPT2_POWER),
            (3, DATA_KEY_MPPT3_POWER),
            (4, DATA_KEY_MPPT4_POWER),
        )
    ]


_SLOW_TIER_SPECS: list[_SensorSpec] = (
    # Inverter device — rated power (RAW-ONLY).
    [
        _raw_spec(
            "inverter",
            "rated_power_raw",
            "inverter_rated_power_raw",
            DATA_KEY_RATED_POWER_RAW,
        )
    ]
    # Inverter device — PV strings + MPPT powers.
    + [
        spec
        for n in (1, 2, 3, 4)
        for spec in _pv_string_specs(n)
    ]
    + _mppt_power_specs()
    # Inverter device — per-phase V/I/freq/power (all phases; S/T stay 0).
    + [spec for ph in ("r", "s", "t") for spec in _phase_specs(ph)]
    # Inverter device — load powers (RAW-ONLY).
    + [
        _raw_spec(
            "inverter",
            "load_backup_power_raw",
            "inverter_load_backup_power_raw",
            DATA_KEY_LOAD_BACKUP_RAW,
        ),
        _raw_spec(
            "inverter",
            "load_total_power_raw",
            "inverter_load_total_power_raw",
            DATA_KEY_LOAD_TOTAL_RAW,
        ),
    ]
    # Meter device — energy totals (float32) + powers + V/I.
    + [
        _SensorSpec(
            "meter",
            "energy_sell",
            "meter_energy_sell",
            DATA_KEY_METER_ENERGY_SELL,
            device_class=SensorDeviceClass.ENERGY,
            unit="kWh",
            precision=1,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        _SensorSpec(
            "meter",
            "energy_buy",
            "meter_energy_buy",
            DATA_KEY_METER_ENERGY_BUY,
            device_class=SensorDeviceClass.ENERGY,
            unit="kWh",
            precision=1,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
    ]
    + _meter_power_specs()
    + _meter_vi_specs()
    # Battery device — BMS detail.
    + [
        _SensorSpec(
            "battery",
            "soh",
            "battery_state_of_health",
            DATA_KEY_BMS_SOH,
            unit="%",
        ),
        _raw_spec(
            "battery",
            "bms_max_charge_current_raw",
            "battery_bms_max_charge_current_raw",
            DATA_KEY_BMS_MAX_CHARGE_CURRENT_RAW,
        ),
        _raw_spec(
            "battery",
            "bms_max_discharge_current_raw",
            "battery_bms_max_discharge_current_raw",
            DATA_KEY_BMS_MAX_DISCHARGE_CURRENT_RAW,
        ),
        _raw_spec(
            "battery",
            "bms_rated_capacity_raw",
            "battery_bms_rated_capacity_raw",
            DATA_KEY_BMS_RATED_CAPACITY_RAW,
        ),
        _raw_spec(
            "battery",
            "bms_power_raw",
            "battery_bms_power_raw",
            DATA_KEY_BMS_POWER_RAW,
        ),
    ]
)