"""A minimal fake GoodWe dongle: Modbus TCP slave over a raw asyncio socket.

Speaks enough Modbus TCP to serve FC03 read-holding-registers from a seeded
register store (decimal addresses, as on the real device) and FC16
write-single-register (ticket #15 control path). Failure modes are
injectable so the integration's fail-safe behaviour can be exercised without
touching real hardware.

Frame layout (Modbus TCP ADU):
  MBAP header: transaction_id (2) | protocol_id (2, =0) | length (2) | unit_id (1)
  PDU:         function (1) | payload...

FC03 request PDU:  func=0x03 | address (2) | count (2)
FC03 success PDU:  func=0x03 | byte_count (1) | registers (2*count, big-endian)
FC03 exception:    func=0x83 | exception_code (1)   [2 = illegal data address]

FC16 request PDU:  func=0x10 | address (2) | quantity (2) | byte_count (1) | values
FC16 success PDU:  func=0x10 | address (2) | quantity (2)
FC16 exception:    func=0x90 | exception_code (1)

Write emulation (ticket #15 tests): ``write_mode`` selects the device
behaviour — "ok" stores the values, "exc" rejects with EXC2 (the device
refuses the write), "ignore" answers success but does NOT update the store
(the suspected SEMS/cloud-revert signature: the write never sticks). Every
FC16 received is recorded in ``received_writes`` so tests can assert the
v0.1.0 no-write promise (control off => zero write function codes).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

_LOGGER = logging.getLogger(__name__)

# Seed values field-verified on the physical device (2026-12-21,
# GoodWe "Third-Party EMS Protocol MODBUS" V1.1.1 decimal addresses).
# Multi-register values are seeded as unsigned 16-bit words, high word
# first (big-endian word order): e.g. battery power -504 W = 0xFFFF_FE08
# -> {35182: 0xFFFF, 35183: 0xFE08}.
#
# Ticket #4 (2026-12-21): the seed also covers every address of the
# extended slow-tier read plan so HA-level tests can set up against the
# fake dongle. Field-verified values where the 2026-12-21 probe
# recorded one; 0 where no observation was recorded (e.g. R-phase
# current/power, BMS 37006) — zero keeps the exact-address blocks
# readable without inventing observations.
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
    # Ticket #34: PV energy counters, field probe 2026-12-23 (U32 x0.1 kWh)
    35191: 0x0000,  # PV Energy-Total 2199.5 kWh, high word
    35192: 21995,  # PV Energy-Total 2199.5 kWh, low word (raw 21995 = 0x55EB)
    35193: 0x0000,  # PV Energy-Day 41.0 kWh, high word
    35194: 410,  # PV Energy-Day 41.0 kWh, low word (raw 410)
    # --- Ticket #36 (T15): expanded telemetry, field probe 2026-12-23 ---
    33006: 0x0000,  # max PV power 20000 W, high word (uint32)
    33007: 20000,  # max PV power 20000 W, low word
    35141: 0xFFFF,  # AC reactive power -537 var, high word (int32)
    35142: 0xFDE7,  # AC reactive power -537 var, low word (0xFFFFFDE7)
    35143: 0x0000,  # AC apparent power 2541 VA, high word (int32)
    35144: 2541,  # AC apparent power 2541 VA, low word
    35180: 3823,  # battery1 voltage 382.3 V (uint16 x0.1)
    35185: 0,  # warning code bitfield (0 = no warnings)
    35186: 9,  # safety country code (labels unconfirmed)
    35195: 0x0000,  # undocumented pair in widened 35191 x8 batch
    35196: 0x0000,  # undocumented pair in widened 35191 x8 batch
    35197: 0x0000,  # hour-total 1156 h, high word (uint32)
    35198: 1156,  # hour-total 1156 h, low word
    35345: 45,  # MPPT1 current 4.5 A (uint16 x0.1)
    35346: 46,  # MPPT2 current 4.6 A
    35347: 51,  # MPPT3 current 5.1 A
    35348: 0,  # MPPT4 current 0.0 A
    35353: 0xFFFF,  # phase R reactive power -537 var, high word (int32)
    35354: 0xFDE7,  # phase R reactive power -537 var, low word
    35355: 0x0000,  # phase S reactive power 0 (single-phase install)
    35356: 0x0000,  # phase S reactive power 0
    35357: 0x0000,  # phase T reactive power 0 (single-phase install)
    35358: 0x0000,  # phase T reactive power 0
    35359: 0x0000,  # phase R apparent power 2570 VA, high word (int32)
    35360: 2570,  # phase R apparent power 2570 VA, low word
    35361: 0x0000,  # phase S apparent power 0 (single-phase install)
    35362: 0x0000,  # phase S apparent power 0
    35363: 0x0000,  # phase T apparent power 0 (single-phase install)
    35364: 0x0000,  # phase T apparent power 0
    35365: 7140,  # ISO insulation RAW (unit ambiguity unresolved)
    # 35368 BMS temperature + 36003 connect-status reads retired
    # 2026-12-23 (#33 amended scope): seeds removed with the reads.
    36001: 0,  # RSSI RAW (LAN dongle has no WiFi radio)
    36010: 83,  # meter power factor R 0.083 (int16 x0.001)
    36011: 1000,  # meter power factor S 1.0 (single-phase zero-fill)
    36012: 1000,  # meter power factor T 1.0 (single-phase zero-fill)
    36013: 83,  # meter power factor total 0.083
    36014: 5001,  # meter frequency 50.01 Hz (uint16 x0.01)
    36033: 0xFFFF,  # meter total reactive power -540 var, high word (int32)
    36034: 0xFDE4,  # meter total reactive power -540 var, low word (0xFFFFFDE4)
    36041: 0x0000,  # meter total apparent power 733 VA, high word (int32)
    36042: 733,  # meter total apparent power 733 VA, low word
    10476: 0x0000,  # battery charge allowance RAW 270, high word (uint32)
    10477: 270,  # battery charge allowance RAW 270, low word
    10478: 0x0000,  # battery discharge allowance RAW 25650, high word
    10479: 25650,  # battery discharge allowance RAW 25650, low word
    # --- Ticket #39 (T16): energy-counter family, field probe 2026-12-23 ---
    # 35199/35202 day-sell/day-buy RETIRED 2026-12-23 (#33 amended
    # scope): values disagree with the GoodWe app and fail the
    # energy balance; the batch is still read for 35203..35211 and
    # these seeds keep the read honest, but they are never decoded.
    35199: 256,
    35200: 0,  # undocumented gap in the 35199 x13 batch (read, never decoded)
    35201: 727,  # undocumented gap in the 35199 x13 batch (read, never decoded)
    35202: 38,
    35203: 0x0000,  # load total 1379.4 kWh, high word (U32 x0.1)
    35204: 13794,  # load total 1379.4 kWh, low word (0x35E2)
    35205: 267,  # load day 26.7 kWh
    35206: 0x0000,  # charge total 898.9 kWh, high word
    35207: 8989,  # charge total 898.9 kWh, low word (0x231D)
    35208: 266,  # charge day 26.6 kWh
    35209: 0x0000,  # discharge total 872.7 kWh, high word
    35210: 8727,  # discharge total 872.7 kWh, low word (0x2217)
    35211: 67,  # discharge day 6.7 kWh
    # --- Ticket #40 (T17): inverter temperatures, field probe 2026-12-23 ---
    35174: 336,  # air temperature 33.6 C (S16 x0.1)
    35175: 509,  # module temperature 50.9 C
    35176: 423,  # heatsink temperature 42.3 C
    35137: 0x0000,  # inverter power 1496 W, high word (int32)
    35138: 0x05D8,  # inverter power 1496 W, low word
    # sign CONFIRMED 2026-12-21: +33 W = exporting (35139 positive).
    35139: 0x0000,  # grid exchange +33 W, high word (int32)
    35140: 0x0021,  # grid exchange +33 W, low word
    47612: 1,  # TOU mode enable
    # --- Ticket #4 slow-tier telemetry (field-verified 2026-12-21) ---
    35001: 16384,  # rated power RAW (implausible as W)
    35103: 896,  # PV1 voltage 89.6 V
    35104: 43,  # PV1 current 4.3 A
    35105: 0x0000,  # MPPT1 power 400 W, high word
    35106: 0x0190,  # MPPT1 power 400 W, low word
    35107: 3438,  # PV2 voltage 343.8 V
    35108: 47,  # PV2 current 4.7 A
    35109: 0x0000,  # MPPT2 power 1659 W, high word
    35110: 0x067B,  # MPPT2 power 1659 W, low word
    35111: 0x0000,  # PV3 voltage 0 (string 3 unused on this install)
    35112: 0x0000,  # PV3 current 0
    35113: 0x0000,  # MPPT3 power 543 W, high word
    35114: 0x021F,  # MPPT3 power 543 W, low word
    35115: 0x0000,  # PV4 voltage 0 (string 4 unused)
    35116: 0x0000,  # PV4 current 0
    35117: 0x0000,  # MPPT4 power 0 W, high word
    35118: 0x0000,  # MPPT4 power 0 W, low word
    35121: 2425,  # R phase voltage 242.5 V
    35122: 0,  # R phase current — no observation recorded; 0
    35123: 4997,  # R phase frequency 49.97 Hz
    35124: 0x0000,  # R phase power — no observation recorded; 0
    35125: 0x0000,
    35126: 0x0000,  # S phase voltage 0 (single-phase install)
    35127: 0x0000,  # S phase current 0
    35128: 0x0000,  # S phase frequency 0
    35129: 0x0000,  # S phase power 0
    35130: 0x0000,
    35131: 0x0000,  # T phase voltage 0
    35132: 0x0000,  # T phase current 0
    35133: 0x0000,  # T phase frequency 0
    35134: 0x0000,  # T phase power 0
    35135: 0x0000,
    35169: 0x0000,  # house load power 891 W (2026-12-21 morning probe;
    35170: 0x037B,  # PROMOTED x1 W 2026-12-22 on 1239/1051/1024 W evidence), high word
    35171: 0x0000,  # total load power RAW 137, high word
    35172: 0x0089,  # total load power RAW 137, low word
    # 36015/36017 float32 energy totals DEAD on this firmware (permanent
    # 0.00) — decode retired 2026-12-23 (#33); seeds stay only so
    # the still-read meter block answers without EXC2.
    36015: 0x0000,
    36016: 0x0000,
    36017: 0x0000,
    36018: 0x0000,
    36019: 0x0000,  # meter power R 0 W, high word (int32; no morning
    36020: 0x0000,  # observation recorded for R power — placeholder 0)
    36021: 0x0000,  # meter power S 0 W
    36022: 0x0000,
    36023: 0x0000,  # meter power T 0 W
    36024: 0x0000,
    36025: 0x0000,  # meter total power 79 W, high word (observed 0..79)
    36026: 0x004F,
    36052: 2440,  # meter voltage R 244.0 V
    36053: 0x0000,  # meter voltage S 0
    36054: 0x0000,  # meter voltage T 0
    36055: 11,  # meter current R 1.1 A
    36056: 0x0000,  # meter current S 0
    36057: 0x0000,  # meter current T 0
    37004: 471,  # BMS max charge current RAW (x0.1 plausible, unconfirmed)
    37005: 489,  # BMS max discharge current RAW
    37006: 0,  # reserved in the BMS block; no observation recorded
    37076: 942,  # BMS rated capacity RAW (9.42 vs 94.2 kWh unresolved)
    37080: 0xFFFF,  # BMS power FFFFF996 = -1642 W charge (PROMOTED S32 2026-12-22), high word
    37081: 0xF996,  # BMS power, low word
    # --- Ticket #5 config/status (field-observed 2026-12-21, vault
    # Appendix A.2/A.4; types per the official EMS map transcriptions,
    # see const.py citations). v1 ships no writable entity by default;
    # the opt-in control path (ticket #15) exercises FC16 writes against
    # the TOU slot type bytes seeded below. ---
    42000: 1,  # EMS mode A (1 = Auto/self-use)
    42001: 0x0000,  # EMS setpoint A 0 W, high word (uint32)
    42002: 0x0000,  # EMS setpoint A 0 W, low word
    42003: 1,  # export limit enable A (1 = Enabled)
    42004: 0x0000,  # export limit A 6000 W, high word (int32)
    42005: 0x1770,  # export limit A 6000 W, low word
    47000: 0,  # work-mode setting (0 = General/self-use)
    47505: 10,  # EMS fallback mode (10 = Keep last mode)
    47509: 1,  # export limit enable B (1 = Enabled)
    47510: 6000,  # export limit B 6000 W (int16)
    47511: 1,  # EMS mode B (1 = Auto/self-use)
    47512: 0,  # EMS setpoint B 0 W (uint16)
    47545: 0,  # fast-charge enable (0 = Disabled)
    47546: 100,  # fast-charge stop SOC 100 %
    # --- TOU slot table (field-verified 2026-12-22, live installation):
    # group 1 = evening discharge slot, group 2 = midday charge slot.
    # Layout per 6-register block: window start, window end, type+week
    # bits (high byte = ARM: 0xF9 ON / 0x06 OFF), p1 power, p2 floor,
    # months mask. Seeded so the opt-in control path (#15) and the
    # slot-table poll hook have a realistic readback region. ---
    47547: 0x121F,  # g1 window start 18:31
    47548: 0x1500,  # g1 window end 21:00
    47549: 0xF97F,  # g1 type byte ON, week bits all-days
    47550: 0x0352,  # g1 p1: +85.0 % discharge (0.1 %-of-rated scale)
    47551: 0x0028,  # g1 p2: SOC floor 40 %
    47552: 0x1FFF,  # g1 months mask
    47553: 0x0B01,  # g2 window start 11:01
    47554: 0x0F3B,  # g2 window end 15:59
    47555: 0x067F,  # g2 type byte OFF (vault A.4: 0x06 at rest), week bits all-days
    47556: 0xFC18,  # g2 p1: -100.0 % charge (S16, 0.1 % scale)
    47557: 0x0064,  # g2 p2: charge target 100 %
    47558: 0x0FFF,  # g2 months mask
    45350: 942,  # battery capacity config RAW (suspect mislabel, "Ah")
    45356: 5,  # battery min-SOC config 5 %
    # --- Ticket #5 diagnostic subset: the 35 addresses that MOVED during
    # the 2026-12-21 9-snapshot capture of the undocumented regions
    # (48901-49014, 60001-60255). Seeded with one observed sample each
    # (mode where one existed, else median) — these registers genuinely
    # move, so the seed is a placeholder, not a stable value. The ~330
    # static region addresses are deliberately NOT seeded (not polled).
    48920: 860,
    48921: 42,
    48922: 3519,
    48923: 38,
    48924: 1101,
    48925: 34,
    48928: 3864,
    48930: 2431,
    48933: 97,
    48936: 2426,
    48939: 96,
    48940: 2450,
    48943: 70,
    48946: 4,
    48947: 3,
    48949: 4166,
    48979: 2165,
    48980: 1611,
    48981: 1501,
    48982: 10000,
    48983: 10000,
    48985: 0,
    60072: 96,
    60073: 96,
    60080: 2426,
    60084: 1546,
    60086: 5000,
    60088: 2099,
    60090: 64307,
    60092: 64537,
    60095: 56392,
    60103: 486,
    60104: 504,
    60106: 315,
    60190: 0,
}

# Ticket #16: the slow tier reads the FULL 48-register TOU table
# (47547-47594) plus the two raw config registers. Empty groups 3-8 are
# seeded with explicit zeros — the real device answers unknown addresses
# EXC2, and "absent" vs "zero" must differ on the fake slave. 47606/47616:
# observed single-state (0 / 500); RAW-ONLY per the ticket #16 kill
# criteria (per-mille scale claimed by sources, never field-cross-checked).
FIELD_VERIFIED_REGISTERS.update({addr: 0 for addr in range(47559, 47595)})
FIELD_VERIFIED_REGISTERS[47606] = 0
FIELD_VERIFIED_REGISTERS[47616] = 500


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
        #: FC16 write behaviour: "ok" (store the values) | "exc" (EXC2
        #: rejection) | "ignore" (success response, store NOT updated —
        #: the SEMS-revert signature for verify-mismatch tests).
        self.write_mode = "ok"
        self.received_requests: list[tuple[int, int, int]] = []  # (unit, addr, count)
        self.received_writes: list[tuple[int, int, tuple[int, ...]]] = []  # (unit, addr, values)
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
                if writer.transport is not None:
                    writer.transport.abort()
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
                if func == 0x10:
                    response = self._fc16_response(unit_id, pdu)
                    if response is None:
                        # Silent mode: never answer; the write times out.
                        continue
                elif self.mode == "exc":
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
                        # Valid FC03 frame carrying ONE register (byte_count
                        # = 2). A 0-byte response is degenerate and some
                        # runners reject it as "no response" (timing race),
                        # leaving a pending transaction that errors at close;
                        # a real 1-register frame decodes cleanly everywhere.
                        # Tests must request >= 2 registers for this to be
                        # "fewer than requested".
                        response = bytes([0x03, 0x02, 0x00, 0x00])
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

    def _fc16_response(self, unit_id: int, pdu: bytes) -> bytes | None:
        """Handle an FC16 write frame; ``None`` means stay silent.

        Every write that reaches the device is recorded in
        ``received_writes`` FIRST — even when the mode then swallows or
        rejects it — so tests can assert both the no-write promise
        (control off => empty list) and retry counts.
        """
        address = int.from_bytes(pdu[1:3], "big")
        count = int.from_bytes(pdu[3:5], "big")
        values = tuple(
            int.from_bytes(pdu[6 + 2 * i : 8 + 2 * i], "big") for i in range(count)
        )
        self.received_writes.append((unit_id, address, values))
        if self.mode == "silent" or self.write_mode == "silent":
            return None
        if self.write_mode == "exc":
            # EXC2 illegal data address — the device refuses the write.
            return bytes([0x90, 0x02])
        if self.write_mode == "ok":
            for i, value in enumerate(values):
                self.registers[address + i] = value
        # write_mode == "ignore": success response, store untouched —
        # the SEMS/cloud-revert signature (write never sticks).
        return bytes([0x10]) + address.to_bytes(2, "big") + count.to_bytes(2, "big")
