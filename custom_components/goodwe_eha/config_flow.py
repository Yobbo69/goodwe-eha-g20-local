"""Config flow for the GoodWe EHA G20 local Modbus integration.

On submit, the dongle is verified to answer on Modbus TCP (one exact-
address FC03 read through the same pymodbus client path the coordinator
uses) before the entry is accepted. Unit id and port default per
convention (247 / 502).
"""

from __future__ import annotations

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.data_entry_flow import FlowResultType

from .const import (
    CONF_HOST,
    CONF_PORT,
    CONF_UNIT_ID,
    DEFAULT_PORT,
    DEFAULT_UNIT_ID,
    DOMAIN,
    SOC_ADDRESS,
)
from .modbus import GoodWeModbusClient, GoodWeModbusError


class GoodWeEhaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for GoodWe EHA G20 (local Modbus)."""

    VERSION = 1

    async def async_step_user(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Handle the initial step: dongle host, port, unit id."""
        errors: dict[str, str] = {}
        if user_input is not None:
            # One dongle = one entry, keyed by host.
            await self.async_set_unique_id(user_input[CONF_HOST])
            self._abort_if_unique_id_configured()

            if not await self._async_dongle_answers(user_input):
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(
                    title=f"GoodWe EHA G20 ({user_input[CONF_HOST]})",
                    data=user_input,
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self._schema(),
            errors=errors,
        )

    async def _async_dongle_answers(self, user_input: dict) -> bool:
        """Verify the dongle answers on Modbus TCP with a real FC03 read.

        Connect-level success alone is not enough: a TCP port can be open
        while nothing speaks Modbus. One exact-address read of the SOC
        register proves the full path (transport + addressing) works.
        """
        client = GoodWeModbusClient(
            user_input[CONF_HOST],
            user_input[CONF_PORT],
            user_input[CONF_UNIT_ID],
        )
        try:
            if not await client.connect():
                return False
            await client.read_holding_registers(SOC_ADDRESS, 1)
            return True
        except GoodWeModbusError:
            return False
        finally:
            await client.close()

    @staticmethod
    def _schema() -> vol.Schema:
        return vol.Schema(
            {
                vol.Required(CONF_HOST): str,
                vol.Optional(CONF_PORT, default=DEFAULT_PORT): int,
                vol.Optional(CONF_UNIT_ID, default=DEFAULT_UNIT_ID): int,
            }
        )