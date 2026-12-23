"""Pure register-decode helpers for GoodWe EMS protocol values.

All values are FC03 holding registers at decimal addresses. Multi-register
values follow the protocol's word order: **high word first** (big-endian,
"AB CD" per the GoodWe Third-Party EMS Protocol MODBUS V1.1.1 manual).

These functions are pure (registers in, value out) so the decode rules are
unit-testable without HA or a Modbus transport.
"""

from __future__ import annotations

import math
import struct

_UINT16_MAX = 0xFFFF


def _check_words(registers: list[int], expected: int) -> None:
    """Validate register count and 16-bit unsigned word range."""
    if len(registers) != expected:
        raise ValueError(
            f"expected {expected} register(s), got {len(registers)}"
        )
    for word in registers:
        if not 0 <= word <= _UINT16_MAX:
            raise ValueError(f"register word out of uint16 range: {word}")


def int32_signed(registers: list[int]) -> int:
    """Decode a signed 32-bit value from two registers, high word first.

    Two's complement: 0xFFFF_FE08 -> -504. Used for the signed power
    registers (battery power 35182, inverter power 35137, grid exchange
    35139).
    """
    _check_words(registers, 2)
    raw = (registers[0] << 16) | registers[1]
    if raw >= 0x8000_0000:
        raw -= 0x1_0000_0000
    return raw


def uint32(registers: list[int]) -> int:
    """Decode an unsigned 32-bit value from two registers, high word first.

    Used for PV total power (35301), which the official EMS map declares
    U32 — PV power is never negative.
    """
    _check_words(registers, 2)
    return (registers[0] << 16) | registers[1]


def uint16(registers: list[int]) -> int:
    """Decode a single unsigned 16-bit register, no scaling.

    Used for the ticket #5 config registers whose official type and
    scale 1 are confirmed map facts (47512 EMS setpoint B, 47546 fast-
    charge stop SOC, 45356 min-SOC config). Distinct from
    :func:`raw_value`, which documents an UNRESOLVED scale/meaning.
    """
    _check_words(registers, 1)
    return registers[0]


def uint16_scaled(registers: list[int], scale: float) -> float:
    """Decode a single unsigned 16-bit register and apply a scale factor.

    Used for U16 voltage, current, and frequency registers so a 0xFFFF
    fill sentinel yields 65535 * scale instead of masquerading as a tiny
    negative reading.
    """
    _check_words(registers, 1)
    return registers[0] * scale


def int16_scaled(registers: list[int], scale: float) -> float:
    """Decode a single signed 16-bit register and apply a scale factor.

    Battery current (35181) is int16 with a 0.1 A scale: raw -41 -> -4.1 A.
    """
    _check_words(registers, 1)
    raw = registers[0]
    if raw >= 0x8000:
        raw -= 0x1_0000
    return raw * scale


def int16_signed(registers: list[int]) -> int:
    """Decode a single signed 16-bit register, no scaling (two's complement).

    Used for the signed export-limit value B (47510, S16 W): the official
    map declares it signed, so a negative limit must decode negative.
    """
    _check_words(registers, 1)
    raw = registers[0]
    if raw >= 0x8000:
        raw -= 0x1_0000
    return raw


def int32_scaled(registers: list[int], scale: float) -> float:
    """Decode a signed 32-bit value (high word first) and apply a scale.

    Generic sibling of :func:`int32_signed` for the x0.1 family the
    ticket #4 decode types name; the signed power registers here are
    scale 1 and use :func:`int32_signed` directly.
    """
    return int32_signed(registers) * scale


def uint32_scaled(registers: list[int], scale: float) -> float:
    """Decode an unsigned 32-bit value (high word first) and apply a scale.

    Unsigned sibling of :func:`int32_scaled`; used for the PV energy
    counters (35191 E-Total / 35193 E-Day, U32 x0.1 kWh, ticket #34).
    Word-range validation follows the :func:`uint32` family contract
    (length check only).
    """
    return uint32(registers) * scale


def float32(registers: list[int]) -> float:
    """Decode an IEEE-754 binary32 value from two registers, high word first.

    Meter energy totals (36015 sell / 36017 buy) are declared float in
    the official GoodWe EMS map ("Energy-Total-Sell/Buy", RO float, 2
    registers). Big-endian word order is the protocol's universal rule
    ("Integer/Long/Floating: from high bit to low bits"). Non-finite
    payloads (e.g. the 0xFFFF_FFFF fill sentinel -> NaN) raise ValueError
    so Home Assistant's numeric state validator is never tripped.
    """
    _check_words(registers, 2)
    raw = (registers[0] << 16) | registers[1]
    value = struct.unpack(">f", raw.to_bytes(4, "big"))[0]
    if not math.isfinite(value):
        raise ValueError(f"non-finite float32 payload: 0x{raw:08X} ({value})")
    return value


def raw_value(registers: list[int], signed: bool = False) -> int:
    """RAW-ONLY passthrough (GLOSSARY): combine words per the protocol's
    confirmed facts only — register count, big-endian word order, and
    the official type's signedness — with NO scaling and no guessed
    meaning. Raw-only entities ship these integers as-is and document
    the unresolved scale/convention in the entity description.

    `signed` mirrors the official map's declared type (U16/S16/U32/
    S32); signedness is a protocol fact, scaling is not.
    """
    if len(registers) not in (1, 2):
        raise ValueError(
            f"expected 1 or 2 register(s), got {len(registers)}"
        )
    _check_words(registers, len(registers))
    if len(registers) == 1:
        raw = registers[0]
        limit = 0x8000
    else:
        raw = (registers[0] << 16) | registers[1]
        limit = 0x8000_0000
    if signed and raw >= limit:
        raw -= limit * 2
    return raw


def enum_label(code: int, mapping: dict[int, str]) -> str:
    """Map an enum register code to its label.

    Unknown codes (firmware drift, decode surprises) fall back to a label
    that embeds the raw code, so a bogus value is visible in the UI and
    logs instead of silently masquerading as a known mode.
    """
    label = mapping.get(code)
    if label is None:
        return f"unknown ({code})"
    return label