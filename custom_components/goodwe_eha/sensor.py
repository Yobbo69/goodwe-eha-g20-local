"""Sensor platform: three role devices carrying fast-, slow- and
diagnostic-tier entities.

Entity-naming / device-assignment conventions (tickets #2, #4 and #5):

* Devices are assigned by physical role: **Inverter**, **Battery**,
  **Meter**. Device identifiers are ``(DOMAIN, "{entry_id}_{role}")``;
  Battery and Meter link ``via_device`` to the Inverter.
* Entity unique ids are ``"{entry_id}-{role}-{key}"`` (e.g.
  ``{entry_id}-battery-power``); with ``_attr_has_entity_name = True`` the
  friendly name comes from the translation key, so entity ids read
  ``sensor.{device}_{key}`` (e.g. ``sensor.battery_power``).
* The ticket-#1 SOC entity keeps its identity (unique id
  ``{entry_id}-battery-soc``, entity id ``sensor.battery_state_of_charge``)
  across the re-tier to slow — no duplicate SOC entity is ever created.
* Enum sensors (battery mode, work mode, ticket #5 config/status enums)
  expose the decoded **label string** as state (not an ENUM device
  class): the decode layer's unknown-code fallback stays visible instead
  of tripping HA's strict options validation.
* All 104 static sensors share a single
  ``GoodWeSensorEntityDescription`` table and ``GoodWeSensorEntity``
  class. Static provenance (register address, ``raw_only`` flag, and
  concise sign/uncertainty/anomaly notes) is exposed in
  ``extra_state_attributes`` and excluded from the recorder via
  ``_unrecorded_attributes``; full documentation lives in
  ``docs/registers.md`` (HA ``strings.json`` disallows entity
  ``description`` keys).
* The ticket #16 TOU group summary sensors (``TouGroupSensor``) are
  the dynamic exception: one per configured group (up to 8), owned by
  ``TouSensorManager``, never deleted — a cleared group's sensor goes
  unavailable, never removed.
* Meter energy totals (36015/36017) withhold ``state_class`` until their
  not-accumulating anomaly and unit are field-confirmed, preventing
  unverified readings from entering long-term statistics or the Energy
  Dashboard. Ticket #5 config/status entities follow the same rule: no
  ``state_class`` on setpoints until field-confirmed as measurements.
* Ticket #5 diagnostic entities (the 35 undocumented-region registers
  that moved during the 2026-12-21 scan) carry
  ``EntityCategory.DIAGNOSTIC`` and are **disabled by default**
  (``entity_registry_enabled_default = False``); their names and note
  attribute mark them undocumented, and they read raw U16 (no scale
  guessed).

Availability follows each entity's own tier coordinator: after 3
consecutive read failures on that tier the entity goes unavailable and
the last value is no longer served (never stale-as-fresh). The
diagnostic tier's budget is isolated from the slow tier, so undocumented-
region drift never blanks config/status or core telemetry.
"""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Callable
from typing import Any, Literal

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    PERCENTAGE,
    UnitOfApparentPower,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfPower,
    UnitOfReactivePower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    AC_APPARENT_POWER_ADDRESS,
    AC_REACTIVE_POWER_ADDRESS,
    BACKUP_LOAD_POWER_ADDRESS,
    BATTERY1_VOLTAGE_ADDRESS,
    BATTERY_ALLOW_WH_BLOCK_ADDRESS,
    BATTERY_CAPACITY_CONFIG_ADDRESS,
    BATTERY_CURRENT_ADDRESS,
    BATTERY_MIN_SOC_CONFIG_ADDRESS,
    BATTERY_MODEL,
    BATTERY_MODE_ADDRESS,
    BATTERY_POWER_ADDRESS,
    BMS_MAX_CHARGE_CURRENT_ADDRESS,
    BMS_MAX_DISCHARGE_CURRENT_ADDRESS,
    BMS_POWER_ADDRESS,
    BMS_RATED_CAPACITY_ADDRESS,
    BMS_SOH_ADDRESS,
    BMS_TEMPERATURE_ADDRESS,
    DIAGNOSTIC_ADDRESSES,
    DIAGNOSTIC_UNDOCUMENTED_NOTE,
    DOMAIN,
    EMS_FALLBACK_MODE_ADDRESS,
    EMS_MODE_A_ADDRESS,
    EMS_MODE_B_ADDRESS,
    EMS_POWER_SET_A_ADDRESS,
    EMS_POWER_SET_B_ADDRESS,
    ENERGY_CHARGE_DAY_ADDRESS,
    ENERGY_CHARGE_TOTAL_ADDRESS,
    ENERGY_DAY_BUY_ADDRESS,
    ENERGY_DAY_SELL_ADDRESS,
    ENERGY_DISCHARGE_DAY_ADDRESS,
    ENERGY_DISCHARGE_TOTAL_ADDRESS,
    ENERGY_LOAD_DAY_ADDRESS,
    ENERGY_LOAD_TOTAL_ADDRESS,
    EXPORT_LIMIT_A_ADDRESS,
    EXPORT_LIMIT_B_ADDRESS,
    EXPORT_LIMIT_ENABLE_A_ADDRESS,
    EXPORT_LIMIT_ENABLE_B_ADDRESS,
    FAST_CHARGE_ENABLE_ADDRESS,
    FAST_CHARGE_STOP_SOC_ADDRESS,
    GRID_EXCHANGE_ADDRESS,
    HOUR_TOTAL_ADDRESS,
    INVERTER_AIR_TEMPERATURE_ADDRESS,
    INVERTER_HEATSINK_TEMPERATURE_ADDRESS,
    INVERTER_MODEL,
    INVERTER_MODULE_TEMPERATURE_ADDRESS,
    INVERTER_POWER_ADDRESS,
    ISO_VALUE_ADDRESS,
    MAX_GRID_CHARGE_POWER_ADDRESS,
    MAX_PV_POWER_ADDRESS,
    METER_CONNECT_STATUS_ADDRESS,
    METER_CURRENT_R_ADDRESS,
    METER_CURRENT_S_ADDRESS,
    METER_CURRENT_T_ADDRESS,
    METER_ENERGY_BUY_ADDRESS,
    METER_ENERGY_SELL_ADDRESS,
    METER_FREQUENCY_ADDRESS,
    METER_POWER_FACTOR_BLOCK_ADDRESS,
    METER_POWER_R_ADDRESS,
    METER_POWER_S_ADDRESS,
    METER_POWER_TOTAL_ADDRESS,
    METER_POWER_T_ADDRESS,
    METER_TOTAL_APPARENT_ADDRESS,
    METER_TOTAL_REACTIVE_ADDRESS,
    METER_VOLTAGE_R_ADDRESS,
    METER_VOLTAGE_S_ADDRESS,
    METER_VOLTAGE_T_ADDRESS,
    MPPT1_POWER_ADDRESS,
    MPPT2_POWER_ADDRESS,
    MPPT3_POWER_ADDRESS,
    MPPT4_POWER_ADDRESS,
    MPPT_CURRENT_BLOCK_ADDRESS,
    PARALLEL_STRONG_CHARGE_ADDRESS,
    PHASE_VAR_BLOCK_ADDRESS,
    PV1_CURRENT_ADDRESS,
    PV1_VOLTAGE_ADDRESS,
    PV2_CURRENT_ADDRESS,
    PV2_VOLTAGE_ADDRESS,
    PV3_CURRENT_ADDRESS,
    PV3_VOLTAGE_ADDRESS,
    PV4_CURRENT_ADDRESS,
    PV4_VOLTAGE_ADDRESS,
    PV_ENERGY_BLOCK_ADDRESS,
    PV_POWER_ADDRESS,
    RATED_POWER_ADDRESS,
    RSSI_ADDRESS,
    R_PHASE_CURRENT_ADDRESS,
    R_PHASE_FREQUENCY_ADDRESS,
    R_PHASE_POWER_ADDRESS,
    R_PHASE_VOLTAGE_ADDRESS,
    SAFETY_COUNTRY_ADDRESS,
    SOC_ADDRESS,
    S_PHASE_CURRENT_ADDRESS,
    S_PHASE_FREQUENCY_ADDRESS,
    S_PHASE_POWER_ADDRESS,
    S_PHASE_VOLTAGE_ADDRESS,
    TOTAL_LOAD_POWER_ADDRESS,
    TOU_MASTER_SWITCH_ADDRESS,
    T_PHASE_CURRENT_ADDRESS,
    T_PHASE_FREQUENCY_ADDRESS,
    T_PHASE_POWER_ADDRESS,
    T_PHASE_VOLTAGE_ADDRESS,
    WARNING_CODE_ADDRESS,
    WORK_MODE_ADDRESS,
    WORK_MODE_SETTING_ADDRESS,
)
from .coordinator import (
    DATA_KEY_AC_APPARENT_POWER,
    DATA_KEY_AC_REACTIVE_POWER,
    DATA_KEY_BATTERY1_VOLTAGE,
    DATA_KEY_BATTERY_CAPACITY_CONFIG_RAW,
    DATA_KEY_BATTERY_CHARGE_ALLOWANCE_RAW,
    DATA_KEY_BATTERY_CHARGE_ENERGY_DAY,
    DATA_KEY_BATTERY_CHARGE_ENERGY_TOTAL,
    DATA_KEY_BATTERY_CURRENT,
    DATA_KEY_BATTERY_DISCHARGE_ALLOWANCE_RAW,
    DATA_KEY_BATTERY_DISCHARGE_ENERGY_DAY,
    DATA_KEY_BATTERY_DISCHARGE_ENERGY_TOTAL,
    DATA_KEY_BATTERY_MIN_SOC_CONFIG,
    DATA_KEY_BATTERY_MODE,
    DATA_KEY_BATTERY_POWER,
    DATA_KEY_BMS_MAX_CHARGE_CURRENT_RAW,
    DATA_KEY_BMS_MAX_DISCHARGE_CURRENT_RAW,
    DATA_KEY_BMS_POWER,
    DATA_KEY_BMS_RATED_CAPACITY_RAW,
    DATA_KEY_BMS_SOH,
    DATA_KEY_BMS_TEMPERATURE_RAW,
    DATA_KEY_EMS_FALLBACK_MODE,
    DATA_KEY_EMS_MODE_A,
    DATA_KEY_EMS_MODE_B,
    DATA_KEY_EMS_POWER_SET_A,
    DATA_KEY_EMS_POWER_SET_B,
    DATA_KEY_ENERGY_DAY_BUY,
    DATA_KEY_ENERGY_DAY_SELL,
    DATA_KEY_EXPORT_LIMIT_A,
    DATA_KEY_EXPORT_LIMIT_B,
    DATA_KEY_EXPORT_LIMIT_ENABLE_A,
    DATA_KEY_EXPORT_LIMIT_ENABLE_B,
    DATA_KEY_FAST_CHARGE_ENABLE,
    DATA_KEY_FAST_CHARGE_STOP_SOC,
    DATA_KEY_GRID_EXCHANGE,
    DATA_KEY_HOUR_TOTAL,
    DATA_KEY_INVERTER_AIR_TEMPERATURE,
    DATA_KEY_INVERTER_APPARENT_POWER_R,
    DATA_KEY_INVERTER_APPARENT_POWER_S,
    DATA_KEY_INVERTER_APPARENT_POWER_T,
    DATA_KEY_INVERTER_HEATSINK_TEMPERATURE,
    DATA_KEY_INVERTER_MODULE_TEMPERATURE,
    DATA_KEY_INVERTER_POWER,
    DATA_KEY_INVERTER_REACTIVE_POWER_R,
    DATA_KEY_INVERTER_REACTIVE_POWER_S,
    DATA_KEY_INVERTER_REACTIVE_POWER_T,
    DATA_KEY_ISO_VALUE_RAW,
    DATA_KEY_LOAD_BACKUP_POWER,
    DATA_KEY_LOAD_ENERGY_DAY,
    DATA_KEY_LOAD_ENERGY_TOTAL,
    DATA_KEY_LOAD_TOTAL_RAW,
    DATA_KEY_MAX_GRID_CHARGE_POWER_RAW,
    DATA_KEY_MAX_PV_POWER,
    DATA_KEY_METER_CONNECT_STATUS,
    DATA_KEY_METER_CURRENT_R,
    DATA_KEY_METER_CURRENT_S,
    DATA_KEY_METER_CURRENT_T,
    DATA_KEY_METER_ENERGY_BUY,
    DATA_KEY_METER_ENERGY_SELL,
    DATA_KEY_METER_FREQUENCY,
    DATA_KEY_METER_POWER_FACTOR_R,
    DATA_KEY_METER_POWER_FACTOR_S,
    DATA_KEY_METER_POWER_FACTOR_T,
    DATA_KEY_METER_POWER_FACTOR_TOTAL,
    DATA_KEY_METER_POWER_R,
    DATA_KEY_METER_POWER_S,
    DATA_KEY_METER_POWER_T,
    DATA_KEY_METER_POWER_TOTAL,
    DATA_KEY_METER_TOTAL_APPARENT_POWER,
    DATA_KEY_METER_TOTAL_REACTIVE_POWER,
    DATA_KEY_METER_VOLTAGE_R,
    DATA_KEY_METER_VOLTAGE_S,
    DATA_KEY_METER_VOLTAGE_T,
    DATA_KEY_MPPT1_CURRENT,
    DATA_KEY_MPPT1_POWER,
    DATA_KEY_MPPT2_CURRENT,
    DATA_KEY_MPPT2_POWER,
    DATA_KEY_MPPT3_CURRENT,
    DATA_KEY_MPPT3_POWER,
    DATA_KEY_MPPT4_CURRENT,
    DATA_KEY_MPPT4_POWER,
    DATA_KEY_PARALLEL_STRONG_CHARGE_RAW,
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
    DATA_KEY_PV_ENERGY_DAY,
    DATA_KEY_PV_ENERGY_TOTAL,
    DATA_KEY_PV_POWER,
    DATA_KEY_RATED_POWER_RAW,
    DATA_KEY_RSSI_RAW,
    DATA_KEY_SAFETY_COUNTRY_RAW,
    DATA_KEY_SOC,
    DATA_KEY_TOU_MASTER_SWITCH,
    DATA_KEY_TOU_SLOTS,
    DATA_KEY_WARNING_CODE_RAW,
    DATA_KEY_WORK_MODE,
    DATA_KEY_WORK_MODE_SETTING,
    GoodWeEhaConfigEntry,
    GoodWeEhaRuntimeData,
    GoodWeTierCoordinator,
    diagnostic_data_key,
)
from .tou import SlotGroup

# Coordinators handle all polling, so no entity-level parallel updates needed.
PARALLEL_UPDATES = 0

# Device models imported from const.py (shared with __init__.py).
_ROLE_MODELS = {"battery": BATTERY_MODEL, "inverter": INVERTER_MODEL}


@dataclass(frozen=True, kw_only=True)
class GoodWeSensorEntityDescription(SensorEntityDescription):
    """Static metadata for one GoodWe EHA G20 sensor entity."""

    tier: Literal["fast", "slow", "diagnostic"]
    role: Literal["battery", "inverter", "meter"]
    data_key: str
    register: int
    raw_only: bool = False
    note: str | None = None


def _device_info(entry: GoodWeEhaConfigEntry, role: str) -> DeviceInfo:
    """DeviceInfo for one role device; Battery/Meter link via Inverter."""
    info = DeviceInfo(
        identifiers={(DOMAIN, f"{entry.entry_id}_{role}")},
        name=role.capitalize(),
        manufacturer="GoodWe",
        model=_ROLE_MODELS.get(role),
    )
    if role != "inverter":
        runtime = getattr(entry, "runtime_data", None)
        inverter_device_id = getattr(runtime, "inverter_device_id", None)
        if inverter_device_id is not None:
            info["via_device_id"] = inverter_device_id
    return info


def _raw_desc(
    role: Literal["battery", "inverter", "meter"],
    key: str,
    translation_key: str,
    data_key: str,
    register: int,
    note: str,
) -> GoodWeSensorEntityDescription:
    """Raw-only sensor description: no device class, unit, or state class."""
    return GoodWeSensorEntityDescription(
        key=key,
        translation_key=translation_key,
        tier="slow",
        role=role,
        data_key=data_key,
        register=register,
        raw_only=True,
        note=note,
    )


def _pv_string_descriptions(string_no: int) -> tuple[GoodWeSensorEntityDescription, ...]:
    """PV string V/I descriptions for one MPPT input (U16 x0.1 V/A)."""
    v_key, i_key, v_reg, i_reg = {
        1: (DATA_KEY_PV1_VOLTAGE, DATA_KEY_PV1_CURRENT, PV1_VOLTAGE_ADDRESS, PV1_CURRENT_ADDRESS),
        2: (DATA_KEY_PV2_VOLTAGE, DATA_KEY_PV2_CURRENT, PV2_VOLTAGE_ADDRESS, PV2_CURRENT_ADDRESS),
        3: (DATA_KEY_PV3_VOLTAGE, DATA_KEY_PV3_CURRENT, PV3_VOLTAGE_ADDRESS, PV3_CURRENT_ADDRESS),
        4: (DATA_KEY_PV4_VOLTAGE, DATA_KEY_PV4_CURRENT, PV4_VOLTAGE_ADDRESS, PV4_CURRENT_ADDRESS),
    }[string_no]
    return (
        GoodWeSensorEntityDescription(
            key=f"pv{string_no}_voltage",
            translation_key=f"inverter_pv{string_no}_voltage",
            tier="slow",
            role="inverter",
            data_key=v_key,
            register=v_reg,
            device_class=SensorDeviceClass.VOLTAGE,
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
            suggested_display_precision=1,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        GoodWeSensorEntityDescription(
            key=f"pv{string_no}_current",
            translation_key=f"inverter_pv{string_no}_current",
            tier="slow",
            role="inverter",
            data_key=i_key,
            register=i_reg,
            device_class=SensorDeviceClass.CURRENT,
            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=1,
            state_class=SensorStateClass.MEASUREMENT,
        ),
    )


def _mppt_power_descriptions() -> tuple[GoodWeSensorEntityDescription, ...]:
    """MPPT input active power descriptions (uint32 W)."""
    return tuple(
        GoodWeSensorEntityDescription(
            key=f"mppt{n}_power",
            translation_key=f"inverter_mppt{n}_power",
            tier="slow",
            role="inverter",
            data_key=data_key,
            register=reg,
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.WATT,
            state_class=SensorStateClass.MEASUREMENT,
        )
        for n, data_key, reg in (
            (1, DATA_KEY_MPPT1_POWER, MPPT1_POWER_ADDRESS),
            (2, DATA_KEY_MPPT2_POWER, MPPT2_POWER_ADDRESS),
            (3, DATA_KEY_MPPT3_POWER, MPPT3_POWER_ADDRESS),
            (4, DATA_KEY_MPPT4_POWER, MPPT4_POWER_ADDRESS),
        )
    )


def _phase_descriptions(phase: str) -> tuple[GoodWeSensorEntityDescription, ...]:
    """Per-phase inverter V/I/freq/power descriptions for 'r'/'s'/'t'."""
    v_key, i_key, f_key, p_key, v_reg, i_reg, f_reg, p_reg = {
        "r": (
            DATA_KEY_PER_PHASE_VOLTAGE_R,
            DATA_KEY_PER_PHASE_CURRENT_R,
            DATA_KEY_PER_PHASE_FREQUENCY_R,
            DATA_KEY_PER_PHASE_POWER_R,
            R_PHASE_VOLTAGE_ADDRESS,
            R_PHASE_CURRENT_ADDRESS,
            R_PHASE_FREQUENCY_ADDRESS,
            R_PHASE_POWER_ADDRESS,
        ),
        "s": (
            DATA_KEY_PER_PHASE_VOLTAGE_S,
            DATA_KEY_PER_PHASE_CURRENT_S,
            DATA_KEY_PER_PHASE_FREQUENCY_S,
            DATA_KEY_PER_PHASE_POWER_S,
            S_PHASE_VOLTAGE_ADDRESS,
            S_PHASE_CURRENT_ADDRESS,
            S_PHASE_FREQUENCY_ADDRESS,
            S_PHASE_POWER_ADDRESS,
        ),
        "t": (
            DATA_KEY_PER_PHASE_VOLTAGE_T,
            DATA_KEY_PER_PHASE_CURRENT_T,
            DATA_KEY_PER_PHASE_FREQUENCY_T,
            DATA_KEY_PER_PHASE_POWER_T,
            T_PHASE_VOLTAGE_ADDRESS,
            T_PHASE_CURRENT_ADDRESS,
            T_PHASE_FREQUENCY_ADDRESS,
            T_PHASE_POWER_ADDRESS,
        ),
    }[phase]
    return (
        GoodWeSensorEntityDescription(
            key=f"phase_{phase}_voltage",
            translation_key=f"inverter_phase_{phase}_voltage",
            tier="slow",
            role="inverter",
            data_key=v_key,
            register=v_reg,
            device_class=SensorDeviceClass.VOLTAGE,
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
            suggested_display_precision=1,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        GoodWeSensorEntityDescription(
            key=f"phase_{phase}_current",
            translation_key=f"inverter_phase_{phase}_current",
            tier="slow",
            role="inverter",
            data_key=i_key,
            register=i_reg,
            device_class=SensorDeviceClass.CURRENT,
            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=1,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        GoodWeSensorEntityDescription(
            key=f"phase_{phase}_frequency",
            translation_key=f"inverter_phase_{phase}_frequency",
            tier="slow",
            role="inverter",
            data_key=f_key,
            register=f_reg,
            device_class=SensorDeviceClass.FREQUENCY,
            native_unit_of_measurement=UnitOfFrequency.HERTZ,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        GoodWeSensorEntityDescription(
            key=f"phase_{phase}_power",
            translation_key=f"inverter_phase_{phase}_power",
            tier="slow",
            role="inverter",
            data_key=p_key,
            register=p_reg,
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.WATT,
            state_class=SensorStateClass.MEASUREMENT,
        ),
    )


def _meter_power_descriptions() -> tuple[GoodWeSensorEntityDescription, ...]:
    """Meter per-phase + total active power descriptions (int32 W)."""
    return tuple(
        GoodWeSensorEntityDescription(
            key=f"power_{phase}",
            translation_key=f"meter_power_{phase}",
            tier="slow",
            role="meter",
            data_key=data_key,
            register=reg,
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.WATT,
            state_class=SensorStateClass.MEASUREMENT,
        )
        for phase, data_key, reg in (
            ("r", DATA_KEY_METER_POWER_R, METER_POWER_R_ADDRESS),
            ("s", DATA_KEY_METER_POWER_S, METER_POWER_S_ADDRESS),
            ("t", DATA_KEY_METER_POWER_T, METER_POWER_T_ADDRESS),
            ("total", DATA_KEY_METER_POWER_TOTAL, METER_POWER_TOTAL_ADDRESS),
        )
    )


def _meter_vi_descriptions() -> tuple[GoodWeSensorEntityDescription, ...]:
    """Meter per-phase voltage/current descriptions (U16 x0.1)."""
    return tuple(
        GoodWeSensorEntityDescription(
            key=f"{kind}_{phase}",
            translation_key=f"meter_{kind}_{phase}",
            tier="slow",
            role="meter",
            data_key=data_key,
            register=reg,
            device_class=device_class,
            native_unit_of_measurement=unit,
            suggested_display_precision=1,
            state_class=SensorStateClass.MEASUREMENT,
        )
        for kind, device_class, unit, entries in (
            (
                "voltage",
                SensorDeviceClass.VOLTAGE,
                UnitOfElectricPotential.VOLT,
                (
                    ("r", DATA_KEY_METER_VOLTAGE_R, METER_VOLTAGE_R_ADDRESS),
                    ("s", DATA_KEY_METER_VOLTAGE_S, METER_VOLTAGE_S_ADDRESS),
                    ("t", DATA_KEY_METER_VOLTAGE_T, METER_VOLTAGE_T_ADDRESS),
                ),
            ),
            (
                "current",
                SensorDeviceClass.CURRENT,
                UnitOfElectricCurrent.AMPERE,
                (
                    ("r", DATA_KEY_METER_CURRENT_R, METER_CURRENT_R_ADDRESS),
                    ("s", DATA_KEY_METER_CURRENT_S, METER_CURRENT_S_ADDRESS),
                    ("t", DATA_KEY_METER_CURRENT_T, METER_CURRENT_T_ADDRESS),
                ),
            ),
        )
        for phase, data_key, reg in entries
    )


def _diagnostic_descriptions() -> tuple[GoodWeSensorEntityDescription, ...]:
    """One diagnostic entity per undocumented register (ticket #5).

    Every entity is DIAGNOSTIC-category and disabled by default: the
    regions are undocumented (no official map entry), the values moved
    during the 2026-12-21 multi-sample scan, and the raw U16 scale is
    unknown — they must never appear in a default dashboard or in
    automations until field-confirmed.
    """
    return tuple(
        GoodWeSensorEntityDescription(
            key=f"diag_{addr}",
            translation_key=f"inverter_diag_{addr}",
            tier="diagnostic",
            role="inverter",
            data_key=diagnostic_data_key(addr),
            register=addr,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            note=DIAGNOSTIC_UNDOCUMENTED_NOTE,
        )
        for addr in DIAGNOSTIC_ADDRESSES
    )


# Ordered with Inverter first so the parent device exists before Battery
# and Meter reference it via `via_device`.
SENSOR_DESCRIPTIONS: tuple[GoodWeSensorEntityDescription, ...] = (
    # --- Inverter device (fast + slow) -----------------------------------
    GoodWeSensorEntityDescription(
        key="pv_power",
        translation_key="inverter_pv_power",
        tier="fast",
        role="inverter",
        data_key=DATA_KEY_PV_POWER,
        register=PV_POWER_ADDRESS,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    # Ticket #34: PV energy counters (35191 E-Total / 35193 E-Day).
    # Official map V1.2 rows 70/71, U32 x0.1 kWh; field-verified
    # 2026-12-23. The day counter resets at midnight per the official
    # spec — not yet field-observed, hence the note attribute.
    GoodWeSensorEntityDescription(
        key="pv_energy_total",
        translation_key="inverter_pv_energy_total",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_PV_ENERGY_TOTAL,
        register=PV_ENERGY_BLOCK_ADDRESS,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
    ),
    GoodWeSensorEntityDescription(
        key="pv_energy_day",
        translation_key="inverter_pv_energy_day",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_PV_ENERGY_DAY,
        register=PV_ENERGY_BLOCK_ADDRESS + 2,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        note=(
            "Daily counter: midnight reset per the official map; "
            "not yet field-observed (probe 2026-12-23)."
        ),
    ),
    # Ticket #39 (T16): load energy counters (35203 total / 35205 day,
    # official map rows 77/78; x0.1 kWh; field probe 2026-12-23). The
    # map excludes backup load from both.
    GoodWeSensorEntityDescription(
        key="load_energy_total",
        translation_key="inverter_load_energy_total",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_LOAD_ENERGY_TOTAL,
        register=ENERGY_LOAD_TOTAL_ADDRESS,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        note="House load since installation; excludes backup load per the official map.",
    ),
    GoodWeSensorEntityDescription(
        key="load_energy_day",
        translation_key="inverter_load_energy_day",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_LOAD_ENERGY_DAY,
        register=ENERGY_LOAD_DAY_ADDRESS,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        note=(
            "Daily counter, excludes backup load: midnight reset per "
            "the official map; not yet field-observed (probe 2026-12-23)."
        ),
    ),
    # Ticket #40 (T17): inverter temperatures (35174..35176, official
    # map rows 55-57; S16 signed x0.1 C; field probe 2026-12-23).
    # 35227 "Heatsink Temperature 2" dropped — illegal data address.
    GoodWeSensorEntityDescription(
        key="air_temperature",
        translation_key="inverter_air_temperature",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_INVERTER_AIR_TEMPERATURE,
        register=INVERTER_AIR_TEMPERATURE_ADDRESS,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        note="Inverter internal air temperature (signed S16 x0.1 C).",
    ),
    GoodWeSensorEntityDescription(
        key="module_temperature",
        translation_key="inverter_module_temperature",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_INVERTER_MODULE_TEMPERATURE,
        register=INVERTER_MODULE_TEMPERATURE_ADDRESS,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        note="Inverter power-module temperature (signed S16 x0.1 C).",
    ),
    GoodWeSensorEntityDescription(
        key="heatsink_temperature",
        translation_key="inverter_heatsink_temperature",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_INVERTER_HEATSINK_TEMPERATURE,
        register=INVERTER_HEATSINK_TEMPERATURE_ADDRESS,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        note="Inverter heat-sink temperature (signed S16 x0.1 C).",
    ),
    # --- Ticket #36 (T15): expanded read-only telemetry ----------------
    # Field-probed 2026-12-23 (read-only, unit 247). Decoded where the
    # probe cross-checked the scale; _raw_desc where it did not.
    GoodWeSensorEntityDescription(
        key="max_pv_power",
        translation_key="inverter_max_pv_power",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_MAX_PV_POWER,
        register=MAX_PV_POWER_ADDRESS,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        note="PV array sizing limit reported by the inverter.",
    ),
    GoodWeSensorEntityDescription(
        key="ac_reactive_power",
        translation_key="inverter_ac_reactive_power",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_AC_REACTIVE_POWER,
        register=AC_REACTIVE_POWER_ADDRESS,
        device_class=SensorDeviceClass.REACTIVE_POWER,
        native_unit_of_measurement=UnitOfReactivePower.VOLT_AMPERE_REACTIVE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    GoodWeSensorEntityDescription(
        key="ac_apparent_power",
        translation_key="inverter_ac_apparent_power",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_AC_APPARENT_POWER,
        register=AC_APPARENT_POWER_ADDRESS,
        device_class=SensorDeviceClass.APPARENT_POWER,
        native_unit_of_measurement=UnitOfApparentPower.VOLT_AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    GoodWeSensorEntityDescription(
        key="hour_total",
        translation_key="inverter_hour_total",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_HOUR_TOTAL,
        register=HOUR_TOTAL_ADDRESS,
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        note="Accumulated running hours; reset via 45217 (do not touch).",
    ),
    *(
        GoodWeSensorEntityDescription(
            key=f"mppt{n}_current",
            translation_key=f"inverter_mppt{n}_current",
            tier="slow",
            role="inverter",
            data_key=data_key,
            register=MPPT_CURRENT_BLOCK_ADDRESS + (n - 1),
            device_class=SensorDeviceClass.CURRENT,
            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=1,
            state_class=SensorStateClass.MEASUREMENT,
        )
        for n, data_key in (
            (1, DATA_KEY_MPPT1_CURRENT),
            (2, DATA_KEY_MPPT2_CURRENT),
            (3, DATA_KEY_MPPT3_CURRENT),
            (4, DATA_KEY_MPPT4_CURRENT),
        )
    ),
    *(
        GoodWeSensorEntityDescription(
            key=f"phase_{ph}_reactive_power",
            translation_key=f"inverter_phase_{ph}_reactive_power",
            tier="slow",
            role="inverter",
            data_key=data_key,
            register=PHASE_VAR_BLOCK_ADDRESS + off,
            device_class=SensorDeviceClass.REACTIVE_POWER,
            native_unit_of_measurement=UnitOfReactivePower.VOLT_AMPERE_REACTIVE,
            state_class=SensorStateClass.MEASUREMENT,
        )
        for ph, off, data_key in (
            ("r", 0, DATA_KEY_INVERTER_REACTIVE_POWER_R),
            ("s", 2, DATA_KEY_INVERTER_REACTIVE_POWER_S),
            ("t", 4, DATA_KEY_INVERTER_REACTIVE_POWER_T),
        )
    ),
    *(
        GoodWeSensorEntityDescription(
            key=f"phase_{ph}_apparent_power",
            translation_key=f"inverter_phase_{ph}_apparent_power",
            tier="slow",
            role="inverter",
            data_key=data_key,
            register=PHASE_VAR_BLOCK_ADDRESS + 6 + off,
            device_class=SensorDeviceClass.APPARENT_POWER,
            native_unit_of_measurement=UnitOfApparentPower.VOLT_AMPERE,
            state_class=SensorStateClass.MEASUREMENT,
        )
        for ph, off, data_key in (
            ("r", 0, DATA_KEY_INVERTER_APPARENT_POWER_R),
            ("s", 2, DATA_KEY_INVERTER_APPARENT_POWER_S),
            ("t", 4, DATA_KEY_INVERTER_APPARENT_POWER_T),
        )
    ),
    _raw_desc(
        "inverter",
        "warning_code",
        "inverter_warning_code",
        DATA_KEY_WARNING_CODE_RAW,
        WARNING_CODE_ADDRESS,
        "Raw-only: warning bitfield (observed 0 = no warnings); bit meanings not extracted from the official fault table.",
    ),
    _raw_desc(
        "inverter",
        "safety_country",
        "inverter_safety_country",
        DATA_KEY_SAFETY_COUNTRY_RAW,
        SAFETY_COUNTRY_ADDRESS,
        "Raw-only: safety country code (observed 9); labels not confirmable from the primary source.",
    ),
    _raw_desc(
        "inverter",
        "iso_value",
        "inverter_iso_value",
        DATA_KEY_ISO_VALUE_RAW,
        ISO_VALUE_ADDRESS,
        "Raw-only: ISO insulation value (observed 7140); official 'SF 10, KOhm' scale implausible - unit unresolved.",
    ),
    _raw_desc(
        "inverter",
        "bms_temperature",
        "inverter_bms_temperature",
        DATA_KEY_BMS_TEMPERATURE_RAW,
        BMS_TEMPERATURE_ADDRESS,
        "Raw-only: BMS temperature (observed 0); S16 x0.1 degC scale unverified - firmware may not populate.",
    ),
    _raw_desc(
        "inverter",
        "rssi",
        "inverter_rssi",
        DATA_KEY_RSSI_RAW,
        RSSI_ADDRESS,
        "Raw-only: WiFi RSSI - the LAN dongle has no WiFi radio (observed 0).",
    ),
    GoodWeSensorEntityDescription(
        key="battery_voltage",
        translation_key="battery_voltage",
        tier="slow",
        role="battery",
        data_key=DATA_KEY_BATTERY1_VOLTAGE,
        register=BATTERY1_VOLTAGE_ADDRESS,
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
        note="Pack voltage; x0.1 V confirmed by probe (observed 382.3 V).",
    ),
    _raw_desc(
        "battery",
        "charge_allowance",
        "battery_charge_allowance",
        DATA_KEY_BATTERY_CHARGE_ALLOWANCE_RAW,
        BATTERY_ALLOW_WH_BLOCK_ADDRESS,
        "Raw-only: charge-allowable headroom (observed 270 raw at SOC 49%); x0.1 kWh vs Wh scales contradict - pending verification.",
    ),
    _raw_desc(
        "battery",
        "discharge_allowance",
        "battery_discharge_allowance",
        DATA_KEY_BATTERY_DISCHARGE_ALLOWANCE_RAW,
        BATTERY_ALLOW_WH_BLOCK_ADDRESS + 2,
        "Raw-only: discharge-allowable headroom (observed 25650 raw); x0.1 kWh vs Wh scales contradict - pending verification.",
    ),
    # Ticket #39 (T16): battery energy counters (official map rows 79-82;
    # totals U32, day counters U16, all x0.1 kWh; inverter-measured,
    # "Not from BMS"; field probe 2026-12-23).
    GoodWeSensorEntityDescription(
        key="charge_energy_total",
        translation_key="battery_charge_energy_total",
        tier="slow",
        role="battery",
        data_key=DATA_KEY_BATTERY_CHARGE_ENERGY_TOTAL,
        register=ENERGY_CHARGE_TOTAL_ADDRESS,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        note="Energy into the battery since installation (inverter-measured).",
    ),
    GoodWeSensorEntityDescription(
        key="charge_energy_day",
        translation_key="battery_charge_energy_day",
        tier="slow",
        role="battery",
        data_key=DATA_KEY_BATTERY_CHARGE_ENERGY_DAY,
        register=ENERGY_CHARGE_DAY_ADDRESS,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        note=(
            "Daily counter: midnight reset per the official map; "
            "not yet field-observed (probe 2026-12-23)."
        ),
    ),
    GoodWeSensorEntityDescription(
        key="discharge_energy_total",
        translation_key="battery_discharge_energy_total",
        tier="slow",
        role="battery",
        data_key=DATA_KEY_BATTERY_DISCHARGE_ENERGY_TOTAL,
        register=ENERGY_DISCHARGE_TOTAL_ADDRESS,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        note="Energy out of the battery since installation (inverter-measured).",
    ),
    GoodWeSensorEntityDescription(
        key="discharge_energy_day",
        translation_key="battery_discharge_energy_day",
        tier="slow",
        role="battery",
        data_key=DATA_KEY_BATTERY_DISCHARGE_ENERGY_DAY,
        register=ENERGY_DISCHARGE_DAY_ADDRESS,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        note=(
            "Daily counter: midnight reset per the official map; "
            "not yet field-observed (probe 2026-12-23)."
        ),
    ),
    GoodWeSensorEntityDescription(
        key="connect_status",
        translation_key="meter_connect_status",
        tier="slow",
        role="meter",
        data_key=DATA_KEY_METER_CONNECT_STATUS,
        register=METER_CONNECT_STATUS_ADDRESS,
        note="CT wiring check; undocumented bit patterns render as 'unknown'.",
    ),
    *(
        GoodWeSensorEntityDescription(
            key=f"power_factor_{ph}",
            translation_key=f"meter_power_factor_{ph}",
            tier="slow",
            role="meter",
            data_key=data_key,
            register=METER_POWER_FACTOR_BLOCK_ADDRESS + i,
            device_class=SensorDeviceClass.POWER_FACTOR,
            suggested_display_precision=3,
            state_class=SensorStateClass.MEASUREMENT,
        )
        for i, (ph, data_key) in enumerate(
            (
                ("r", DATA_KEY_METER_POWER_FACTOR_R),
                ("s", DATA_KEY_METER_POWER_FACTOR_S),
                ("t", DATA_KEY_METER_POWER_FACTOR_T),
                ("total", DATA_KEY_METER_POWER_FACTOR_TOTAL),
            )
        )
    ),
    GoodWeSensorEntityDescription(
        key="frequency",
        translation_key="meter_frequency",
        tier="slow",
        role="meter",
        data_key=DATA_KEY_METER_FREQUENCY,
        register=METER_FREQUENCY_ADDRESS,
        device_class=SensorDeviceClass.FREQUENCY,
        native_unit_of_measurement=UnitOfFrequency.HERTZ,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        note="Grid frequency at the meter; x0.01 Hz confirmed by probe (observed 50.01).",
    ),
    GoodWeSensorEntityDescription(
        key="total_reactive_power",
        translation_key="meter_total_reactive_power",
        tier="slow",
        role="meter",
        data_key=DATA_KEY_METER_TOTAL_REACTIVE_POWER,
        register=METER_TOTAL_REACTIVE_ADDRESS,
        device_class=SensorDeviceClass.REACTIVE_POWER,
        native_unit_of_measurement=UnitOfReactivePower.VOLT_AMPERE_REACTIVE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    GoodWeSensorEntityDescription(
        key="total_apparent_power",
        translation_key="meter_total_apparent_power",
        tier="slow",
        role="meter",
        data_key=DATA_KEY_METER_TOTAL_APPARENT_POWER,
        register=METER_TOTAL_APPARENT_ADDRESS,
        device_class=SensorDeviceClass.APPARENT_POWER,
        native_unit_of_measurement=UnitOfApparentPower.VOLT_AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    GoodWeSensorEntityDescription(
        key="power",
        translation_key="inverter_power",
        tier="fast",
        role="inverter",
        data_key=DATA_KEY_INVERTER_POWER,
        register=INVERTER_POWER_ADDRESS,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    GoodWeSensorEntityDescription(
        key="work_mode",
        translation_key="inverter_work_mode",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_WORK_MODE,
        register=WORK_MODE_ADDRESS,
    ),
    _raw_desc(
        "inverter",
        "rated_power_raw",
        "inverter_rated_power_raw",
        DATA_KEY_RATED_POWER_RAW,
        RATED_POWER_ADDRESS,
        "Raw-only: observed 16384 is implausible as W and sources contradict (official U16 vs parallel U32 W); unresolved.",
    ),
    *(desc for n in (1, 2, 3, 4) for desc in _pv_string_descriptions(n)),
    *_mppt_power_descriptions(),
    *(desc for ph in ("r", "s", "t") for desc in _phase_descriptions(ph)),
    GoodWeSensorEntityDescription(
        key="load_backup_power",
        translation_key="inverter_load_backup_power",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_LOAD_BACKUP_POWER,
        register=BACKUP_LOAD_POWER_ADDRESS,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        note=(
            "Promoted from raw-only 2026-12-22: x1 W confirmed by "
            "two-state field evidence (tracks house load in discharge "
            "and charge states). The map label 'backup load' may be a "
            "misnomer — 35171 'total load' never tracked anything."
        ),
    ),
    _raw_desc(
        "inverter",
        "load_total_power_raw",
        "inverter_load_total_power_raw",
        DATA_KEY_LOAD_TOTAL_RAW,
        TOTAL_LOAD_POWER_ADDRESS,
        "Raw-only: official int32 W contradicts observed house load; unconfirmed.",
    ),
    # --- Inverter config/status (ticket #5, read-only, slow tier) --------
    # Setpoints/config values carry NO state_class until field-confirmed
    # as measurements (meter-energy precedent): they must not enter LTS
    # statistics unverified. v1 ships no writable entity anywhere.
    GoodWeSensorEntityDescription(
        key="ems_mode_a",
        translation_key="inverter_ems_mode_a",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_EMS_MODE_A,
        register=EMS_MODE_A_ADDRESS,
    ),
    GoodWeSensorEntityDescription(
        key="ems_power_set_a",
        translation_key="inverter_ems_power_set_a",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_EMS_POWER_SET_A,
        register=EMS_POWER_SET_A_ADDRESS,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
    ),
    GoodWeSensorEntityDescription(
        key="export_limit_enable_a",
        translation_key="inverter_export_limit_enable_a",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_EXPORT_LIMIT_ENABLE_A,
        register=EXPORT_LIMIT_ENABLE_A_ADDRESS,
    ),
    GoodWeSensorEntityDescription(
        key="export_limit_a",
        translation_key="inverter_export_limit_a",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_EXPORT_LIMIT_A,
        register=EXPORT_LIMIT_A_ADDRESS,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
    ),
    GoodWeSensorEntityDescription(
        key="work_mode_setting",
        translation_key="inverter_work_mode_setting",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_WORK_MODE_SETTING,
        register=WORK_MODE_SETTING_ADDRESS,
    ),
    GoodWeSensorEntityDescription(
        key="ems_fallback_mode",
        translation_key="inverter_ems_fallback_mode",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_EMS_FALLBACK_MODE,
        register=EMS_FALLBACK_MODE_ADDRESS,
    ),
    GoodWeSensorEntityDescription(
        key="export_limit_enable_b",
        translation_key="inverter_export_limit_enable_b",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_EXPORT_LIMIT_ENABLE_B,
        register=EXPORT_LIMIT_ENABLE_B_ADDRESS,
    ),
    GoodWeSensorEntityDescription(
        key="export_limit_b",
        translation_key="inverter_export_limit_b",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_EXPORT_LIMIT_B,
        register=EXPORT_LIMIT_B_ADDRESS,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
    ),
    GoodWeSensorEntityDescription(
        key="ems_mode_b",
        translation_key="inverter_ems_mode_b",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_EMS_MODE_B,
        register=EMS_MODE_B_ADDRESS,
    ),
    GoodWeSensorEntityDescription(
        key="ems_power_set_b",
        translation_key="inverter_ems_power_set_b",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_EMS_POWER_SET_B,
        register=EMS_POWER_SET_B_ADDRESS,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
    ),
    GoodWeSensorEntityDescription(
        key="fast_charge_enable",
        translation_key="inverter_fast_charge_enable",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_FAST_CHARGE_ENABLE,
        register=FAST_CHARGE_ENABLE_ADDRESS,
    ),
    GoodWeSensorEntityDescription(
        key="fast_charge_stop_soc",
        translation_key="inverter_fast_charge_stop_soc",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_FAST_CHARGE_STOP_SOC,
        register=FAST_CHARGE_STOP_SOC_ADDRESS,
        native_unit_of_measurement=PERCENTAGE,
    ),
    GoodWeSensorEntityDescription(
        key="tou_master_switch",
        translation_key="inverter_tou_master_switch",
        tier="slow",
        role="inverter",
        data_key=DATA_KEY_TOU_MASTER_SWITCH,
        register=TOU_MASTER_SWITCH_ADDRESS,
        note="TOU master switch; per-group read-back rides the summary sensors (ticket #16), app-reflection lag applies.",
    ),
    # Ticket #16: the two config registers #5 did not cover. RAW-ONLY per
    # the ticket's kill criteria — the official map/vault claim per-mille
    # scaling, but the only field observations are single-state (47606 =
    # 0, 47616 = 500) with no behavioural cross-check (TOU charge slots
    # do not honour 47606 at all). GLOSSARY raw-only rule: ship raw
    # integers, document the uncertainty, promote on two-state evidence.
    _raw_desc(
        "inverter",
        "max_grid_charge_power_raw",
        "inverter_max_grid_charge_power_raw",
        DATA_KEY_MAX_GRID_CHARGE_POWER_RAW,
        MAX_GRID_CHARGE_POWER_ADDRESS,
        "Raw-only: per-mille scale claimed by sources but never field-cross-checked (observed 0; TOU charge slots do not honour it).",
    ),
    _raw_desc(
        "inverter",
        "parallel_strong_charge_raw",
        "inverter_parallel_strong_charge_raw",
        DATA_KEY_PARALLEL_STRONG_CHARGE_RAW,
        PARALLEL_STRONG_CHARGE_ADDRESS,
        "Raw-only: per-mille scale claimed by sources but never field-cross-checked (single-state observation: 500).",
    ),
    # --- Battery device (fast + slow) ------------------------------------
    GoodWeSensorEntityDescription(
        key="power",
        translation_key="battery_power",
        tier="fast",
        role="battery",
        data_key=DATA_KEY_BATTERY_POWER,
        register=BATTERY_POWER_ADDRESS,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        note="Negative = charging, positive = discharging.",
    ),
    GoodWeSensorEntityDescription(
        key="current",
        translation_key="battery_current",
        tier="fast",
        role="battery",
        data_key=DATA_KEY_BATTERY_CURRENT,
        register=BATTERY_CURRENT_ADDRESS,
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
        note="Negative = charging, positive = discharging.",
    ),
    GoodWeSensorEntityDescription(
        key="mode",
        translation_key="battery_mode",
        tier="fast",
        role="battery",
        data_key=DATA_KEY_BATTERY_MODE,
        register=BATTERY_MODE_ADDRESS,
    ),
    GoodWeSensorEntityDescription(
        key="soc",
        translation_key="battery_soc",
        tier="slow",
        role="battery",
        data_key=DATA_KEY_SOC,
        register=SOC_ADDRESS,
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    GoodWeSensorEntityDescription(
        key="soh",
        translation_key="battery_state_of_health",
        tier="slow",
        role="battery",
        data_key=DATA_KEY_BMS_SOH,
        register=BMS_SOH_ADDRESS,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    _raw_desc(
        "battery",
        "bms_max_charge_current_raw",
        "battery_bms_max_charge_current_raw",
        DATA_KEY_BMS_MAX_CHARGE_CURRENT_RAW,
        BMS_MAX_CHARGE_CURRENT_ADDRESS,
        "Raw-only: official U16 A is implausible at 471 (x0.1 A plausible); unconfirmed.",
    ),
    _raw_desc(
        "battery",
        "bms_max_discharge_current_raw",
        "battery_bms_max_discharge_current_raw",
        DATA_KEY_BMS_MAX_DISCHARGE_CURRENT_RAW,
        BMS_MAX_DISCHARGE_CURRENT_ADDRESS,
        "Raw-only: official U16 A is implausible at 489 (x0.1 A plausible); unconfirmed.",
    ),
    _raw_desc(
        "battery",
        "bms_rated_capacity_raw",
        "battery_bms_rated_capacity_raw",
        DATA_KEY_BMS_RATED_CAPACITY_RAW,
        BMS_RATED_CAPACITY_ADDRESS,
        "Raw-only: official 0.1 kWh contradicts datasheet and reading drifted (942 vs 9420); unresolved.",
    ),
    GoodWeSensorEntityDescription(
        key="bms_power",
        translation_key="battery_bms_power",
        tier="slow",
        role="battery",
        data_key=DATA_KEY_BMS_POWER,
        register=BMS_POWER_ADDRESS,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        note=(
            "Promoted from raw-only 2026-12-22: S32 W confirmed by "
            "two-state field evidence (negative = charge, tracks "
            "battery power). The official map's U32 label is wrong "
            "for semantics (two's complement)."
        ),
    ),
    # --- Battery config/status (ticket #5, read-only, slow tier) ---------
    _raw_desc(
        "battery",
        "capacity_config_raw",
        "battery_capacity_config_raw",
        DATA_KEY_BATTERY_CAPACITY_CONFIG_RAW,
        BATTERY_CAPACITY_CONFIG_ADDRESS,
        "Raw-only: official 'Ah' label suspect-mislabelled (same 942 as 37076, raw drifted 942->9420, 'Ah' implausible for a ~9 kWh pack); scale unresolved.",
    ),
    GoodWeSensorEntityDescription(
        key="min_soc_config",
        translation_key="battery_min_soc_config",
        tier="slow",
        role="battery",
        data_key=DATA_KEY_BATTERY_MIN_SOC_CONFIG,
        register=BATTERY_MIN_SOC_CONFIG_ADDRESS,
        native_unit_of_measurement=PERCENTAGE,
    ),
    # --- Meter device (fast + slow) --------------------------------------
    GoodWeSensorEntityDescription(
        key="grid_exchange",
        translation_key="meter_grid_exchange",
        tier="fast",
        role="meter",
        data_key=DATA_KEY_GRID_EXCHANGE,
        register=GRID_EXCHANGE_ADDRESS,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        note="Positive = export, negative = import (field-confirmed 2026-12-21).",
    ),
    GoodWeSensorEntityDescription(
        key="energy_sell",
        translation_key="meter_energy_sell",
        tier="slow",
        role="meter",
        data_key=DATA_KEY_METER_ENERGY_SELL,
        register=METER_ENERGY_SELL_ADDRESS,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        note="Anomaly: observed 0.0 and not accumulating on 2026-12-21; unit unconfirmed, state_class withheld until verified.",
    ),
    GoodWeSensorEntityDescription(
        key="energy_buy",
        translation_key="meter_energy_buy",
        tier="slow",
        role="meter",
        data_key=DATA_KEY_METER_ENERGY_BUY,
        register=METER_ENERGY_BUY_ADDRESS,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        note="Anomaly: observed 0.0 and not accumulating on 2026-12-21; unit unconfirmed, state_class withheld until verified.",
    ),
    # Ticket #39 (T16): grid day counters (official map rows 74/75;
    # U16 x0.1 kWh; integer registers — the float32 totals 36015/36017
    # are dead on this firmware per the #33 re-probe). Field probe
    # 2026-12-23.
    GoodWeSensorEntityDescription(
        key="energy_day_sell",
        translation_key="meter_energy_day_sell",
        tier="slow",
        role="meter",
        data_key=DATA_KEY_ENERGY_DAY_SELL,
        register=ENERGY_DAY_SELL_ADDRESS,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        note=(
            "Grid export today: midnight reset per the official map; "
            "not yet field-observed (probe 2026-12-23)."
        ),
    ),
    GoodWeSensorEntityDescription(
        key="energy_day_buy",
        translation_key="meter_energy_day_buy",
        tier="slow",
        role="meter",
        data_key=DATA_KEY_ENERGY_DAY_BUY,
        register=ENERGY_DAY_BUY_ADDRESS,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
        note=(
            "Grid import today: midnight reset per the official map; "
            "not yet field-observed (probe 2026-12-23)."
        ),
    ),
    *_meter_power_descriptions(),
    *_meter_vi_descriptions(),
    # --- Diagnostic tier (ticket #5): undocumented regions, disabled by
    # default, raw U16, marked undocumented in name + note attribute. ---
    *_diagnostic_descriptions(),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GoodWeEhaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the GoodWe EHA sensors from a config entry."""
    del hass
    runtime: GoodWeEhaRuntimeData = entry.runtime_data
    coordinators = {
        "fast": runtime.fast,
        "slow": runtime.slow,
        "diagnostic": runtime.diagnostic,
    }
    async_add_entities(
        GoodWeSensorEntity(coordinators[desc.tier], entry, desc)
        for desc in SENSOR_DESCRIPTIONS
    )
    # Ticket #16: TOU summary sensors — one per configured group, owned
    # by the manager (unconditional read-back). The control-gated
    # watchdog bridge (runtime.tou_bridge) owns events/notifications and
    # can request exposure of a discovered group via the same manager.
    manager = TouSensorManager(runtime.slow, entry, async_add_entities)
    manager.async_start()
    # Keep the manager reachable so entry shutdown unsubscribes its
    # slow-tier listener (platforms unload before runtime shutdown).
    runtime.tou_sensor_manager = manager
    if runtime.tou_bridge is not None:
        runtime.tou_bridge.add_group_exposer(manager.expose_group)


class GoodWeSensorEntity(CoordinatorEntity[GoodWeTierCoordinator], SensorEntity):
    """Single entity class for all GoodWe EHA G20 sensors."""

    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({"register", "raw_only", "note"})
    entity_description: GoodWeSensorEntityDescription

    def __init__(
        self,
        coordinator: GoodWeTierCoordinator,
        entry: GoodWeEhaConfigEntry,
        description: GoodWeSensorEntityDescription,
    ) -> None:
        """Bind to the tier coordinator and attach static provenance attributes."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}-{description.role}-{description.key}"
        self._attr_device_info = _device_info(entry, description.role)
        extra_attrs: dict[str, Any] = {"register": description.register}
        if description.raw_only:
            extra_attrs["raw_only"] = True
        if description.note is not None:
            extra_attrs["note"] = description.note
        self._attr_extra_state_attributes = extra_attrs

    @property
    def available(self) -> bool:
        """False once this tier has spent its failure budget."""
        return self.coordinator.is_available

    @property
    def native_value(self) -> Any:
        """Fresh value from this tier, or None — stale is never served."""
        data = self.coordinator.serveable_data
        if data is None:
            return None
        return data.get(self.entity_description.data_key)


class TouGroupSensor(CoordinatorEntity[GoodWeTierCoordinator], SensorEntity):
    """One TOU time-group summary sensor (ticket #16 read-back).

    State is the human summary (``ON · 18:31–21:00 · daily · discharge
    85% · floor 40%``); attributes carry the full decoded view plus the
    raw register words. Availability is DATA-DRIVEN: the sensor goes
    unavailable when its group is cleared in the app and returns when
    the group is configured again — entities are never deleted (no
    registry surgery, per the ticket).
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: GoodWeTierCoordinator,
        entry: GoodWeEhaConfigEntry,
        group_number: int,
    ) -> None:
        """Bind to the slow tier; identity is keyed by group number."""
        super().__init__(coordinator)
        self._group_number = group_number
        self._attr_unique_id = (
            f"{entry.entry_id}-inverter-tou_group_{group_number}"
        )
        self._attr_device_info = _device_info(entry, "inverter")
        self._attr_translation_key = f"tou_group_{group_number}"

    def _group(self) -> SlotGroup | None:
        """The live decoded group, or None while the tier is unavailable."""
        data = self.coordinator.serveable_data
        if data is None:
            return None
        for group in data.get(DATA_KEY_TOU_SLOTS) or ():
            if group.number == self._group_number:
                return group
        return None

    @property
    def available(self) -> bool:
        """Tier available AND the group still configured.

        A cleared group flips this False (sensor unavailable, entity
        kept); the control-gated watchdog adds the event + persistent
        notification on top.
        """
        group = self._group()
        return (
            self.coordinator.is_available
            and group is not None
            and group.configured
        )

    @property
    def native_value(self) -> str | None:
        """The human summary, or None while unavailable."""
        group = self._group()
        if group is None or not group.configured:
            return None
        return group.summary

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Full decoded view: window, days, direction + %, SOC, months, raw words."""
        group = self._group()
        if group is None:
            return None
        return group.attributes


class TouSensorManager:
    """Owns the summary-sensor lifecycle for the TOU slot table.

    Read-back is UNCONDITIONAL (the ticket's goal: let users and
    orchestrators pull what is currently set — no control opt-in
    required): every configured group gets a sensor, at setup for the
    groups the first slow poll found and on any later poll for groups
    configured in the app since. Exposure is deliberately NOT debounced
    here — a summary sensor flickering unavailable on an app flap is
    harmless read-back, while an event storm is not; the debounced
    discovery lives in the control-gated watchdog (``watchdog.py``),
    which owns the event + notification side.

    Sensors are never removed: a cleared group's sensor goes
    unavailable through its data-driven ``available`` (no registry
    surgery) and returns when the group is configured again.
    """

    def __init__(
        self,
        coordinator: GoodWeTierCoordinator,
        entry: GoodWeEhaConfigEntry,
        async_add_entities: AddEntitiesCallback,
    ) -> None:
        """Bind to the slow tier and the platform's add-entities callback."""
        self._coordinator = coordinator
        self._entry = entry
        self._async_add_entities = async_add_entities
        self._exposed: set[int] = set()
        self._unsub: Callable[[], None] | None = None

    def async_start(self) -> None:
        """Initial sync + subscribe to slow-tier updates (idempotent)."""
        self._sync()
        if self._unsub is None:

            @callback
            def _on_update(_: Any = None) -> None:
                self._sync()

            self._unsub = self._coordinator.async_add_listener(_on_update)

    async def async_stop(self) -> None:
        """Unsubscribe from the slow tier."""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None

    def expose_group(self, group: SlotGroup) -> None:
        """Idempotent single-group exposure (watchdog/#17 hook)."""
        if group.number in self._exposed:
            return
        self._exposed.add(group.number)
        self._async_add_entities(
            [TouGroupSensor(self._coordinator, self._entry, group.number)]
        )

    def _sync(self) -> None:
        """Ensure every configured group has a sensor (never removes)."""
        if not self._coordinator.last_update_success:
            return
        data = self._coordinator.serveable_data
        if not data:
            return
        groups: list[SlotGroup] | None = data.get(DATA_KEY_TOU_SLOTS)
        if groups is None:
            return
        new = [g for g in groups if g.configured and g.number not in self._exposed]
        if not new:
            return
        for group in new:
            self._exposed.add(group.number)
        self._async_add_entities(
            [
                TouGroupSensor(self._coordinator, self._entry, g.number)
                for g in new
            ]
        )