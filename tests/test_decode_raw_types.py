"""Decode units for the ticket #4 register types.

Decode primitives the slow-tier telemetry needs (ticket #4):
- int32_scaled: signed 32-bit x scale factor (generic sibling of
  int16_scaled; the ticket names "x0.1 int16/int32" decode types).
- raw_value: RAW-ONLY passthrough — the register word(s) combined per
  the confirmed protocol word order with NO scaling and NO sign
  assumption beyond the official type; the GLOSSARY's raw-only
  register rule ships these as raw integers with the uncertainty
  documented in the entity attributes and docs/registers.md.

Expected values below are hand-computed IEEE-754 / two's-complement
literals (independent of the implementation), not struct round-trips.
"""

from __future__ import annotations

import pytest

from custom_components.goodwe_eha.decode import (
    int32_scaled,
    raw_value,
)


class TestInt32Scaled:
    """int32 x scale: two registers high word first, signed, scaled.

    Generic sibling of int16_scaled for the ticket's "x0.1 int16/int32"
    decode types; the signed power registers in this ticket are scale 1
    (int32_signed covers them), the scaled variant exists for the
    x0.1-family completeness the ticket names.
    """

    def test_positive_x01(self):
        # 155.2 -> raw 1552 = 0x0000_0610.
        assert int32_scaled([0x0000, 0x0610], 0.1) == pytest.approx(155.2)

    def test_negative_x01(self):
        # -50.4 -> raw -504 = 0xFFFF_FE08 (field-verified battery power
        # seed uses -504 W; at x0.1 raw -504 -> -50.4).
        assert int32_scaled([0xFFFF, 0xFE08], 0.1) == pytest.approx(-50.4)

    def test_zero(self):
        assert int32_scaled([0x0000, 0x0000], 0.1) == pytest.approx(0.0)

    def test_scale_one_passthrough(self):
        assert int32_scaled([0x0000, 0x05D8], 1) == pytest.approx(1496)

    def test_most_negative(self):
        # -2^31 at x0.1 -> -214748364.8.
        assert int32_scaled([0x8000, 0x0000], 0.1) == pytest.approx(-214748364.8)

    def test_high_word_first_not_swapped(self):
        # 0x1234_5678 at scale 1 must not decode as 0x5678_1234.
        assert int32_scaled([0x1234, 0x5678], 1) == pytest.approx(0x12345678)

    def test_wrong_register_count_rejected(self):
        with pytest.raises(ValueError):
            int32_scaled([0x0001], 0.1)
        with pytest.raises(ValueError):
            int32_scaled([0x0001, 0x0002, 0x0003], 0.1)

    def test_word_out_of_uint16_range_rejected(self):
        with pytest.raises(ValueError):
            int32_scaled([0x10000, 0x0000], 0.1)


class TestRawValue:
    """RAW-ONLY passthrough: no scaling, no guessed meaning (GLOSSARY).

    Used for the raw-only registers: rated power 35001 (uint16,
    observed 16384 — implausible as W), load total 35171 (int32, never
    tracked load), BMS max currents 37004/37005 (uint16, observed
    471/489, state-dependent limits), BMS rated capacity 37076
    (uint16, observed 942/9420, suspect-mislabelled), and 45350
    capacity config. (35169 and 37080 were promoted to scaled entities
    2026-12-22 — two-state field evidence; the helper stays covered by
    the remaining raw set.) The helper applies ONLY the confirmed
    protocol facts (register count, word order, official signedness) —
    never a scale.
    """

    def test_single_word_passthrough(self):
        # Rated power 35001 observed raw 16384 = 0x4000.
        assert raw_value([0x4000]) == 16384

    def test_single_word_signed_official_type(self):
        # A raw-only register whose official type is signed (e.g. an
        # int16) keeps the official signedness — that is a protocol
        # fact, not a scale guess.
        assert raw_value([0xFFD7], signed=True) == -41

    def test_two_word_unsigned_official_type(self):
        # BMS power 37080: official type U32. Raw passthrough keeps
        # the unsigned 32-bit reading; the observed FFFFF996 is then
        # 4294965654 — the entity description flags that the signed
        # reading (-1642) is the plausible one and unconfirmed.
        assert raw_value([0xFFFF, 0xF996]) == 0xFFFF_F996

    def test_two_word_signed_official_type(self):
        # Load powers 35169/35171: official type S32, scale 1. The
        # raw-only flag is about the CONVENTION (which load the
        # register means), not the word order — signed decode per the
        # official type is a protocol fact.
        assert raw_value([0x0000, 0x037B], signed=True) == 891
        assert raw_value([0x0000, 0x0089], signed=True) == 137

    def test_negative_two_word_signed(self):
        # 0xFFFF_F996 signed = -1642 (two's complement; the ticket
        # context's "-1610" is an arithmetic slip — 2^32 - 0xFFFFF996
        # = 0x66A = 1642).
        assert raw_value([0xFFFF, 0xF996], signed=True) == -1642

    def test_zero(self):
        assert raw_value([0x0000]) == 0
        assert raw_value([0x0000, 0x0000], signed=True) == 0

    def test_wrong_register_count_rejected(self):
        with pytest.raises(ValueError):
            raw_value([])
        with pytest.raises(ValueError):
            raw_value([0x0001, 0x0002, 0x0003])

    def test_word_out_of_uint16_range_rejected(self):
        with pytest.raises(ValueError):
            raw_value([0x10000])
        with pytest.raises(ValueError):
            raw_value([0x0000, -1])