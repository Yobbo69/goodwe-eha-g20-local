"""Shared helpers for the GoodWe EHA G20 test suite."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from pymodbus.exceptions import ModbusIOException
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.goodwe_eha.const import (
    CONF_ENABLE_CONTROL,
    CONF_HOST,
    CONF_PHASE_SYSTEM,
    CONF_PORT,
    CONF_UNIT_ID,
    DEFAULT_UNIT_ID,
    DOMAIN,
)
from custom_components.goodwe_eha.coordinator import GoodWeEhaCoordinator
from custom_components.goodwe_eha.modbus import GoodWeModbusClient

from .fake_slave import FakeGoodWeSlave

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPONENT_DIR = REPO_ROOT / "custom_components" / DOMAIN
BATTERY_MODEL = "GW9.0-BAT-D-G20"
INVERTER_MODEL = "GW9.999K-EHA-G20"


def json_loads_strings() -> dict[str, Any]:
    """Load custom_components/goodwe_eha/strings.json regardless of CWD."""
    return json.loads((COMPONENT_DIR / "strings.json").read_text(encoding="utf-8"))


class Dongle:
    """Fake dongle + everything created against it, with tidy teardown.

    Closes every client/coordinator it handed out before stopping the slave
    so PHACC sees a clean event loop.
    """

    def __init__(self) -> None:
        self.slave = FakeGoodWeSlave()
        self._clients: list[GoodWeModbusClient] = []
        self._coordinators: list[GoodWeEhaCoordinator] = []

    @property
    def host(self) -> str:
        return self.slave.host

    @property
    def port(self) -> int:
        return self.slave.port

    def entry(
        self,
        *,
        state: ConfigEntryState = ConfigEntryState.SETUP_IN_PROGRESS,
        enable_control: bool = False,
    ) -> MockConfigEntry:
        """Build a MockConfigEntry pointed at this fake slave."""
        data: dict[str, Any] = {
            CONF_HOST: self.host,
            CONF_PORT: self.port,
            CONF_UNIT_ID: DEFAULT_UNIT_ID,
        }
        if enable_control:
            # Ticket #15: the control opt-in lives in entry.data; the key
            # is only present when opted in (default entries stay
            # byte-identical to the pre-#15 shape).
            data[CONF_ENABLE_CONTROL] = True
        return MockConfigEntry(
            domain=DOMAIN,
            unique_id=self.host,
            data=data,
            state=state,
        )

    def client(self, **kwargs: Any) -> GoodWeModbusClient:
        """Client pointed at the fake slave with short test timeouts."""
        kwargs.setdefault("timeout", 0.3)
        kwargs.setdefault("retries", 0)
        made = GoodWeModbusClient(
            self.host, port=self.port, unit_id=DEFAULT_UNIT_ID, **kwargs
        )
        self._clients.append(made)
        return made

    def coordinator(
        self, hass: Any, client: GoodWeModbusClient | None = None, **kwargs: Any
    ) -> GoodWeEhaCoordinator:
        """Coordinator bound to a mock config entry, pointed at the slave."""
        kwargs.setdefault("backoff_base", 0.05)
        kwargs.setdefault("backoff_max", 0.2)
        made = GoodWeEhaCoordinator(
            hass,
            client if client is not None else self.client(),
            config_entry=self.entry(),
            **kwargs,
        )
        self._coordinators.append(made)
        return made

    async def start(self) -> None:
        await self.slave.start()

    async def close(self) -> None:
        for coordinator in self._coordinators:
            await coordinator.async_shutdown()
        for client in self._clients:
            try:
                await client.close()
            except ModbusIOException:
                # The fake injects timeouts/failures; a transaction left
                # pending when the client closes fires "Unknown response".
                # That is expected teardown noise, not a test failure.
                pass
        await self.slave.stop()
        # Let any cancelled background tasks finish so PHACC sees a clean loop.
        await asyncio.sleep(0)
        await asyncio.sleep(0)


async def setup_entry(
    hass: Any,
    dongle: Dongle,
    *,
    enable_control: bool = False,
    phase_system: str | None = None,
) -> MockConfigEntry:
    """Add and set up a config entry pointed at the fake dongle.

    ``phase_system`` (ticket #43): when given, stored on the entry data;
    ``None`` leaves the key absent, mirroring pre-#43 entries.
    """
    data: dict[str, Any] = {
        CONF_HOST: dongle.host,
        CONF_PORT: dongle.port,
        CONF_UNIT_ID: DEFAULT_UNIT_ID,
    }
    if enable_control:
        data[CONF_ENABLE_CONTROL] = True
    if phase_system is not None:
        data[CONF_PHASE_SYSTEM] = phase_system
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=dongle.host,
        data=data,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
