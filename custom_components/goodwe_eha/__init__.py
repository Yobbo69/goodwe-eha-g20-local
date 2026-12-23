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
  BMS SOH + raw-only detail), ticket #5 read-only config/status sensors,
  and ticket #16 TOU slot-table read-back;
- diagnostic tier (ticket #5, slow cadence): the 35 undocumented-region
  addresses that moved during the 2026-12-21 multi-sample scan, exposed
  as DIAGNOSTIC-category entities that are disabled by default (first
  refresh is skipped on setup unless at least one diagnostic entity is
  enabled).

All tiers share ONE Modbus TCP client (single connection to the dongle;
the client serializes reads). Fail-safe per tier: 3 consecutive read
failures make that tier's entities unavailable and back off; only
transport errors close the shared socket. Stale values are never served
as fresh. The diagnostic tier's failure budget is isolated from the
slow tier so undocumented-region drift never blanks core telemetry.

Read-only by default: no writable entities, no writes to the device. The
opt-in control surface (ticket #15, ``enable_control`` via the reconfigure
flow, default false) spawns the guarded write path, the discovery
watchdog, and — ticket #17 — the TOU lever switches only when explicitly
enabled; v0.1.0's shipped promise stays true until the user opts in.
"""

from __future__ import annotations

import logging
from typing import Any

import probatio

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, ServiceCall
from homeassistant.exceptions import (
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_ENABLE_CONTROL,
    CONF_FAST_SCAN_INTERVAL,
    CONF_HOST,
    CONF_PORT,
    CONF_SLOW_SCAN_INTERVAL,
    CONF_UNIT_ID,
    DOMAIN,
    FAST_SCAN_INTERVAL,
    INVERTER_MODEL,
    SERVICE_SET_FAST_CHARGE,
    SERVICE_SET_TOU_GROUP,
    SLOW_SCAN_INTERVAL,
    TOU_GROUPS_TOTAL,
)
from .control import ControlWriteError, ControlWritePath, WriteVerifyMismatch
from .coordinator import (
    DATA_KEY_FAST_CHARGE_ENABLE_RAW,
    DATA_KEY_FAST_CHARGE_STOP_SOC,
    DATA_KEY_TOU_SLOTS,
    GoodWeDiagnosticCoordinator,
    GoodWeEhaConfigEntry,
    GoodWeEhaRuntimeData,
    GoodWeFastCoordinator,
    GoodWeSlowCoordinator,
)
from .fastcharge import (
    FAST_CHARGE_STOP_SOC_MAX,
    FAST_CHARGE_STOP_SOC_MIN,
    disable_fast_charge,
    enable_fast_charge,
)
from .grid_energy import GridEnergyIntegrator, grid_energy_store_key
from .modbus import GoodWeModbusClient, GoodWeModbusError
from .tou import type_byte_address
from .watchdog import TouWatchdogBridge

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]

NOTIFICATION_ID_TOU_CLEARED = "goodwe_eha_tou_group_cleared"
NOTIFICATION_ID_CONTROL_WRITE = "goodwe_eha_control_write"
NOTIFICATION_ID_CONTROL_MISMATCH = "goodwe_eha_control_verify_mismatch"


def _platforms_for(entry: GoodWeEhaConfigEntry) -> list[Platform]:
    """The platforms this entry loads: sensor always, switch+number under opt-in.

    Ticket #17: the lever-switch platform is the write surface, so it
    is forwarded only when ``enable_control`` is true — with control
    off the entry keeps the v0.1.0 read-only promise (zero switch
    entities, zero write function codes). Ticket #30 (T12) rides the
    same gate: the fast-charge lever switch and its stop-SOC slider.
    """
    platforms = list(PLATFORMS)
    if _control_enabled(entry):
        platforms.append(Platform.SWITCH)
        platforms.append(Platform.NUMBER)
    return platforms


def _control_enabled(entry: GoodWeEhaConfigEntry) -> bool:
    """True when the entry opted into the control surface (default false)."""
    return bool(entry.data.get(CONF_ENABLE_CONTROL, False))


def _has_enabled_diagnostic_entities(
    hass: HomeAssistant, entry: GoodWeEhaConfigEntry
) -> bool:
    """True when at least one diagnostic entity is enabled for this entry."""
    ent_reg = er.async_get(hass)
    prefix = f"{entry.entry_id}-inverter-diag_"
    return any(
        reg_entry.config_entry_id == entry.entry_id
        and reg_entry.unique_id.startswith(prefix)
        and reg_entry.disabled_by is None
        for reg_entry in ent_reg.entities.values()
    )


def _make_tou_notify(hass: HomeAssistant):
    """Persistent-notification sink for the #16 watchdog (ticket #16).

    A stable notification id keeps the tray tidy: a second cleared-group
    notification replaces the first (the event bus carries full history
    for automation consumers).
    """

    async def _notify(message: str) -> None:
        persistent_notification.async_create(
            hass,
            message,
            title="GoodWe EHA G20",
            notification_id=NOTIFICATION_ID_TOU_CLEARED,
        )

    return _notify


def _make_control_notify(
    hass: HomeAssistant,
    *,
    notification_id: str = NOTIFICATION_ID_CONTROL_WRITE,
):
    """Persistent-notification sink for control write-path errors (#17).

    Verify mismatches use a separate stable notification id
    (``NOTIFICATION_ID_CONTROL_MISMATCH``) so routine cooldown/budget
    rejections never overwrite a critical "did not stick" warning.
    """

    async def _notify(message: str) -> None:
        persistent_notification.async_create(
            hass,
            message,
            title="GoodWe EHA G20",
            notification_id=notification_id,
        )

    return _notify


def _strict_group_number(value: Any) -> int:
    """Accept ints, integer-valued floats, and numeric strings; reject bool/fractions."""
    if isinstance(value, bool):
        raise probatio.Invalid("group must be an integer, not a boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        raise probatio.Invalid("group must be an integer")
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError as err:
            raise probatio.Invalid("group must be an integer") from err
    raise probatio.Invalid("group must be an integer")


#: Schema for ``goodwe_eha.set_tou_group`` (ticket #17). The group range
#: spans the full 8-group layout; an unconfigured group is rejected at
#: runtime with a notification + ServiceValidationError.
_SET_TOU_GROUP_SCHEMA = probatio.Schema(
    {
        probatio.Required("group"): probatio.All(
            _strict_group_number, probatio.Range(min=1, max=TOU_GROUPS_TOTAL)
        ),
        probatio.Required("enabled"): cv.boolean,
        probatio.Optional("entry_id"): str,
    }
)


def _strict_stop_soc(value: Any) -> int:
    """Accept ints, integer-valued floats, and numeric strings; reject bool/fractions."""
    if isinstance(value, bool):
        raise probatio.Invalid("stop SOC must be an integer, not a boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        raise probatio.Invalid("stop SOC must be an integer")
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError as err:
            raise probatio.Invalid("stop SOC must be an integer") from err
    raise probatio.Invalid("stop SOC must be an integer")


#: Schema for ``goodwe_eha.set_fast_charge`` (ticket #30 / T12). The
#: stop-SOC range is ticket-locked (10-100 %); the orchestration layer
#: re-validates before any write (defence in depth).
_SET_FAST_CHARGE_SCHEMA = probatio.Schema(
    {
        probatio.Required("enabled"): cv.boolean,
        probatio.Optional("stop_soc"): probatio.All(
            _strict_stop_soc,
            probatio.Range(
                min=FAST_CHARGE_STOP_SOC_MIN, max=FAST_CHARGE_STOP_SOC_MAX
            ),
        ),
        probatio.Optional("entry_id"): str,
    }
)


def _resolve_entry(
    hass: HomeAssistant, entry_id: str | None, *, service: str = "set_tou_group"
) -> tuple[GoodWeEhaConfigEntry | None, str | None]:
    """Resolve the target loaded config entry (supporting multi-entry setups)."""
    entries = hass.config_entries.async_entries(DOMAIN)
    if entry_id is not None:
        for entry in entries:
            if (
                entry.entry_id == entry_id
                and entry.state is ConfigEntryState.LOADED
                and entry.runtime_data is not None
            ):
                return entry, None
        return (
            None,
            f"{service}: config entry '{entry_id}' is not loaded; "
            "no write attempted.",
        )

    loaded = [
        entry
        for entry in entries
        if entry.state is ConfigEntryState.LOADED and entry.runtime_data is not None
    ]
    if not loaded:
        return (
            None,
            f"{service}: no loaded GoodWe EHA entry; no write attempted.",
        )

    if len(loaded) == 1:
        return loaded[0], None

    with_control = [e for e in loaded if e.runtime_data.control is not None]
    if len(with_control) == 1:
        return with_control[0], None
    return (
        None,
        f"{service}: multiple GoodWe EHA entries are loaded; specify entry_id.",
    )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the domain: register ``set_tou_group`` (#17) and
    ``set_fast_charge`` (#30).

    The services are the automation-facing lever APIs. They never bypass
    #15's guarded write path: whitelist, fresh read-modify-write,
    per-register cooldown, rolling 24h budget and write-then-verify all
    apply. Every rejection or failure surfaces via log, persistent
    notification, and raised HA error (ServiceValidationError /
    HomeAssistantError).
    """
    del config
    notify_control = _make_control_notify(hass)

    async def _handle_set_tou_group(call: ServiceCall) -> None:
        group_number: int = call.data["group"]
        enabled: bool = call.data["enabled"]
        entry_id: str | None = call.data.get("entry_id")
        entry, resolve_err = _resolve_entry(hass, entry_id)
        if entry is None:
            assert_msg = resolve_err or "set_tou_group: no loaded GoodWe EHA entry; no write attempted."
            _LOGGER.warning("%s", assert_msg)
            await notify_control(assert_msg)
            raise ServiceValidationError(assert_msg)
        runtime = entry.runtime_data
        control = runtime.control
        if control is None:
            msg = (
                "set_tou_group: control is not enabled for this entry "
                "(enable_control option); no write attempted."
            )
            _LOGGER.warning(
                "set_tou_group: control disabled; group %d untouched",
                group_number,
            )
            await notify_control(msg)
            raise ServiceValidationError(msg)
        data = runtime.slow.serveable_data
        groups = (data or {}).get(DATA_KEY_TOU_SLOTS) or ()
        group = next((g for g in groups if g.number == group_number), None)
        if group is None or not group.configured:
            msg = (
                f"set_tou_group: TOU group {group_number} is not configured; "
                "no write attempted."
            )
            _LOGGER.warning(
                "set_tou_group: group %d not configured; untouched",
                group_number,
            )
            await notify_control(msg)
            raise ServiceValidationError(msg)
        address = type_byte_address(group_number)
        try:
            verified = await control.write_lever(address, enabled)
        except WriteVerifyMismatch as err:
            if runtime.tou_switch_manager is not None:
                runtime.tou_switch_manager.mark_write_failed(group_number)
            raise HomeAssistantError(str(err)) from err
        except ControlWriteError as err:
            # The write path already notified with the specific reason
            # (whitelist / invalid state / cooldown / budget).
            raise ServiceValidationError(str(err)) from err
        except GoodWeModbusError as err:
            # Wire failure; the write path already notified.
            _LOGGER.warning("set_tou_group: wire failure: %s", err)
            raise HomeAssistantError(str(err)) from err
        _LOGGER.info(
            "set_tou_group: group %d %s (0x%04X) verified",
            group_number,
            "armed" if enabled else "disarmed",
            verified,
        )
        await runtime.slow.async_request_refresh()

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_TOU_GROUP,
        _handle_set_tou_group,
        schema=_SET_TOU_GROUP_SCHEMA,
    )

    async def _handle_set_fast_charge(call: ServiceCall) -> None:
        """Ticket #30 (T12): the fast-charge lever service.

        Same guarded path and notification discipline as
        ``set_tou_group`` — enable writes the 47546 target FIRST then
        47545=1 (a failed target write aborts before the enable);
        disable writes 47545=0 only. ``stop_soc`` is rejected together
        with ``enabled=false`` (meaningless combination).
        """
        enabled: bool = call.data["enabled"]
        stop_soc: int | None = call.data.get("stop_soc")
        entry_id: str | None = call.data.get("entry_id")
        if not enabled and stop_soc is not None:
            msg = (
                "set_fast_charge: stop_soc is only meaningful when enabling "
                "(disabling writes 47545=0 only); no write attempted."
            )
            _LOGGER.warning("%s", msg)
            await notify_control(msg)
            raise ServiceValidationError(msg)
        entry, resolve_err = _resolve_entry(
            hass, entry_id, service="set_fast_charge"
        )
        if entry is None:
            assert_msg = (
                resolve_err
                or "set_fast_charge: no loaded GoodWe EHA entry; no write attempted."
            )
            _LOGGER.warning("%s", assert_msg)
            await notify_control(assert_msg)
            raise ServiceValidationError(assert_msg)
        runtime = entry.runtime_data
        control = runtime.control
        if control is None:
            msg = (
                "set_fast_charge: control is not enabled for this entry "
                "(enable_control option); no write attempted."
            )
            _LOGGER.warning("set_fast_charge: control disabled; untouched")
            await notify_control(msg)
            raise ServiceValidationError(msg)
        data = runtime.slow.serveable_data or {}
        current_enable = data.get(DATA_KEY_FAST_CHARGE_ENABLE_RAW)
        current_stop_soc = data.get(DATA_KEY_FAST_CHARGE_STOP_SOC)
        try:
            if enabled:
                await enable_fast_charge(
                    control,
                    stop_soc=stop_soc,
                    current_stop_soc=current_stop_soc,
                    current_enable=current_enable,
                )
            else:
                await disable_fast_charge(
                    control, current_enable=current_enable
                )
        except WriteVerifyMismatch as err:
            # The write path notified via the dedicated mismatch sink;
            # the lever switch recovers on the next slow-tier read-back.
            raise HomeAssistantError(str(err)) from err
        except (ControlWriteError, ValueError) as err:
            # Guard rejection (already notified) or validation reject
            # (raised before any write).
            raise ServiceValidationError(str(err)) from err
        except GoodWeModbusError as err:
            # Wire failure; the write path already notified.
            _LOGGER.warning("set_fast_charge: wire failure: %s", err)
            raise HomeAssistantError(str(err)) from err
        _LOGGER.info(
            "set_fast_charge: %s (stop_soc=%s)",
            "enabled" if enabled else "disabled",
            stop_soc if stop_soc is not None else "kept",
        )
        await runtime.slow.async_request_refresh()

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_FAST_CHARGE,
        _handle_set_fast_charge,
        schema=_SET_FAST_CHARGE_SCHEMA,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: GoodWeEhaConfigEntry) -> bool:
    """Set up GoodWe EHA G20 from a config entry."""
    fast_interval = entry.options.get(CONF_FAST_SCAN_INTERVAL, FAST_SCAN_INTERVAL)
    slow_interval = entry.options.get(CONF_SLOW_SCAN_INTERVAL, SLOW_SCAN_INTERVAL)
    client = GoodWeModbusClient(
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data[CONF_UNIT_ID],
    )
    # Pre-register the parent Inverter device so Battery and Meter link
    # through DeviceInfo.via_device_id instead of deprecated via_device.
    inverter_device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{entry.entry_id}_inverter")},
        name="Inverter",
        manufacturer="GoodWe",
        model=INVERTER_MODEL,
    )
    # Control surface (ticket #15): spawned only under the opt-in.
    control: ControlWritePath | None = None
    tou_bridge: TouWatchdogBridge | None = None
    slow = GoodWeSlowCoordinator(
        hass,
        client,
        config_entry=entry,
        scan_interval=slow_interval,
        owns_client=False,
    )
    if _control_enabled(entry):
        control = ControlWritePath(
            client,
            notify=_make_control_notify(hass),
            notify_mismatch=_make_control_notify(
                hass, notification_id=NOTIFICATION_ID_CONTROL_MISMATCH
            ),
        )
        tou_bridge = TouWatchdogBridge(
            hass, slow, notify=_make_tou_notify(hass)
        )
    platforms = tuple(_platforms_for(entry))
    # Ticket #33 amended scope: derived cumulative grid import/export.
    # Restore BEFORE the first fast refresh so the first feed baselines
    # onto the persisted totals (no integration across the restart gap).
    grid_integrator = GridEnergyIntegrator(
        hass, grid_energy_store_key(entry.entry_id)
    )
    await grid_integrator.async_restore()
    runtime = GoodWeEhaRuntimeData(
        client=client,
        fast=GoodWeFastCoordinator(
            hass,
            client,
            config_entry=entry,
            scan_interval=fast_interval,
            owns_client=False,
            grid_integrator=grid_integrator,
        ),
        slow=slow,
        diagnostic=GoodWeDiagnosticCoordinator(
            hass,
            client,
            config_entry=entry,
            scan_interval=slow_interval,
            owns_client=False,
        ),
        control=control,
        tou_bridge=tou_bridge,
        grid_integrator=grid_integrator,
        loaded_platforms=platforms,
        inverter_device_id=inverter_device.id,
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

    if _has_enabled_diagnostic_entities(hass, entry):
        try:
            # Same for the diagnostic tier (ticket #5): undocumented-region
            # reads never gate setup. Skipped completely when all 35
            # diagnostic entities are disabled so startup stays fast.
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

    if tou_bridge is not None:
        # Ticket #16: subscribe before platform setup so the baseline
        # seeds from the first-refresh data (no event burst for slots
        # that were already configured).
        tou_bridge.async_start()

    try:
        await hass.config_entries.async_forward_entry_setups(entry, platforms)
    except BaseException:
        await runtime.async_shutdown()
        raise

    async def _async_on_stop(_event: Event) -> None:
        await runtime.async_shutdown()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_on_stop)
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GoodWeEhaConfigEntry) -> bool:
    """Unload a config entry: unload forwarded platforms and shut down runtime."""
    platforms = entry.runtime_data.loaded_platforms or tuple(_platforms_for(entry))
    unload_ok = await hass.config_entries.async_unload_platforms(entry, platforms)
    if unload_ok:
        await entry.runtime_data.async_shutdown()
    return unload_ok