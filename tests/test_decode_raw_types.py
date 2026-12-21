"""Decode units for the ticket #4 register types.

New decode primitives the slow-tier telemetry needs (ticket #4):
- float32: IEEE-754 binary32, two registers, high word first (meter
  energy totals 36015/36017 are declared "float" in the official map).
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
    float32,
    int32_scaled,
    raw_value,
)


class TestFloat32:
    """float32 decode: two registers, high word first, IEEE-754 binary32.

    Meter energy totals (36015 sell / 36017 buy) are declared float in
    the official GoodWe EMS map ("Energy-Total-Sell/Buy, RO float, 2
    registers"). Field observation 2026-12-21: both read 0.0 and are
    NOT accumulating — the anomaly is flagged in entity attributes and
    docs/registers.md; the decode itself follows the official type.
    """

    def test_zero(self):
        # Field-observed meter energy totals: 0.0 / 0.0.
        assert float32([0x0000, 0x0000]) == 0.0

    def test_one(self):
        # 1.0 = 0x3F80_0000 in IEEE-754 binary32.
        assert float32([0x3F80, 0x0000]) == pytest.approx(1.0)

    def test_negative(self):
        # -2.5 = 0xC020_0000.
        assert float32([0xC020, 0x0000]) == pytest.approx(-2.5)

    def test_fractional_energy_value(self):
        # 123.456 kWh = 0x42F6_E979 (hand-computed binary32).
        assert float32([0x42F6, 0xE979]) == pytest.approx(123.456, rel=1e-3)

    def test_small_scale(self):
        # 0.01 = 0x3C23_D70A.
        assert float32([0x3C23, 0xD70A]) == pytest.approx(0.01, rel=1e-2)

    def test_high_word_first_not_swapped(self):
        # Word-order guard: swapping the words would yield a denormal
        # (~2.3e-41), nowhere near 1.0.
        assert float32([0x3F80, 0x0000]) == pytest.approx(1.0)

    @pytest.mark.parametrize(
        "words",
        [
            [0xFFFF, 0xFFFF],  # GoodWe fill sentinel -> NaN
            [0x7FC0, 0x0000],  # quiet NaN
            [0x7F80, 0x0000],  # +inf
            [0xFF80, 0x0000],  # -inf
        ],
    )
    def test_non_finite_payload_rejected(self, words):
        with pytest.raises(ValueError, match="non-finite"):
            float32(words)

    def test_wrong_register_count_rejected(self):
        with pytest.raises(ValueError):
            float32([0x3F80])
        with pytest.raises(ValueError):
            float32([0x3F80, 0x0000, 0x0000])

    def test_word_out_of_uint16_range_rejected(self):
        with pytest.raises(ValueError):
            float32([0x10000, 0x0000])
        with pytest.raises(ValueError):
            float32([0x0000, -1])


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