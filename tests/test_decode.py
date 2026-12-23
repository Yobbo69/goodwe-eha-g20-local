"""Unit tests for the register-decode helpers (pure functions, no HA).

Seam: ``custom_components.goodwe_eha.decode`` — the pure decoding layer the
coordinators use to turn raw FC03 register words into telemetry values.
Register facts: GoodWe "Third-Party EMS Protocol MODBUS" V1.1.1 (decimal
addresses, FC03 holding registers, big-endian word order — high word first).
"""

from __future__ import annotations

import pytest

from custom_components.goodwe_eha.const import (
    BATTERY_MODES,
    EMS_FALLBACK_MODES,
    EMS_MODES,
    ENABLED_DISABLED,
    ON_OFF,
    WORK_MODES,
    WORK_MODE_SETTINGS,
)
from custom_components.goodwe_eha.decode import (
    enum_label,
    int16_scaled,
    int16_signed,
    int32_signed,
    uint16,
    uint16_scaled,
    uint32,
    uint32_scaled,
)


class TestInt32Signed:
    """int32 decode: two registers, high word first, signed two's complement."""

    def test_positive_value(self):
        # 1496 W = 0x0000_05D8 (field-observed inverter power seed).
        assert int32_signed([0x0000, 0x05D8]) == 1496

    def test_negative_value_field_verified(self):
        # Field-observed battery power while charging (negative = charge):
        # -504 W = 0xFFFFFE08, -600 W = 0xFFFFFDA8, -713 W = 0xFFFFFD37.
        assert int32_signed([0xFFFF, 0xFE08]) == -504
        assert int32_signed([0xFFFF, 0xFDA8]) == -600
        assert int32_signed([0xFFFF, 0xFD37]) == -713

    def test_most_negative(self):
        assert int32_signed([0x8000, 0x0000]) == -(2**31)

    def test_most_positive(self):
        assert int32_signed([0x7FFF, 0xFFFF]) == 2**31 - 1

    def test_zero(self):
        assert int32_signed([0x0000, 0x0000]) == 0

    def test_high_word_first_not_swapped(self):
        # 0x1234_5678 must NOT decode as 0x5678_1234 (word-order guard).
        assert int32_signed([0x1234, 0x5678]) == 0x12345678

    def test_wrong_register_count_rejected(self):
        with pytest.raises(ValueError):
            int32_signed([0x0001])
        with pytest.raises(ValueError):
            int32_signed([0x0001, 0x0002, 0x0003])

    def test_word_out_of_uint16_range_rejected(self):
        with pytest.raises(ValueError):
            int32_signed([0x10000, 0x0000])
        with pytest.raises(ValueError):
            int32_signed([0x0000, -1])

class TestUint32:
    """uint32 decode: two registers, high word first, unsigned.

    PV total power (35301) is U32 per the official EMS map — PV power is
    never negative, but the two-register word order still matters.
    """

    def test_field_verified_pv_power(self):
        # 2435 W = 0x0000_0983 (field-observed PV power seed).
        assert uint32([0x0000, 0x0983]) == 2435

    def test_large_value_above_uint16(self):
        # 100000 W = 0x0001_86A0 — needs both registers.
        assert uint32([0x0001, 0x86A0]) == 100000

    def test_max(self):
        assert uint32([0xFFFF, 0xFFFF]) == 0xFFFF_FFFF

    def test_zero(self):
        assert uint32([0x0000, 0x0000]) == 0

    def test_high_word_first_not_swapped(self):
        assert uint32([0x0001, 0x0002]) == 0x0001_0002

    def test_wrong_register_count_rejected(self):
        with pytest.raises(ValueError):
            uint32([0x0001, 0x0002, 0x0003])

    def test_word_out_of_uint16_range_rejected(self):
        with pytest.raises(ValueError):
            uint32([0x10000, 0x0000])


class TestInt16Scaled:
    """int16 x0.1 decode: single register, signed, scaled.

    Battery current (35181) is int16 with a 0.1 A scale — field-observed
    -4.1 A while charging.
    """

    def test_field_verified_negative_current(self):
        # -4.1 A -> raw -41 -> 0xFFD7.
        assert int16_scaled([0xFFD7], 0.1) == pytest.approx(-4.1)

    def test_positive_current(self):
        # +10.0 A -> raw 100 -> 0x0064.
        assert int16_scaled([0x0064], 0.1) == pytest.approx(10.0)

    def test_zero(self):
        assert int16_scaled([0x0000], 0.1) == pytest.approx(0.0)

    def test_most_negative(self):
        # -3276.8 A at x0.1 (raw -32768).
        assert int16_scaled([0x8000], 0.1) == pytest.approx(-3276.8)

    def test_scale_one_passthrough(self):
        assert int16_scaled([0x0005], 1) == pytest.approx(5)

    def test_wrong_register_count_rejected(self):
        with pytest.raises(ValueError):
            int16_scaled([0x0001, 0x0002], 0.1)

    def test_word_out_of_uint16_range_rejected(self):
        with pytest.raises(ValueError):
            int16_scaled([0x10000], 0.1)


class TestEnumLabel:
    """Enum decode: code -> label with an explicit unknown-code fallback.

    Battery mode (35184): 0 none, 1 standby, 2 discharging, 3 charging.
    Work mode (35187): 0 wait, 1 on-grid, 2 off-grid, 3 fault, 4 flash
    (upgrade), 5 power-on self-check (official EMS map).
    """

    def test_battery_mode_map(self):
        assert enum_label(3, BATTERY_MODES) == "charging"
        assert enum_label(2, BATTERY_MODES) == "discharging"
        assert enum_label(1, BATTERY_MODES) == "standby"
        assert enum_label(0, BATTERY_MODES) == "none"

    def test_work_mode_map_field_verified(self):
        # Field-observed value 1 = on-grid.
        assert enum_label(1, WORK_MODES) == "on-grid"
        assert enum_label(0, WORK_MODES) == "wait"
        assert enum_label(5, WORK_MODES) == "power-on self-check"

    def test_unknown_code_fallback_includes_raw_code(self):
        label = enum_label(42, BATTERY_MODES)
        assert "42" in label
        assert label != "charging"

    def test_unknown_code_fallback_is_deterministic(self):
        assert enum_label(99, WORK_MODES) == enum_label(99, WORK_MODES)

    def test_maps_match_official_documentation(self):
        assert BATTERY_MODES == {0: "none", 1: "standby", 2: "discharging", 3: "charging"}
        assert WORK_MODES == {
            0: "wait",
            1: "on-grid",
            2: "off-grid",
            3: "fault",
            4: "flash (upgrade)",
            5: "power-on self-check",
        }


class TestUint16Scaled:
    """uint16 x scale decode: single register, unsigned, scaled."""

    def test_voltage_and_frequency_scales(self):
        assert uint16_scaled([2425], 0.1) == pytest.approx(242.5)
        assert uint16_scaled([4997], 0.01) == pytest.approx(49.97)

    def test_high_bit_stays_positive(self):
        assert uint16_scaled([0x8000], 0.1) == pytest.approx(3276.8)
        assert uint16_scaled([0xFFFF], 0.1) == pytest.approx(6553.5)

    def test_wrong_register_count_rejected(self):
        with pytest.raises(ValueError):
            uint16_scaled([0x0001, 0x0002], 0.1)

    def test_word_out_of_uint16_range_rejected(self):
        with pytest.raises(ValueError):
            uint16_scaled([0x10000], 0.1)
        with pytest.raises(ValueError):
            uint16_scaled([-1], 0.1)


class TestUint16:
    """uint16 decode: single register, unsigned, NO scaling (ticket #6).

    Used for the ticket #5 config registers whose official type and
    scale 1 are confirmed map facts: 47512 EMS power set B (observed
    0 W), 47546 fast-charge stop SOC (observed 100 %), 45356 min-SOC
    config (observed 5 %). Distinct from raw_value, which documents an
    UNRESOLVED scale/meaning.
    """

    def test_field_verified_config_values(self):
        # Observed on-device 2026-12-21 (vault Appendix A.2/A.4):
        # 47546 = 100 %, 45356 = 5 %, 47512 = 0 W.
        assert uint16([100]) == 100
        assert uint16([5]) == 5
        assert uint16([0]) == 0

    def test_zero(self):
        assert uint16([0x0000]) == 0

    def test_max(self):
        assert uint16([0xFFFF]) == 0xFFFF

    def test_high_bit_stays_positive(self):
        # Unsigned: 0x8000 is 32768, never -32768.
        assert uint16([0x8000]) == 0x8000

    def test_wrong_register_count_rejected(self):
        with pytest.raises(ValueError):
            uint16([])
        with pytest.raises(ValueError):
            uint16([0x0001, 0x0002])

    def test_word_out_of_uint16_range_rejected(self):
        with pytest.raises(ValueError):
            uint16([0x10000])
        with pytest.raises(ValueError):
            uint16([-1])


class TestInt16Signed:
    """int16 signed decode: single register, two's complement, no scaling.

    Used for 47510 export-limit value B (S16 W per the official map).
    Field observation 2026-12-21: 6000 W. The negative branch is
    protocol-derived (S16 is declared signed); the owner has not yet
    exercised an export-limit change on hardware (#5 soft note), so
    the negative case is asserted from the two's-complement definition,
    not from a field observation.
    """

    def test_field_verified_export_limit_b(self):
        # 47510 observed 6000 W = 0x1770.
        assert int16_signed([0x1770]) == 6000

    def test_negative_two_complement(self):
        # -6000 = 0xFFFF_E8B0 -> high bit set -> two's complement.
        assert int16_signed([(-6000) & 0xFFFF]) == -6000

    def test_most_negative(self):
        assert int16_signed([0x8000]) == -(2**15)

    def test_most_positive(self):
        assert int16_signed([0x7FFF]) == 2**15 - 1

    def test_zero(self):
        assert int16_signed([0x0000]) == 0

    def test_wrong_register_count_rejected(self):
        with pytest.raises(ValueError):
            int16_signed([])
        with pytest.raises(ValueError):
            int16_signed([0x0001, 0x0002])

    def test_word_out_of_uint16_range_rejected(self):
        with pytest.raises(ValueError):
            int16_signed([0x10000])
        with pytest.raises(ValueError):
            int16_signed([-1])


class TestEnumLabelTicket5Maps:
    """enum_label over the ticket #5 config/status maps (ticket #6).

    Field-observed codes 2026-12-21 (vault Appendix A.2/A.4; labels per
    the mbmap rev 4 / voltrus V1.1.1 transcriptions cited in const.py).
    Owner field-test 2026-12-22 (#5 closure): NO unknown enum values
    observed on this hardware — every observed code resolved to a label.
    """

    def test_field_observed_codes(self):
        assert enum_label(1, EMS_MODES) == "Auto (self-use)"  # 42000/47511
        assert enum_label(1, ENABLED_DISABLED) == "Enabled"  # 42003/47509
        assert enum_label(0, ENABLED_DISABLED) == "Disabled"  # 47545
        assert enum_label(10, EMS_FALLBACK_MODES) == "Keep last mode"  # 47505
        assert enum_label(0, WORK_MODE_SETTINGS) == "General (self-use)"  # 47000
        assert enum_label(1, ON_OFF) == "On"  # 47612

    def test_unknown_code_fallback_format(self):
        # The fallback must embed the raw code so a diverging firmware
        # enum stays visible instead of masquerading as a known mode.
        assert enum_label(99, EMS_MODES) == "unknown (99)"
        assert enum_label(42, ON_OFF) == "unknown (42)"

    @pytest.mark.parametrize(
        "mapping",
        [
            BATTERY_MODES,
            WORK_MODES,
            EMS_MODES,
            ENABLED_DISABLED,
            ON_OFF,
            EMS_FALLBACK_MODES,
            WORK_MODE_SETTINGS,
        ],
    )
    def test_unknown_fallback_over_every_shipped_map(self, mapping):
        """Every enum map in the integration renders the same fallback."""
        label = enum_label(0xDEAD, mapping)
        assert label == f"unknown ({0xDEAD})"
        assert hex(0xDEAD) not in label  # decimal code, not hex

    def test_maps_match_official_documentation(self):
        # Ticket #5 enum tables as cited in const.py (mbmap rev 4 +
        # voltrus V1.1.1 agreement on the codes they list).
        assert EMS_MODES[0x0001] == "Auto (self-use)"
        assert EMS_MODES[0x00FF] == "Stopped"
        assert len(EMS_MODES) == 13
        assert ENABLED_DISABLED == {0: "Disabled", 1: "Enabled"}
        assert ON_OFF == {0: "Off", 1: "On"}
        assert EMS_FALLBACK_MODES == {2: "Shut down", 3: "Self-use", 10: "Keep last mode"}
        assert WORK_MODE_SETTINGS[0] == "General (self-use)"
        assert len(WORK_MODE_SETTINGS) == 6


class TestUint32Scaled:
    """uint32 decode with scale: two registers, high word first, x scale."""

    def test_applies_scale(self):
        assert uint32_scaled([0, 410], 0.1) == pytest.approx(41.0)
        assert uint32_scaled([0, 21995], 0.1) == pytest.approx(2199.5)

    def test_high_word_first(self):
        assert uint32_scaled([1, 0], 0.1) == pytest.approx(6553.6)

    def test_scale_one_is_plain_uint32(self):
        assert uint32_scaled([0, 1155], 1) == 1155

    def test_wrong_register_count_rejected(self):
        with pytest.raises(ValueError):
            uint32_scaled([0], 0.1)
        with pytest.raises(ValueError):
            uint32_scaled([0, 1, 2], 0.1)
