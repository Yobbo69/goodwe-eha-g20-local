"""Config flow for the GoodWe EHA G20 local Modbus integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.data_entry_flow import FlowResultType

from .const import CONF_HOST, CONF_PORT, CONF_UNIT_ID, DEFAULT_PORT, DEFAULT_UNIT_ID, DOMAIN


class GoodWeEhaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for GoodWe EHA G20 (local Modbus)."""

    VERSION = 1

    async def async_step_user(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Handle the initial step: dongle host, port, unit id."""
        errors: dict[str, str] = {}
        if user_input is not None:
            # TODO: verify the dongle answers on Modbus TCP before accepting.
            return self.async_create_entry(
                title=f"GoodWe EHA G20 ({user_input[CONF_HOST]})",
                data=user_input,
            )

        return self.async_show_form(
            step_id="user",
            data_schema=self._schema(),
            errors=errors,
        )

    @staticmethod
    def _schema():
        import voluptuous as vol

        return vol.Schema(
            {
                vol.Required(CONF_HOST): str,
                vol.Optional(CONF_PORT, default=DEFAULT_PORT): int,
                vol.Optional(CONF_UNIT_ID, default=DEFAULT_UNIT_ID): int,
            }
        )