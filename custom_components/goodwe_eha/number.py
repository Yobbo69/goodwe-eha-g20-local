"""Fast-charge stop-SOC slider (ticket #30 / T12).

Snapshot semantics (locked with the owner 2026-12-23): moving the slider
writes NOTHING to the device. The target reaches register 47546 only
when the fast-charge switch is turned on (or ``set_fast_charge`` runs
with an explicit stop_soc) — the switch consumes the runtime holder
this entity maintains (``GoodWeEhaRuntimeData.fast_charge_target``).

The holder is seeded from the 47546 read-back at setup and follows the
device until the user's first interaction; after that it is the user's
snapshot (an app-side edit no longer drags the slider — the next enable
writes the snapshot, which is the contract). The platform is loaded
only under the ``enable_control`` opt-in, like the lever switches.
"""

from __future__ import annotations

import logging

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import (
    DATA_KEY_FAST_CHARGE_STOP_SOC,
    GoodWeEhaConfigEntry,
    GoodWeTierCoordinator,
)
from .fastcharge import FAST_CHARGE_STOP_SOC_MAX, FAST_CHARGE_STOP_SOC_MIN
from .sensor import _device_info

# Coordinators handle all polling, so no entity-level parallel updates.
PARALLEL_UPDATES = 0

_LOGGER = logging.getLogger(__name__)


class FastChargeStopSocNumber(
    CoordinatorEntity[GoodWeTierCoordinator], NumberEntity
):
    """Stop-SOC target slider for the fast-charge lever (47546).

    Local-state-only by design: ``async_set_native_value`` updates the
    runtime holder and the entity state — zero FC16, zero write budget.
    Unavailable while the slow tier has no read-back and the user has
    not expressed a target.
    """

    _attr_has_entity_name = True
    _attr_native_min_value = FAST_CHARGE_STOP_SOC_MIN
    _attr_native_max_value = FAST_CHARGE_STOP_SOC_MAX
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER

    def __init__(
        self,
        coordinator: GoodWeTierCoordinator,
        entry: GoodWeEhaConfigEntry,
    ) -> None:
        """Bind to the slow tier; seed the snapshot from the device."""
        super().__init__(coordinator)
        self._attr_unique_id = (
            f"{entry.entry_id}-inverter-fast_charge_stop_soc_target"
        )
        self._attr_device_info = _device_info(entry, "inverter")
        self._attr_translation_key = "fast_charge_stop_soc_target"
        # True once the user expressed a target (the snapshot freezes;
        # device-side changes no longer drag the slider).
        self._touched = False
        self._target: int | None = self._seed_from_device()
        if self._target is not None:
            entry.runtime_data.fast_charge_target = self._target

    def _seed_from_device(self) -> int | None:
        """The 47546 read-back if the slow tier has one yet."""
        data = self.coordinator.serveable_data
        if data is None:
            return None
        value = data.get(DATA_KEY_FAST_CHARGE_STOP_SOC)
        return value if isinstance(value, int) else None

    @property
    def available(self) -> bool:
        """Tier available and a target known (device seed or user snapshot)."""
        return self.coordinator.is_available and self._target is not None

    @property
    def native_value(self) -> int | None:
        """The current slider target."""
        return self._target

    @callback
    def _handle_coordinator_update(self) -> None:
        """Follow the device target until the user's first interaction."""
        if not self._touched:
            seed = self._seed_from_device()
            if seed is not None and seed != self._target:
                self._target = seed
                self._publish()
        super()._handle_coordinator_update()

    def _publish(self) -> None:
        """Mirror the target into the runtime holder + HA state."""
        entry = self.coordinator.config_entry
        runtime = getattr(entry, "runtime_data", None)
        if runtime is not None:
            runtime.fast_charge_target = self._target
        self.async_write_ha_state()

    async def async_set_native_value(self, value: float) -> None:
        """Snapshot semantics: local state only — zero device writes."""
        target = int(value)
        if not FAST_CHARGE_STOP_SOC_MIN <= target <= FAST_CHARGE_STOP_SOC_MAX:
            raise HomeAssistantError(
                f"fast-charge stop SOC target must be in "
                f"[{FAST_CHARGE_STOP_SOC_MIN}, {FAST_CHARGE_STOP_SOC_MAX}]"
            )
        self._touched = True
        self._target = target
        self._publish()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GoodWeEhaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the stop-SOC slider (opt-in-gated platform, single entity)."""
    del hass
    runtime = entry.runtime_data
    async_add_entities([FastChargeStopSocNumber(runtime.slow, entry)])
