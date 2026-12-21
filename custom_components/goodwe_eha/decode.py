"""Pure register-decode helpers for GoodWe EMS protocol values.

All values are FC03 holding registers at decimal addresses. Multi-register
values follow the protocol's word order: **high word first** (big-endian,
"AB CD" per the GoodWe Third-Party EMS Protocol MODBUS V1.1.1 manual).

These functions are pure (registers in, value out) so the decode rules are
unit-testable without HA or a Modbus transport.
"""

from __future__ import annotations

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

    Two's complement: 0xFFFF_FDA8 -> -504. Used for the signed power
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


def int16_scaled(registers: list[int], scale: float) -> float:
    """Decode a single signed 16-bit register and apply a scale factor.

    Battery current (35181) is int16 with a 0.1 A scale: raw -41 -> -4.1 A.
    """
    _check_words(registers, 1)
    raw = registers[0]
    if raw >= 0x8000:
        raw -= 0x1_0000
    return raw * scale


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