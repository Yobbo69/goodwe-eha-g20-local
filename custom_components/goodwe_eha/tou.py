"""TOU slot-table decode (ticket #16) — pure, library-level.

The GoodWe firmware exposes a time-of-use schedule as **8 groups x 6
registers @ 47547** (group N base = 47547 + (N-1)*6). Register facts are
field-verified on the live GW9.999K-EHA-G20 (vault A.4, 2026-12-22) and
settled in the 2026-12-22 grilling — do not relitigate here:

* +0 start time, +1 end time — high byte = hour, low byte = minute,
  **binary** (0x121F = 18:31, 0x1500 = 21:00).
* +2 mode word — high byte = **type byte** (ON ``0xF9`` / OFF ``0x06``
  for type-6 schedules; the field rule from the T7 lever tests is
  ``type_byte > 0x7F`` = armed), low byte = **days-of-week bitmask**
  (bit0 = Sun, ``0x7F`` = daily). Library encoding (ticket #17):
  disabled = raw type, enabled = ``255 - type`` — the lever words are
  derived (:attr:`SlotGroup.schedule_type` / :attr:`SlotGroup.on_word`
  / :attr:`SlotGroup.off_word`), never hardcoded as ``0xF9``.
* +3 param 1 — **S16, scale 0.1 %**; the sign is the direction
  (negative = charge, positive = discharge): ``0x0352`` = 850 =
  +85.0 %, ``0xFC18`` = -1000 = -100.0 %.
* +4 param 2 — target / cut-off battery SOC % (U16): a discharge slot's
  floor, a charge slot's target.
* +5 param 3 — months mask (``0x0FFF`` = all year; the live g1 reads
  ``0x1FFF`` — bit 12 is undocumented and stays visible, never dropped).

This module is library-level (no Home Assistant imports, mirroring
``control.py``) so the decode stays unit-testable. Decoding is
**lenient**: an out-of-range hour/minute word formats visibly instead of
raising — one garbage slot must never spend the slow tier's failure
budget or blank the other groups. The strict checks (register count,
uint16 range) live in :func:`decode_slot_table`.

Discovery rule (ticket #16): the watchdog keys on **window/structure
fields only** — the type byte (arm state) reflection is lagged (the app
and SEMS write it on a delay), so :func:`structure_key` deliberately
excludes it.
"""

from __future__ import annotations

from dataclasses import dataclass

from .const import (
    TOU_GROUPS_TOTAL,
    TOU_SLOT_REGISTERS,
    TOU_SLOT_TABLE_ADDRESS,
    TOU_TYPE_BYTE_OFFSET,
)

_UINT16_MAX = 0xFFFF


def type_byte_address(group_number: int) -> int:
    """The +2 mode-register address of one time group (the lever)."""
    return (
        TOU_SLOT_TABLE_ADDRESS
        + (group_number - 1) * TOU_SLOT_REGISTERS
        + TOU_TYPE_BYTE_OFFSET
    )

_DAY_NAMES = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
_MONTH_NAMES = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


def _s16(word: int) -> int:
    """Two's-complement 16-bit signed interpretation of one register."""
    return word - 0x10000 if word >= 0x8000 else word


def decode_time(word: int) -> str:
    """Decode a binary hour:minute word — high byte hour, low byte minute.

    Lenient by design: an out-of-range word (255:153) formats visibly
    instead of raising, so one garbage slot never blanks the table.
    """
    return f"{word >> 8:02d}:{word & 0xFF:02d}"


def decode_days(bits: int) -> str:
    """Decode the days-of-week bitmask (bit0 = Sun) to a label."""
    if bits == 0x7F:
        return "daily"
    if bits == 0:
        return "none"
    return ",".join(name for i, name in enumerate(_DAY_NAMES) if bits >> i & 1)


def decode_months(mask: int) -> str:
    """Decode the months mask (bits 0-11 = Jan..Dec) to a label.

    ``0x0FFF`` is "all year". Bits 12+ are undocumented on this firmware
    (the live g1 reads ``0x1FFF``) — they stay visible in the label
    instead of being silently dropped.
    """
    if mask == 0:
        return "none"
    months = [name for i, name in enumerate(_MONTH_NAMES) if mask >> i & 1]
    base = "all year" if len(months) == 12 else ",".join(months)
    extra = [i for i in range(12, 16) if mask >> i & 1]
    if extra:
        base += " + " + ", ".join(f"bit {i}" for i in extra) + " set"
    return base


@dataclass(frozen=True)
class SlotGroup:
    """One decoded TOU time group (6 raw registers + derived views).

    ``registers`` holds the raw words exactly as read — the summary,
    attributes and event payload are derived views, and the raw words
    ride along so a decode surprise stays forensicable.
    """

    number: int
    registers: tuple[int, ...]

    def __post_init__(self) -> None:
        if len(self.registers) != TOU_SLOT_REGISTERS:
            raise ValueError(
                f"group {self.number}: expected {TOU_SLOT_REGISTERS} "
                f"register(s), got {len(self.registers)}"
            )

    # --- raw word views -------------------------------------------------
    @property
    def start_word(self) -> int:
        return self.registers[0]

    @property
    def end_word(self) -> int:
        return self.registers[1]

    @property
    def mode_word(self) -> int:
        return self.registers[2]

    # --- decoded views ---------------------------------------------------
    @property
    def start(self) -> str:
        return decode_time(self.start_word)

    @property
    def end(self) -> str:
        return decode_time(self.end_word)

    @property
    def type_byte(self) -> int:
        return (self.mode_word >> 8) & 0xFF

    @property
    def week_bits(self) -> int:
        return self.mode_word & 0xFF

    @property
    def armed(self) -> bool:
        """Field rule from the T7 lever tests: type byte > 0x7F = ON.

        The encoding behind the rule is :attr:`schedule_type` (ticket
        #17): disabled = raw type, enabled = ``255 - type``.
        """
        return self.type_byte > 0x7F

    @property
    def schedule_type(self) -> int:
        """The library schedule type behind the type byte (ticket #17).

        Derivation: high byte ``<= 0x7F`` -> OFF, type = high;
        ``> 0x7F`` -> ON, type = ``255 - high``. This unit uses type 6
        (ON ``0xF9`` / OFF ``0x06``; the library treats 6 and -7 as the
        same schedule type). Edge: type 0 encodes ``0xFF`` enabled.
        """
        return (
            self.type_byte if self.type_byte <= 0x7F else 255 - self.type_byte
        )

    @property
    def on_word(self) -> int:
        """Mode word with the slot ARMED, week bits preserved.

        Derived from :attr:`schedule_type` — the #17 lever writes use
        this instead of a hardcoded ``0xF9`` high byte.
        """
        return ((255 - self.schedule_type) << 8) | self.week_bits

    @property
    def off_word(self) -> int:
        """Mode word with the slot DISARMED, week bits preserved."""
        return (self.schedule_type << 8) | self.week_bits

    @property
    def days_label(self) -> str:
        return decode_days(self.week_bits)

    @property
    def param1_raw(self) -> int:
        """S16 param 1 (0.1 % units); sign = direction."""
        return _s16(self.registers[3])

    @property
    def param1_pct(self) -> float:
        return self.param1_raw / 10.0

    @property
    def direction(self) -> str:
        if self.param1_raw < 0:
            return "charge"
        if self.param1_raw > 0:
            return "discharge"
        return "idle"

    @property
    def param2(self) -> int:
        """Target/cut-off battery SOC % (floor for discharge, target for charge)."""
        return self.registers[4]

    @property
    def months_mask(self) -> int:
        return self.registers[5]

    @property
    def months_label(self) -> str:
        return decode_months(self.months_mask)

    @property
    def configured(self) -> bool:
        """True when any of the six words is non-zero.

        Empty groups read all-zero on this unit (vault A.4: groups 3-8 =
        00:00-00:00, 0x00). "Any non-zero" is deliberately a superset of
        "non-empty window": a param-only or type-byte-only write still
        means the app touched the group, and hiding it would defeat the
        discovery watchdog.
        """
        return any(word != 0 for word in self.registers)

    # --- human views ------------------------------------------------------
    @property
    def summary(self) -> str:
        """State string: ``ON · 18:31–21:00 · daily · discharge 85% · floor 40%``."""
        arm = "ON" if self.armed else "OFF"
        window = f"{self.start}–{self.end}"
        if self.param1_raw != 0:
            power = f"{self.direction} {abs(self.param1_pct):g}%"
        else:
            power = "idle"
        role = {"discharge": "floor", "charge": "target"}.get(
            self.direction, "soc"
        )
        soc = f"{role} {self.param2}%"
        return f"{arm} · {window} · {self.days_label} · {power} · {soc}"

    @property
    def attributes(self) -> dict:
        """Extra state attributes: the full decoded view + raw words."""
        return {
            "group": self.number,
            "start": self.start,
            "end": self.end,
            "days": self.days_label,
            "week_bits": self.week_bits,
            "type_byte": self.type_byte,
            "armed": self.armed,
            "direction": self.direction,
            "param1_pct": self.param1_pct,
            "param2": self.param2,
            "months": self.months_label,
            "months_mask": self.months_mask,
            "registers": list(self.registers),
        }


def decode_slot_table(registers: list[int]) -> list[SlotGroup]:
    """Decode the full 48-word table (8 groups x 6) into SlotGroups.

    Strict where it matters (register count, uint16 range — a wrong-size
    or corrupt payload is a protocol error like any other), lenient on
    the decoded values (see :func:`decode_time`).
    """
    expected = TOU_GROUPS_TOTAL * TOU_SLOT_REGISTERS
    if len(registers) != expected:
        raise ValueError(
            f"expected {expected} registers, got {len(registers)}"
        )
    for word in registers:
        if not 0 <= word <= _UINT16_MAX:
            raise ValueError(f"register word out of uint16 range: {word}")
    return [
        SlotGroup(
            number=group + 1,
            registers=tuple(
                registers[group * TOU_SLOT_REGISTERS : (group + 1) * TOU_SLOT_REGISTERS]
            ),
        )
        for group in range(TOU_GROUPS_TOTAL)
    ]


def structure_key(group: SlotGroup) -> tuple:
    """Discovery diff key: window/structure fields ONLY.

    The type byte (arm state) is deliberately excluded — its reflection
    is lagged (ticket #16 design rule), so discovery must not key off
    it. Raw words + the S16 param keep the key lossless.
    """
    return (
        group.start_word,
        group.end_word,
        group.week_bits,
        group.param1_raw,
        group.param2,
        group.months_mask,
    )


def structure_payload(group: SlotGroup) -> dict:
    """JSON-safe decoded state for the ``tou_group_changed`` event."""
    return group.attributes