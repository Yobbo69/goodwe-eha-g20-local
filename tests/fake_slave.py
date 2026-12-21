"""A minimal fake GoodWe dongle: Modbus TCP slave over a raw asyncio socket.

Speaks enough Modbus TCP to serve FC03 read-holding-registers from a seeded
register store (decimal addresses, as on the real device). Failure modes are
injectable so the integration's fail-safe behaviour can be exercised without
touching real hardware.

Frame layout (Modbus TCP ADU):
  MBAP header: transaction_id (2) | protocol_id (2, =0) | length (2) | unit_id (1)
  PDU:         function (1) | payload...

FC03 request PDU:  func=0x03 | address (2) | count (2)
FC03 success PDU:  func=0x03 | byte_count (1) | registers (2*count, big-endian)
FC03 exception:    func=0x83 | exception_code (1)   [2 = illegal data address]
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

_LOGGER = logging.getLogger(__name__)

# Seed values field-verified on the physical device (2026-12-21,
# GoodWe "Third-Party EMS Protocol MODBUS" V1.1.1 decimal addresses).
# Multi-register values are seeded as unsigned 16-bit words, high word
# first (big-endian word order): e.g. battery power -504 W = 0xFFFF_FFE0
# -> {35182: 0xFFFF, 35183: 0xFFE0}.
FIELD_VERIFIED_REGISTERS: dict[int, int] = {
    37007: 49,  # BMS SOC % — ticket-#1 tracer bullet, re-tiered slow (ticket #2)
    37008: 100,  # BMS SOH %
    35181: 0xFFD7,  # battery current -4.1 A (int16 x0.1: raw -41)
    35182: 0xFFFF,  # battery power -504 W, high word (int32, neg = charge)
    35183: 0xFE08,  # battery power -504 W, low word (0xFFFFFE08)
    35184: 3,  # battery mode (3 = charging)
    35187: 1,  # work mode (1 = on-grid)
    35301: 0x0000,  # PV power 2435 W, high word (uint32)
    35302: 0x0983,  # PV power 2435 W, low word
    35137: 0x0000,  # inverter power 1496 W, high word (int32)
    35138: 0x05D8,  # inverter power 1496 W, low word
    35139: 0x0000,  # grid exchange +33 W, high word (int32; sign pending)
    35140: 0x0021,  # grid exchange +33 W, low word
    47612: 1,  # TOU mode enable
}


class FakeGoodWeSlave:
    """Asyncio Modbus TCP server with a seeded register store.

    Usage::

        slave = FakeGoodWeSlave()
        await slave.start()
        ...  # point the integration at slave.host / slave.port
        slave.mode = "silent"   # inject failures
        await slave.stop()
    """

    def __init__(
        self,
        registers: dict[int, int] | None = None,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        self.registers = dict(
            FIELD_VERIFIED_REGISTERS if registers is None else registers
        )
        self.host = host
        self.port = port
        #: "ok" | "silent" (accept but never answer) | "drop" (close the
        #: connection on each request) | "exc" (answer FC03 with EXC2)
        self.mode = "ok"
        self.received_requests: list[tuple[int, int, int]] = []  # (unit, addr, count)
        self._server: asyncio.Server | None = None
        self._connections: set[asyncio.StreamWriter] = set()

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_client, self.host, self.port
        )
        sockname = self._server.sockets[0].getsockname()
        self.host, self.port = sockname[0], sockname[1]
        _LOGGER.debug("fake slave listening on %s:%s", self.host, self.port)

    async def stop(self) -> None:
        if self._server is None:
            return
        self._server.close()
        for writer in list(self._connections):
            with contextlib.suppress(Exception):
                writer.close()
        self._connections.clear()
        with contextlib.suppress(Exception):
            await self._server.wait_closed()
        self._server = None

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._connections.add(writer)
        try:
            while True:
                header = await reader.readexactly(7)
                length = int.from_bytes(header[4:6], "big")
                pdu = await reader.readexactly(length - 1)
                unit_id = header[6]
                func = pdu[0]
                if self.mode == "drop":
                    raise ConnectionResetError("injected drop")
                if self.mode == "exc":
                    # FC03 answered with an exception (EXC2 illegal data
                    # address), regardless of the requested function.
                    response = bytes([0x83, 0x02])
                elif func == 0x03:
                    address = int.from_bytes(pdu[1:3], "big")
                    count = int.from_bytes(pdu[3:5], "big")
                    self.received_requests.append((unit_id, address, count))
                    if self.mode == "silent":
                        # Never answer; the read simply times out.
                        continue
                    if self.mode == "short":
                        # Valid FC03 header with 0 register bytes.
                        response = bytes([0x03, 0x00])
                    else:
                        response = self._fc03_response(address, count)
                else:
                    response = bytes([func | 0x80, 0x01])  # illegal function
                transaction_id = header[0:2]
                # MBAP length field counts unit_id (1) + PDU.
                adu = (
                    transaction_id
                    + b"\x00\x00"
                    + ((len(response) + 1).to_bytes(2, "big"))
                    + bytes([unit_id])
                    + response
                )
                writer.write(adu)
                await writer.drain()
        except (ConnectionResetError, asyncio.IncompleteReadError, OSError):
            pass
        finally:
            self._connections.discard(writer)
            with contextlib.suppress(Exception):
                writer.close()

    def _fc03_response(self, address: int, count: int) -> bytes:
        values = []
        for i in range(count):
            addr = address + i
            if addr not in self.registers:
                # Exact addresses only on the real device; unknown ones
                # answer EXC2 rather than a misleading 0xFFFF fill.
                return bytes([0x83, 0x02])
            values.append(self.registers[addr])
        body = b"".join(v.to_bytes(2, "big") for v in values)
        return bytes([0x03, len(body)]) + body
