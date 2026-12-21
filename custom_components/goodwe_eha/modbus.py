"""pymodbus transport for the GoodWe dongle (ADR-0002).

pymodbus owns MBAP transaction-id matching, timeouts and reconnection — we
never hand-roll a socket client. Read *strategy* stays ours: exact-address
FC03 batches only. FC04 is dead on this firmware and block walks mislead
(0xFFFF fills / EXC2), so nothing here ever walks a block.
"""

from __future__ import annotations

import logging

from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusException

_LOGGER = logging.getLogger(__name__)

# Modbus TCP client tuning. The fast tier is ~2 s, so a read must not
# linger: short timeout, minimal retries. pymodbus' transaction matching
# keeps the TCP stream desync hazard (see GLOSSARY) out of our hands.
DEFAULT_TIMEOUT_SECONDS = 3
DEFAULT_RETRIES = 1


class GoodWeModbusError(ModbusException):
    """Any failure talking to the dongle (connection, timeout, Modbus error)."""


class GoodWeModbusClient:
    """Thin async wrapper: connect, exact-address FC03 reads, close."""

    def __init__(
        self,
        host: str,
        port: int,
        unit_id: int,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        retries: int = DEFAULT_RETRIES,
    ) -> None:
        """Store connection parameters; the pymodbus client is created lazily
        on first connect (pymodbus 3.x requires a running event loop)."""
        self._host = host
        self._port = port
        self._unit_id = unit_id
        self._timeout = timeout
        self._retries = retries
        self._client: AsyncModbusTcpClient | None = None

    async def connect(self) -> bool:
        """Open (or re-open) the TCP connection. True when connected."""
        client = self._client
        if client is None:
            client = AsyncModbusTcpClient(
                self._host,
                port=self._port,
                timeout=self._timeout,
                retries=self._retries,
            )
            self._client = client
        try:
            return await client.connect()
        except Exception as err:  # noqa: BLE001 — pymodbus raises varied errors
            _LOGGER.debug("connect to %s:%s failed: %s", self._host, self._port, err)
            return False

    async def close(self) -> None:
        """Tear the connection down (used by the fail-safe reconnect)."""
        if self._client is not None:
            try:
                await self._client.close()
            except Exception:  # noqa: BLE001 — closing must never raise
                _LOGGER.debug("error closing modbus client", exc_info=True)
            self._client = None

    @property
    def connected(self) -> bool:
        return self._client is not None and self._client.connected

    async def read_holding_registers(self, address: int, count: int = 1) -> list[int]:
        """Read `count` holding registers at the exact decimal `address` (FC03).

        Raises GoodWeModbusError on any failure (not connected, timeout,
        Modbus exception response). Never falls back to other function
        codes or block reads.
        """
        client = self._client
        if client is None or not client.connected:
            if not await self.connect():
                raise GoodWeModbusError(
                    f"could not connect to dongle at {self._host}:{self._port}"
                )
            client = self._client
        if client is None:  # pragma: no cover — connect() always creates one
            raise GoodWeModbusError("no modbus client")
        try:
            response = await client.read_holding_registers(
                address, count=count, device_id=self._unit_id
            )
        except Exception as err:  # noqa: BLE001 — pymodbus raises varied errors
            raise GoodWeModbusError(f"FC03 read @{address}x{count} failed: {err}") from err
        if response.isError():
            raise GoodWeModbusError(f"FC03 read @{address}x{count} error: {response}")
        return list(response.registers)