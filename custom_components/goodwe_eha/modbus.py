"""pymodbus transport for the GoodWe dongle (ADR-0002).

pymodbus owns MBAP transaction-id matching, timeouts and reconnection — we
never hand-roll a socket client. Read *strategy* stays ours: exact-address
FC03 batches only. FC04 is dead on this firmware and block walks mislead
(0xFFFF fills / EXC2), so nothing here ever walks a block.

Writes (ticket #15, opt-in control path) use FC16 single-register only —
the field-proven lever write (FC06 is rejected on the type-byte registers;
FC16 qty=1 is accepted and takes effect in seconds, ticket #14). Policy
around writes (whitelist, cooldown, budget, verify) lives in control.py,
not here: this module stays a thin transport.
"""

from __future__ import annotations

import asyncio
import logging

from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusException

_LOGGER = logging.getLogger(__name__)

# Modbus TCP client tuning. The fast tier is ~2 s, so a read must not
# linger: keep timeout within the poll interval and rely on the
# coordinator's 3-failure budget instead of client-level retries.
# pymodbus' transaction matching keeps the TCP stream desync hazard
# (see GLOSSARY) out of our hands.
DEFAULT_TIMEOUT_SECONDS = 2
DEFAULT_RETRIES = 0


class GoodWeModbusError(ModbusException):
    """Any failure talking to the dongle (connection, timeout, Modbus error)."""


class GoodWeTransportError(GoodWeModbusError):
    """Transport failure (connect, socket, timeout, short payload).

    Indicates the TCP stream may be dead or desynced, so closing and
    reconnecting the shared client is warranted.
    """


class GoodWeProtocolError(GoodWeModbusError):
    """Protocol/data failure (Modbus exception response, invalid payload).

    The TCP stream itself is still healthy; callers sharing the client
    must not tear down the socket for another tier's register error.
    """


class GoodWeModbusClient:
    """Thin async wrapper: connect, exact-address FC03 reads, FC16 writes, close."""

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
        self._lock = asyncio.Lock()

    async def connect(self) -> bool:
        """Open (or re-open) the TCP connection. True when connected."""
        async with self._lock:
            return await self._connect_unlocked()

    async def _connect_unlocked(self) -> bool:
        """Connect without acquiring the lock (caller must hold self._lock)."""
        client = self._client
        if client is None:
            client = AsyncModbusTcpClient(
                self._host,
                port=self._port,
                timeout=self._timeout,
                retries=self._retries,
                reconnect_delay=0,
            )
            self._client = client
        try:
            connected = await client.connect()
        except Exception as err:  # noqa: BLE001 — pymodbus raises varied errors
            _LOGGER.debug("connect to %s:%s failed: %s", self._host, self._port, err)
            self._close_unlocked()
            return False
        if not connected:
            self._close_unlocked()
        return connected

    async def close(self) -> None:
        """Tear the connection down (used by the fail-safe reconnect)."""
        async with self._lock:
            self._close_unlocked()

    def _close_unlocked(self) -> None:
        """Close the client synchronously (caller must hold self._lock)."""
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                _LOGGER.debug("error closing modbus client", exc_info=True)
            self._client = None

    @property
    def connected(self) -> bool:
        """True when the underlying pymodbus TCP client is connected."""
        return self._client is not None and self._client.connected

    async def read_holding_registers(self, address: int, count: int = 1) -> list[int]:
        """Read `count` holding registers at the exact decimal `address` (FC03).

        Raises GoodWeTransportError on connection/timeout/short-payload
        failures and GoodWeProtocolError on Modbus exception responses.
        Never falls back to other function codes or block reads.
        """
        async with self._lock:
            client = self._client
            if client is None or not client.connected:
                if not await self._connect_unlocked():
                    raise GoodWeTransportError(
                        f"could not connect to dongle at {self._host}:{self._port}"
                    )
                client = self._client
            if client is None:  # pragma: no cover — _connect_unlocked creates one
                raise GoodWeTransportError("no modbus client")
            try:
                response = await client.read_holding_registers(
                    address, count=count, device_id=self._unit_id
                )
            except Exception as err:
                raise GoodWeTransportError(
                    f"FC03 read @{address}x{count} failed: {err}"
                ) from err
            if response.isError():
                raise GoodWeProtocolError(
                    f"FC03 read @{address}x{count} error: {response}"
                )
            registers = list(response.registers)
            if len(registers) != count:
                raise GoodWeTransportError(
                    f"FC03 read @{address}x{count} returned {len(registers)} registers"
                )
            return registers

    async def write_register(self, address: int, value: int) -> None:
        """Write one U16 holding register via FC16 (write-single-register).

        FC16 with quantity=1 is the field-proven write path on this
        firmware: FC06 is rejected on the type-byte registers (vault A.5,
        ticket #14) while FC16 qty=1 is accepted and takes effect in
        seconds. Raises GoodWeTransportError on connection/timeout failures
        and GoodWeProtocolError on Modbus exception responses (the shared
        TCP stream stays healthy for the read tiers either way). Never uses
        any other function code.
        """
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 0xFFFF:
            raise GoodWeModbusError(f"register value out of U16 range: {value!r}")
        async with self._lock:
            client = self._client
            if client is None or not client.connected:
                if not await self._connect_unlocked():
                    raise GoodWeTransportError(
                        f"could not connect to dongle at {self._host}:{self._port}"
                    )
                client = self._client
            if client is None:  # pragma: no cover — _connect_unlocked creates one
                raise GoodWeTransportError("no modbus client")
            try:
                response = await client.write_registers(
                    address, [value], device_id=self._unit_id
                )
            except Exception as err:
                raise GoodWeTransportError(
                    f"FC16 write @{address}={value:#06x} failed: {err}"
                ) from err
            if response.isError():
                raise GoodWeProtocolError(
                    f"FC16 write @{address}={value:#06x} error: {response}"
                )
