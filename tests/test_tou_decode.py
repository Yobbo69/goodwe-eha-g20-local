"""Ticket #16 — pure TOU slot-table decode (fake-slave/vault seam).

Seam: ``custom_components.goodwe_eha.tou`` — the pure decode layer for the
TOU slot table (8 groups x 6 registers @ 47547), the same pure-decode seam
tickets #4/#6 established for ``decode``. Expected values are the
field-verified literals from the live installation (vault A.4,
2026-12-22): group 1 = 18:31-21:00 daily discharge +85% floor 40,
group 2 = 11:01-15:59 daily charge -100% target 100, groups 3-8 empty.

Register facts (ticket #16 / vault A.4):
- +0 start time, +1 end time: high byte = hour, low byte = minute, BINARY
  (0x121F = 18:31, 0x1500 = 21:00).
- +2 mode word: high byte = type byte (ON 0xF9 / OFF 0x06 for type-6
  schedules; field rule: > 0x7F = armed), low byte = days-of-week bitmask
  (bit0 = Sun, 0x7F = daily).
- +3 param 1: S16, scale 0.1 % — sign = direction (negative = charge,
  positive = discharge): 0x0352 = 850 = +85.0 %, 0xFC18 = -1000 = -100.0 %.
- +4 param 2: target / cut-off battery SOC % (U16).
- +5 param 3: months mask (0x0FFF = all year; the live g1 reads 0x1FFF).
"""

from __future__ import annotations

import pytest

from custom_components.goodwe_eha.tou import (
    SlotGroup,
    decode_days,
    decode_months,
    decode_slot_table,
    decode_time,
    structure_key,
    structure_payload,
)

# Field-verified group-1 block (vault A.4 / live registers 47547-47552):
# 18:31-21:00, ON, daily, discharge +85.0 %, floor 40 %, months 0x1FFF.
G1_REGS = [0x121F, 0x1500, 0xF97F, 0x0352, 0x0028, 0x1FFF]
# Field-verified group-2 block (47553-47558): 11:01-15:59, OFF, daily,
# charge -100.0 %, target 100 %, months 0x0FFF.
G2_REGS = [0x0B01, 0x0F3B, 0x067F, 0xFC18, 0x0064, 0x0FFF]
# Empty group (groups 3-8 on this unit): 00:00-00:00, everything 0x00.
EMPTY_REGS = [0x0000] * 6


def full_table() -> list[int]:
    """The 48-register table: g1, g2 configured; groups 3-8 empty."""
    return G1_REGS + G2_REGS + EMPTY_REGS * 6


class TestDecodeTime:
    """Binary hour:minute words — high byte hour, low byte minute."""

    def test_field_verified_times(self):
        assert decode_time(0x121F) == "18:31"
        assert decode_time(0x1500) == "21:00"
        assert decode_time(0x0B01) == "11:01"
        assert decode_time(0x0F3B) == "15:59"

    def test_midnight_and_zero(self):
        assert decode_time(0x0000) == "00:00"
        assert decode_time(0x1740) == "23:64"  # lenient: visible garbage

    def test_lenient_out_of_range_not_raised(self):
        """A garbage word must not kill the tier — it stays visible."""
        assert decode_time(0xFF99) == "255:153"


class TestDecodeDays:
    """Days-of-week bitmask: bit0 = Sun, 0x7F = daily."""

    def test_daily(self):
        assert decode_days(0x7F) == "daily"

    def test_none(self):
        assert decode_days(0x00) == "none"

    def test_single_day_bit0_is_sunday(self):
        assert decode_days(0x01) == "Sun"
        assert decode_days(0x02) == "Mon"

    def test_multiple_days_join_in_week_order(self):
        # 0x7E = Mon..Sat (bit0 Sun clear).
        assert decode_days(0x7E) == "Mon,Tue,Wed,Thu,Fri,Sat"


class TestDecodeMonths:
    """Months mask: bits 0-11 = Jan..Dec; 0x0FFF = all year."""

    def test_all_year(self):
        assert decode_months(0x0FFF) == "all year"

    def test_extra_bits_stay_visible(self):
        """The live g1 mask reads 0x1FFF — bit 12 is undocumented; the
        label must not silently drop it."""
        label = decode_months(0x1FFF)
        assert "all year" in label
        assert "bit 12" in label or "unknown" in label.lower()

    def test_zero_months(self):
        assert decode_months(0x0000) == "none"

    def test_single_month(self):
        assert decode_months(0x0001) == "Jan"


class TestDecodeSlotTable:
    """48 words -> 8 SlotGroups with field-verified decodes."""

    def test_table_shape(self):
        groups = decode_slot_table(full_table())
        assert len(groups) == 8
        assert [g.number for g in groups] == [1, 2, 3, 4, 5, 6, 7, 8]

    def test_group1_field_verified(self):
        g1 = decode_slot_table(full_table())[0]
        assert g1.configured is True
        assert g1.start == "18:31"
        assert g1.end == "21:00"
        assert g1.week_bits == 0x7F
        assert g1.days_label == "daily"
        assert g1.type_byte == 0xF9
        assert g1.armed is True
        assert g1.param1_raw == 850  # S16
        assert g1.param1_pct == pytest.approx(85.0)
        assert g1.direction == "discharge"
        assert g1.param2 == 40
        assert g1.months_mask == 0x1FFF
        assert g1.registers == tuple(G1_REGS)

    def test_group2_field_verified_charge_negative(self):
        g2 = decode_slot_table(full_table())[1]
        assert g2.configured is True
        assert g2.start == "11:01"
        assert g2.end == "15:59"
        assert g2.param1_raw == -1000  # S16 two's complement
        assert g2.param1_pct == pytest.approx(-100.0)
        assert g2.direction == "charge"
        assert g2.param2 == 100
        assert g2.armed is False  # vault A.4: type byte 0x06 = OFF at rest

    def test_empty_groups_not_configured(self):
        groups = decode_slot_table(full_table())
        for g in groups[2:]:
            assert g.configured is False
            assert g.start == "00:00"
            assert g.end == "00:00"

    def test_wrong_register_count_rejected(self):
        with pytest.raises(ValueError):
            decode_slot_table(G1_REGS)  # 6, not 48

    def test_word_out_of_uint16_range_rejected(self):
        table = full_table()
        table[0] = 0x10000
        with pytest.raises(ValueError):
            decode_slot_table(table)

    def test_off_type_byte_not_armed(self):
        regs = list(G1_REGS)
        regs[2] = 0x067F  # OFF type byte, daily
        g1 = decode_slot_table(regs + EMPTY_REGS * 7)[0]
        assert g1.type_byte == 0x06
        assert g1.armed is False
        assert g1.configured is True  # window still configured


class TestSummary:
    """State string format: ON · 18:31–21:00 · daily · discharge 85% · floor 40%."""

    def test_group1_summary(self):
        g1 = decode_slot_table(full_table())[0]
        assert g1.summary == "ON · 18:31–21:00 · daily · discharge 85% · floor 40%"

    def test_group2_summary_charge(self):
        g2 = decode_slot_table(full_table())[1]
        assert g2.summary == "OFF · 11:01–15:59 · daily · charge 100% · target 100%"

    def test_off_prefix(self):
        regs = list(G1_REGS)
        regs[2] = 0x067F
        g1 = decode_slot_table(regs + EMPTY_REGS * 7)[0]
        assert g1.summary.startswith("OFF · ")

    def test_fractional_percent_keeps_decimal(self):
        regs = list(G1_REGS)
        regs[3] = 825  # +82.5 %
        g1 = decode_slot_table(regs + EMPTY_REGS * 7)[0]
        assert "discharge 82.5%" in g1.summary


class TestStructureKeyAndPayload:
    """Discovery keys on window/structure fields — NEVER the type byte
    (arm reflection is lagged; ticket #16 design rule)."""

    def test_key_ignores_type_byte(self):
        on = decode_slot_table(full_table())[0]
        regs = list(G1_REGS)
        regs[2] = 0x067F  # same structure, different arm state
        off = decode_slot_table(regs + EMPTY_REGS * 7)[0]
        assert structure_key(on) == structure_key(off)

    def test_key_differs_on_window_change(self):
        base = decode_slot_table(full_table())[0]
        regs = list(G1_REGS)
        regs[0] = 0x1230  # start 18:48 instead of 18:31
        changed = decode_slot_table(regs + EMPTY_REGS * 7)[0]
        assert structure_key(base) != structure_key(changed)

    def test_payload_is_json_safe_and_complete(self):
        import json

        g1 = decode_slot_table(full_table())[0]
        payload = structure_payload(g1)
        assert payload["group"] == 1
        assert payload["start"] == "18:31"
        assert payload["end"] == "21:00"
        assert payload["days"] == "daily"
        assert payload["direction"] == "discharge"
        assert payload["param1_pct"] == pytest.approx(85.0)
        assert payload["param2"] == 40
        # Raw words ride along for forensics.
        assert payload["registers"] == G1_REGS
        json.dumps(payload)  # must not raise

    def test_slot_group_is_frozen(self):
        g1 = SlotGroup(number=1, registers=tuple(G1_REGS))
        with pytest.raises(AttributeError):
            g1.number = 2  # type: ignore[misc]


class TestTypeByteEncoding:
    """Ticket #17: the library type-byte encoding — never hardcode 0xF9.

    Encoding (vault A.4 / 2026-12-22 grilling): disabled = raw type,
    enabled = 255 - type (this unit: type 6 -> ON 0xF9 / OFF 0x06; the
    library treats 6 and -7 as the same schedule type). Derivation:
    high byte <= 0x7F -> OFF with type = high; > 0x7F -> ON with
    type = 255 - high. The lever writes (#17 switches/service) must
    preserve the week bits and derive both words from this rule.
    """

    @staticmethod
    def _group(mode_word: int, number: int = 1) -> SlotGroup:
        """A group with the given mode word and otherwise-neutral regs."""
        return SlotGroup(
            number=number,
            registers=(0x121F, 0x1500, mode_word, 0x0352, 0x0028, 0x1FFF),
        )

    def test_off_seed_derives_type_and_both_words(self):
        g2 = SlotGroup(number=2, registers=tuple(G2_REGS))  # mode 0x067F
        assert g2.armed is False
        assert g2.schedule_type == 6
        assert g2.on_word == 0xF97F
        assert g2.off_word == 0x067F

    def test_on_seed_derives_type_and_both_words(self):
        g1 = SlotGroup(number=1, registers=tuple(G1_REGS))  # mode 0xF97F
        assert g1.armed is True
        assert g1.schedule_type == 6
        assert g1.off_word == 0x067F
        assert g1.on_word == 0xF97F

    def test_week_bits_are_preserved(self):
        g = self._group(0xF902)  # ON, Tue-only (bit1)
        assert g.schedule_type == 6
        assert g.on_word == 0xF902  # idempotent on the armed encoding
        assert g.off_word == 0x0602  # week bits ride along

    def test_non_six_type_is_not_hardcoded(self):
        """Type 3: ON word is 0xFC.. (255-3), NOT 0xF9.."""
        off = self._group(0x037F)
        assert off.schedule_type == 3
        assert off.on_word == 0xFC7F
        on = self._group(0xFC7F)
        assert on.armed is True
        assert on.schedule_type == 3
        assert on.off_word == 0x037F

    def test_type_zero_edge_encodes_255_when_enabled(self):
        """Documented edge: type 0 -> enabled byte 255 - 0 = 0xFF."""
        g = self._group(0x007F)
        assert g.schedule_type == 0
        assert g.on_word == 0xFF7F
        assert g.off_word == 0x007F

    def test_encoding_round_trips_for_every_type(self):
        """The type derived from the ON word equals the OFF word's type."""
        for raw_type in range(0, 0x80):
            off = self._group((raw_type << 8) | 0x7F)
            on = self._group(((255 - raw_type) << 8) | 0x7F)
            assert off.schedule_type == raw_type
            assert on.schedule_type == raw_type
            assert off.on_word == on.mode_word
            assert on.off_word == off.mode_word
