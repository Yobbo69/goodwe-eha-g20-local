"""Constants for the GoodWe EHA G20 local Modbus integration."""

from __future__ import annotations

DOMAIN = "goodwe_eha"

# Connection defaults (verified on-device 2026-12: unit ids 1 and 247 both
# answer identically; 247 is the GoodWe convention and is pinned as default).
DEFAULT_HOST = None  # must be configured; dongle should have a DHCP reservation
DEFAULT_PORT = 502
DEFAULT_UNIT_ID = 247

# Polling tiers (design decision 2026-12-21: fast ~2 s, slow ~10 s, tunable
# independently via the options flow — ticket #2 amendment).
FAST_SCAN_INTERVAL = 2
FAST_SCAN_INTERVAL_MIN = 1
FAST_SCAN_INTERVAL_MAX = 60
SLOW_SCAN_INTERVAL = 10
SLOW_SCAN_INTERVAL_MIN = 5
SLOW_SCAN_INTERVAL_MAX = 300

# Config / option keys
CONF_HOST = "host"
CONF_PORT = "port"
CONF_UNIT_ID = "unit_id"
CONF_FAST_SCAN_INTERVAL = "fast_scan_interval"
CONF_SLOW_SCAN_INTERVAL = "slow_scan_interval"

# Battery state of charge (tracer bullet, ticket #1): decimal address 37007
# served via FC03 holding registers as a plain integer percent.
# Field-verified on the physical device 2026-12-21 (observed 49 %).
# Re-tiered fast -> slow by the ticket #2 amendment (2026-12-21): SOC moves
# on the order of percent per minute, not per second.
SOC_ADDRESS = 37007
SOC_MIN_PERCENT = 0
SOC_MAX_PERCENT = 100
SOH_MIN_PERCENT = 0
SOH_MAX_PERCENT = 100

# --- Fast tier (~2 s): second-scale-changing power-flow values -----------
# All FC03 holding registers at decimal addresses, big-endian word order
# (high word first). Types per the GoodWe Third-Party EMS Protocol MODBUS
# V1.1.1 map; values field-verified on-device 2026-12-21.

# Battery device (addresses 35181-35184 are one contiguous block on the
# real device; read as a single exact-address FC03 batch).
BATTERY_CURRENT_ADDRESS = 35181  # int16, x0.1 A (observed -4.1 A charging)
BATTERY_POWER_ADDRESS = 35182  # int32 W, negative = charge (observed -504..-713)
BATTERY_MODE_ADDRESS = 35184  # enum: 0 none, 1 standby, 2 discharging, 3 charging
BATTERY_BLOCK_ADDRESS = BATTERY_CURRENT_ADDRESS  # 35181
BATTERY_BLOCK_COUNT = 4  # 35181..35184 inclusive

# Battery mode enum (official EMS map).
BATTERY_MODES = {0: "none", 1: "standby", 2: "discharging", 3: "charging"}

# Inverter + meter device (fast tier).
PV_POWER_ADDRESS = 35301  # uint32 W (observed 2435..2446)
INVERTER_POWER_ADDRESS = 35137  # int32 W (observed 1496..1719)
GRID_EXCHANGE_ADDRESS = 35139  # int32 W (observed -128..+33)
# SIGN CONFIRMED 2026-12-21 (ticket #2 field test): positive = export,
# negative = import — a live probe read +6009 W during an owner-verified
# ~6 kW export, and the meter total (36025) agreed at +6027 W.

# --- Slow tier (~10 s, independently configurable) -----------------------
WORK_MODE_ADDRESS = 35187  # enum, observed 1 = on-grid
# Work-mode enum per the official EMS map.
WORK_MODES = {
    0: "wait",
    1: "on-grid",
    2: "off-grid",
    3: "fault",
    4: "flash (upgrade)",
    5: "power-on self-check",
}

# --- Slow tier telemetry (ticket #4, added 2026-12-21) -------------------
# Types and scales per the official GoodWe "Modbus Protocol Hybrid" EMS
# map (V1.2 PDF; community transcription voltrus.id/registers/goodwe/
# hybrid-inverter-ems, CC BY 4.0). Values field-verified on-device
# 2026-12-21 (see tests/test_slow_tier_telemetry.py seeds). Read as
# exact-address FC03 batches — blocks derived from the address
# constants below so the read plan can never drift (ticket #2 pattern).

# Rated power (Inverter device): RAW-ONLY. Official map: U16, no unit
# printed; the parallel-system mirror (10438) declares U32 W "refer to
# 35001" — the two sources contradict. Observed 16384, implausible as
# W (likely flag/bitfield or another scale on this firmware).
RATED_POWER_ADDRESS = 35001

# PV strings + MPPT powers (Inverter device), one contiguous block
# 35103..35118: per-string V/I are U16 x0.1 (verified), MPPT powers
# U32 W (200 ms average).
PV1_VOLTAGE_ADDRESS = 35103  # U16 x0.1 V (observed 89.6)
PV1_CURRENT_ADDRESS = 35104  # U16 x0.1 A (observed 4.3)
MPPT1_POWER_ADDRESS = 35105  # U32 W, 2 regs (observed 400)
PV2_VOLTAGE_ADDRESS = 35107  # U16 x0.1 V (observed 343.8)
PV2_CURRENT_ADDRESS = 35108  # U16 x0.1 A (observed 4.7)
MPPT2_POWER_ADDRESS = 35109  # U32 W, 2 regs (observed 1659)
PV3_VOLTAGE_ADDRESS = 35111  # U16 x0.1 V (string 3 unused here: 0)
PV3_CURRENT_ADDRESS = 35112  # U16 x0.1 A
MPPT3_POWER_ADDRESS = 35113  # U32 W, 2 regs (observed 543)
PV4_VOLTAGE_ADDRESS = 35115  # U16 x0.1 V (string 4 unused here: 0)
PV4_CURRENT_ADDRESS = 35116  # U16 x0.1 A
MPPT4_POWER_ADDRESS = 35117  # U32 W, 2 regs (observed 0)
PV_BLOCK_ADDRESS = PV1_VOLTAGE_ADDRESS  # 35103
PV_BLOCK_COUNT = (MPPT4_POWER_ADDRESS + 2) - PV_BLOCK_ADDRESS  # 16

# Per-phase inverter V/I/freq/power (Inverter device), one contiguous
# block 35121..35135: V/U16 x0.1, I/U16 x0.1, freq/U16 x0.01,
# power/S32 W. This installation is single-phase: R carries the real
# values, S/T read 0 — entities exist for all phases and stay 0.
R_PHASE_VOLTAGE_ADDRESS = 35121  # U16 x0.1 V (observed 242.5)
R_PHASE_CURRENT_ADDRESS = 35122  # U16 x0.1 A
R_PHASE_FREQUENCY_ADDRESS = 35123  # U16 x0.01 Hz (observed 49.97)
R_PHASE_POWER_ADDRESS = 35124  # S32 W, 2 regs
S_PHASE_VOLTAGE_ADDRESS = 35126  # U16 x0.1 V (observed 0)
S_PHASE_CURRENT_ADDRESS = 35127  # U16 x0.1 A
S_PHASE_FREQUENCY_ADDRESS = 35128  # U16 x0.01 Hz
S_PHASE_POWER_ADDRESS = 35129  # S32 W, 2 regs
T_PHASE_VOLTAGE_ADDRESS = 35131  # U16 x0.1 V (observed 0)
T_PHASE_CURRENT_ADDRESS = 35132  # U16 x0.1 A
T_PHASE_FREQUENCY_ADDRESS = 35133  # U16 x0.01 Hz
T_PHASE_POWER_ADDRESS = 35134  # S32 W, 2 regs
PER_PHASE_BLOCK_ADDRESS = R_PHASE_VOLTAGE_ADDRESS  # 35121
PER_PHASE_BLOCK_COUNT = (T_PHASE_POWER_ADDRESS + 2) - PER_PHASE_BLOCK_ADDRESS  # 15

# Load powers (RAW-ONLY): official map says S32 W scale 1, but the
# conventions contradict the observed power balance (implied house
# load ~1.9 kW vs 35171 "total load" reading 137 W). Raw integers,
# uncertainty documented in the entity descriptions. One block
# 35169..35172.
BACKUP_LOAD_POWER_ADDRESS = 35169  # S32 W raw (observed 891)
TOTAL_LOAD_POWER_ADDRESS = 35171  # S32 W raw (observed 137)
LOAD_BLOCK_ADDRESS = BACKUP_LOAD_POWER_ADDRESS  # 35169
LOAD_BLOCK_COUNT = (TOTAL_LOAD_POWER_ADDRESS + 2) - LOAD_BLOCK_ADDRESS  # 4

# Meter detail (Meter device). Energy totals 36015/36017 are float32
# (official map: "RO float, 2 regs"); ANOMALY: observed 0.0/0.0 and
# NOT accumulating on 2026-12-21 — decode per the official type and
# flag the anomaly in the entity description. Per-phase + total
# power 36019..36026 are S32 W. One block 36015..36026.
METER_ENERGY_SELL_ADDRESS = 36015  # float32 (observed 0.0, not accumulating)
METER_ENERGY_BUY_ADDRESS = 36017  # float32 (observed 0.0, not accumulating)
METER_POWER_R_ADDRESS = 36019  # S32 W, 2 regs
METER_POWER_S_ADDRESS = 36021  # S32 W, 2 regs
METER_POWER_T_ADDRESS = 36023  # S32 W, 2 regs
METER_POWER_TOTAL_ADDRESS = 36025  # S32 W, 2 regs (observed 0..79)
METER_BLOCK_ADDRESS = METER_ENERGY_SELL_ADDRESS  # 36015
METER_BLOCK_COUNT = (METER_POWER_TOTAL_ADDRESS + 2) - METER_BLOCK_ADDRESS  # 12

# Meter V/I (Meter device): U16 x0.1, one block 36052..36057 (R
# observed 244.0 V / 1.1 A; S/T zero — single-phase install).
METER_VOLTAGE_R_ADDRESS = 36052  # U16 x0.1 V
METER_VOLTAGE_S_ADDRESS = 36053  # U16 x0.1 V
METER_VOLTAGE_T_ADDRESS = 36054  # U16 x0.1 V
METER_CURRENT_R_ADDRESS = 36055  # U16 x0.1 A
METER_CURRENT_S_ADDRESS = 36056  # U16 x0.1 A
METER_CURRENT_T_ADDRESS = 36057  # U16 x0.1 A
METER_VI_BLOCK_ADDRESS = METER_VOLTAGE_R_ADDRESS  # 36052
METER_VI_BLOCK_COUNT = METER_CURRENT_T_ADDRESS - METER_VI_BLOCK_ADDRESS + 1  # 6

# BMS detail (Battery device). SOC (37007, existing constant) rides
# the 37004..37008 block so one exact-address batch serves the whole
# BMS status cluster; SOH is plain integer percent (observed 100).
# Max currents 37004/37005 are RAW-ONLY (official map says U16 scale
# 1 A; observed 471/489 is implausible as A, x0.1 -> 47.1/48.9 A is
# plausible but unconfirmed).
BMS_MAX_CHARGE_CURRENT_ADDRESS = 37004  # RAW-ONLY U16 (observed 471)
BMS_MAX_DISCHARGE_CURRENT_ADDRESS = 37005  # RAW-ONLY U16 (observed 489)
BMS_SOH_ADDRESS = 37008  # U16 % (observed 100)
BMS_BLOCK_ADDRESS = BMS_MAX_CHARGE_CURRENT_ADDRESS  # 37004
BMS_BLOCK_COUNT = BMS_SOH_ADDRESS - BMS_BLOCK_ADDRESS + 1  # 5 (37004..37008)

# BMS rated capacity (RAW-ONLY): official map says U16 kWh scale 0.1;
# observed 942 -> 94.2 kWh implausible, x0.01 -> 9.42 kWh plausible;
# unresolved (45350 "Battery capacity Ah" holds the same 942).
BMS_RATED_CAPACITY_ADDRESS = 37076  # RAW-ONLY U16 (observed 942)
# BMS power (RAW-ONLY): official map says U32 W; observed raw words
# FFFFF996 are implausible as U32 (4294965654) — the signed reading
# (-1642 W) is plausible but the official type contradicts it, so the
# decode is unconfirmed and ships raw.
BMS_POWER_ADDRESS = 37080  # RAW-ONLY, 2 regs (observed 0xFFFF, 0xF996)

# Scales
BATTERY_CURRENT_SCALE = 0.1  # A per raw count (35181)
VOLTAGE_SCALE = 0.1  # V per raw count (PV/phase/meter voltages)
CURRENT_SCALE = 0.1  # A per raw count (PV/phase/meter currents)
FREQUENCY_SCALE = 0.01  # Hz per raw count (phase frequencies)

# Fail-safe: after MAX_CONSECUTIVE_FAILURES consecutive read failures the
# sensor goes unavailable and the client reconnects with backoff. Stale
# values are never served as fresh.
MAX_CONSECUTIVE_FAILURES = 3
RECONNECT_BACKOFF_BASE_SECONDS = 5
RECONNECT_BACKOFF_MAX_SECONDS = 60
