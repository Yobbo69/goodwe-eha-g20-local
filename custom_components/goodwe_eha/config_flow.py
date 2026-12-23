"""Config flow for the GoodWe EHA G20 local Modbus integration.

On submit (initial setup and reconfigure), the dongle is verified to
answer on Modbus TCP with an in-range SOC reading through the same
pymodbus client path the coordinator uses before the entry is accepted.
Unit id and port default per convention (247 / 502). An options flow
exposes the independent fast/slow polling intervals.
"""

from __future__ import annotations

from typing import Any

import probatio
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import selector

from .const import (
    CONF_ENABLE_CONTROL,
    CONF_FAST_SCAN_INTERVAL,
    CONF_HOST,
    CONF_PHASE_SYSTEM,
    CONF_PORT,
    CONF_SLOW_SCAN_INTERVAL,
    CONF_UNIT_ID,
    DEFAULT_PHASE_SYSTEM,
    DEFAULT_PORT,
    DEFAULT_UNIT_ID,
    DOMAIN,
    FAST_SCAN_INTERVAL,
    FAST_SCAN_INTERVAL_MAX,
    FAST_SCAN_INTERVAL_MIN,
    PHASE_SYSTEM_SINGLE,
    PHASE_SYSTEM_THREE,
    SLOW_SCAN_INTERVAL,
    SLOW_SCAN_INTERVAL_MAX,
    SLOW_SCAN_INTERVAL_MIN,
    SOC_ADDRESS,
    SOC_MAX_PERCENT,
    SOC_MIN_PERCENT,
)
from .modbus import GoodWeModbusClient, GoodWeModbusError


class GoodWeEhaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for GoodWe EHA G20 (local Modbus)."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step: dongle host, port, unit id."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            normalized = {**user_input, CONF_HOST: host}
            # One dongle = one entry, keyed by normalized host.
            await self.async_set_unique_id(host.lower())
            self._abort_if_unique_id_configured()

            if not await self._async_dongle_answers(normalized):
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(
                    title=f"GoodWe EHA G20 ({host})",
                    data=normalized,
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(self._schema(), user_input),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of host, port, unit id, control opt-in, or phase-system select."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            normalized = {**user_input, CONF_HOST: host}
            if host.lower() != entry.unique_id:
                await self.async_set_unique_id(host.lower())
                self._abort_if_unique_id_configured()

            existing_client: GoodWeModbusClient | None = None
            unchanged_conn = (
                host == entry.data.get(CONF_HOST)
                and normalized[CONF_PORT] == entry.data.get(CONF_PORT)
                and normalized[CONF_UNIT_ID] == entry.data.get(CONF_UNIT_ID)
            )
            if (
                unchanged_conn
                and entry.state is ConfigEntryState.LOADED
                and entry.runtime_data is not None
            ):
                existing_client = entry.runtime_data.client

            if not await self._async_dongle_answers(
                normalized, client=existing_client
            ):
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    unique_id=host.lower(),
                    title=f"GoodWe EHA G20 ({host})",
                    data=normalized,
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                self._schema(include_control=True), user_input or entry.data
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlowWithReload:
        """Return the options flow handler for polling intervals."""
        del config_entry
        return GoodWeEhaOptionsFlow()

    async def _async_dongle_answers(
        self,
        user_input: dict[str, Any],
        *,
        client: GoodWeModbusClient | None = None,
    ) -> bool:
        """Verify the dongle answers on Modbus TCP with a valid FC03 SOC read.

        Connect-level success alone is not enough: a TCP port can be open
        while nothing speaks Modbus, or a non-GoodWe device may return an
        out-of-range sentinel such as 0xFFFF. When ``client`` is provided
        (reconfigure with unchanged connection details), it is reused and
        left open to avoid opening a second socket on single-client dongles.
        """
        owns_client = client is None
        active_client = (
            client
            if client is not None
            else GoodWeModbusClient(
                user_input[CONF_HOST],
                user_input[CONF_PORT],
                user_input[CONF_UNIT_ID],
            )
        )
        try:
            if owns_client and not await active_client.connect():
                return False
            regs = await active_client.read_holding_registers(SOC_ADDRESS, 1)
            return SOC_MIN_PERCENT <= regs[0] <= SOC_MAX_PERCENT
        except GoodWeModbusError:
            return False
        finally:
            if owns_client:
                await active_client.close()

    @staticmethod
    def _schema(*, include_control: bool = False) -> probatio.Schema:
        fields: dict[Any, Any] = {
            probatio.Required(CONF_HOST): probatio.All(
                str, probatio.Strip, probatio.Length(min=1)
            ),
            probatio.Optional(CONF_PORT, default=DEFAULT_PORT): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1, max=65535)
            ),
            probatio.Optional(CONF_UNIT_ID, default=DEFAULT_UNIT_ID): probatio.All(
                probatio.Coerce(int), probatio.Range(min=1, max=247)
            ),
            # Ticket #43 (T18): single/three-phase selection. Single hides
            # the 20 S/T phase entities; three keeps them all (default —
            # existing entries without the key resolve to three too).
            # selector.SelectSelector validates AND serialises for the
            # UI form (same contract as cv.boolean for the control field).
            probatio.Optional(
                CONF_PHASE_SYSTEM, default=DEFAULT_PHASE_SYSTEM
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[PHASE_SYSTEM_SINGLE, PHASE_SYSTEM_THREE],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
        }
        if include_control:
            # Ticket #15: the control opt-in (default false) lives in
            # entry.data; flipping it reloads the entry, which spawns or
            # tears down the control surface (guarded write path + the
            # slot-table poll hook). The initial-setup form stays
            # connection-only: control is an explicit reconfigure decision.
            #
            # cv.boolean, NOT probatio.Boolean(): the latter is a bare
            # predicate function, and HA's form rendering serialises the
            # data_schema through probatio.to_field_list (with
            # cv.custom_serializer) — a bare function is not
            # serialisable, so every reconfigure form render died with
            # "Config flow could not be loaded: 500" while PHACC tests
            # (which never serialise) passed. cv.boolean has the same
            # (value) -> bool validation shape and serialises to
            # {'type': 'boolean'}. Regression test:
            # test_reconfigure_form_schema_serializes_for_ui.
            fields[probatio.Optional(CONF_ENABLE_CONTROL, default=False)] = cv.boolean
        return probatio.Schema(fields)


class GoodWeEhaOptionsFlow(OptionsFlowWithReload):
    """Options flow for independent fast and slow polling intervals."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure fast-tier and slow-tier poll intervals in seconds."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        options = self.config_entry.options
        schema = probatio.Schema(
            {
                probatio.Optional(
                    CONF_FAST_SCAN_INTERVAL,
                    default=options.get(CONF_FAST_SCAN_INTERVAL, FAST_SCAN_INTERVAL),
                ): probatio.All(
                    probatio.Coerce(int),
                    probatio.Range(
                        min=FAST_SCAN_INTERVAL_MIN,
                        max=FAST_SCAN_INTERVAL_MAX,
                    ),
                ),
                probatio.Optional(
                    CONF_SLOW_SCAN_INTERVAL,
                    default=options.get(CONF_SLOW_SCAN_INTERVAL, SLOW_SCAN_INTERVAL),
                ): probatio.All(
                    probatio.Coerce(int),
                    probatio.Range(
                        min=SLOW_SCAN_INTERVAL_MIN,
                        max=SLOW_SCAN_INTERVAL_MAX,
                    ),
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
