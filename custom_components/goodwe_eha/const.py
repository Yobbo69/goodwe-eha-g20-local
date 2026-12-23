"""Constants for the GoodWe EHA G20 local Modbus integration."""

from __future__ import annotations

DOMAIN = "goodwe_eha"

# Connection defaults (verified on-device 2026-12: unit ids 1 and 247 both
# answer identically; 247 is the GoodWe convention and is pinned as default).
DEFAULT_PORT = 502
DEFAULT_UNIT_ID = 247

# Device models per ADR-0002 / field hardware.
BATTERY_MODEL = "GW9.0-BAT-D-G20"
INVERTER_MODEL = "GW9.999K-EHA-G20"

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
CONF_ENABLE_CONTROL = "enable_control"  # ticket #15 — opt-in write path (default false)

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

# Ticket #34: PV energy counters — official map 'Modbus Protocol
# Hybrid' V1.2 rows 70/71: 35191 PV Energy-Total, 35193 PV Energy-Day;
# U32 x0.1 kWh. Field-verified 2026-12-23 (raw 21995 -> 2199.5 kWh;
# raw 410 -> 41.0 kWh, cross-checked against the owner's app figure).
PV_ENERGY_BLOCK_ADDRESS = 35191
PV_ENERGY_BLOCK_COUNT = 8  # E-Total + E-Day + undocumented pair + Hour-Total (ticket #36)

# --- Ticket #36 (T15): expanded read-only telemetry ---------------------
# Field-probed 2026-12-23 (read-only, unit 247). Decoded where the probe
# cross-checked the scale; RAW-ONLY where it did not (see registers.md).
MAX_PV_POWER_ADDRESS = 33006  # U32 W (observed 20000)
AC_REACTIVE_POWER_ADDRESS = 35141  # S32 var (observed -537)
AC_APPARENT_POWER_ADDRESS = 35143  # S32 VA (observed 2541)
BATTERY1_VOLTAGE_ADDRESS = 35180  # U16 x0.1 V (observed 3823 -> 382.3 V)
WARNING_CODE_ADDRESS = 35185  # U16 bitfield — RAW-ONLY (bit table not extracted)
SAFETY_COUNTRY_ADDRESS = 35186  # U16 — RAW-ONLY (labels unconfirmed; observed 9)
HOUR_TOTAL_ADDRESS = 35197  # U32 h (observed 1156; via widened 35191 x8 batch)
MPPT_CURRENT_BLOCK_ADDRESS = 35345  # U16 x0.1 A x4 (observed 4.5/4.6/5.1/0.0)
PHASE_VAR_BLOCK_ADDRESS = 35353  # S32 x6: var R/S/T then VA R/S/T (35353..35364)
ISO_VALUE_ADDRESS = 35365  # U16 — RAW-ONLY (unit ambiguous: PDF 'SF 10, KOhm')
# 35368 BMS temperature REMOVED 2026-12-23 (owner decision, #33 amended
# scope): RAW-ONLY, reads 0, scale unverified — not worth an entity.
RSSI_ADDRESS = 36001  # U16 — RAW-ONLY (LAN dongle has no WiFi RSSI; reads 0)
# 36003 meter connect status REMOVED 2026-12-23 (owner decision, #33
# amended scope): observed 0 (not checked); CT check never run (47001/2=0).
METER_POWER_FACTOR_BLOCK_ADDRESS = 36010  # S16 x0.001 x4: R/S/T/total
METER_FREQUENCY_ADDRESS = 36014  # U16 x0.01 Hz (observed 5001 -> 50.01)
METER_TOTAL_REACTIVE_ADDRESS = 36033  # S32 var (observed -540)
METER_TOTAL_APPARENT_ADDRESS = 36041  # S32 VA (observed 733)
BATTERY_ALLOW_WH_BLOCK_ADDRESS = 10476  # U32 pair x2 — RAW-ONLY (scales contradict)

# --- Ticket #39 (T16): energy-counter family 35199..35211 ----------------
# Official map V1.2 rows 74-82; field probe 2026-12-23 (read-only, unit
# 247). Day counters U16, totals U32 (high word first), all x0.1 kWh;
# day counters are inverter-measured ("Not from BMS" per the map).
# RETIRED 2026-12-23 (#33 amended scope): the day-sell (35199) /
# day-buy (35202) registers disagree with the GoodWe app (0 export /
# 1.10 import vs 26.8 / 3.8) and fail the energy balance — the batch
# below is still read for the load/charge/discharge counters, but
# 35199/35202 are never decoded. Grid totals are DERIVED instead
# (grid_energy.py integrates the field-verified 35139).
ENERGY_COUNTER_BLOCK_ADDRESS = 35199
ENERGY_COUNTER_BLOCK_COUNT = 13  # 35199..35211; gaps 35200/35201 + retired 35199/35202 read, never decoded
ENERGY_LOAD_TOTAL_ADDRESS = 35203  # U32 x0.1 kWh (observed 0/13794 -> 1379.4)
ENERGY_LOAD_DAY_ADDRESS = 35205  # U16 x0.1 kWh (observed 267 -> 26.7)
ENERGY_CHARGE_TOTAL_ADDRESS = 35206  # U32 x0.1 kWh (observed 0/8989 -> 898.9)
ENERGY_CHARGE_DAY_ADDRESS = 35208  # U16 x0.1 kWh (observed 266 -> 26.6)
ENERGY_DISCHARGE_TOTAL_ADDRESS = 35209  # U32 x0.1 kWh (observed 0/8727 -> 872.7)
ENERGY_DISCHARGE_DAY_ADDRESS = 35211  # U16 x0.1 kWh (observed 67 -> 6.7)

# --- Ticket #40 (T17): inverter temperatures 35174..35176 ----------------
# Official map V1.2 rows 55-57; field probe 2026-12-23. S16 x0.1 C
# (signed — winter negatives must survive). 35227 "Heatsink Temperature 2"
# DROPPED per kill criterion: FC03 exception code 2 (illegal data address)
# on this firmware — never guess an address that does not answer.
INVERTER_TEMP_BLOCK_ADDRESS = 35174
INVERTER_TEMP_BLOCK_COUNT = 3
INVERTER_AIR_TEMPERATURE_ADDRESS = 35174  # S16 x0.1 C (observed 336 -> 33.6)
INVERTER_MODULE_TEMPERATURE_ADDRESS = 35175  # S16 x0.1 C (observed 509 -> 50.9)
INVERTER_HEATSINK_TEMPERATURE_ADDRESS = 35176  # S16 x0.1 C (observed 423 -> 42.3)

# Meter connect status (36003) labels REMOVED 2026-12-23 with the entity.
INVERTER_POWER_ADDRESS = 35137  # int32 W (observed 1496..1719)
GRID_EXCHANGE_ADDRESS = 35139  # int32 W (observed -128..+33)
# SIGN CONFIRMED 2026-12-21 (ticket #2 field test): positive = export,
# negative = import — a live probe read +6009 W during an owner-verified
# ~6 kW export, and the meter total (36025) agreed at +6027 W.

# --- Ticket #33 amended scope: derived grid energy (grid_energy.py) -------
# Cumulative import/export totals integrate the field-verified 35139
# above (the official energy registers are dead/wrong on this firmware).
GRID_ENERGY_STORE_VERSION = 1  # bump on any persisted-shape change
# A feed gap longer than this never accumulates (tier unavailable / HA
# suspended): re-baseline instead of fabricating energy. Fast cadence is
# ~2 s, so 60 s = 30 missed cycles — a real outage, not a hiccup.
GRID_ENERGY_MAX_GAP_SECONDS = 60.0
# Persisted at most this often (plus once on shutdown), so the 2 s
# cadence never hammers the disk.
GRID_ENERGY_SAVE_INTERVAL_SECONDS = 60.0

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
# conventions contradicted the observed power balance. 35169 PROMOTED
# 2026-12-22 (x1 W confirmed: tracks house load across discharge
# 1239->1051 and charge 1024 states). 35171 stays raw-only (never
# tracked load in any observed state; community-map label suspect).
# One block 35169..35172.
BACKUP_LOAD_POWER_ADDRESS = 35169  # S32 W, x1 CONFIRMED (promoted 2026-12-22)
TOTAL_LOAD_POWER_ADDRESS = 35171  # S32 W raw-only (observed 137; never tracked load — label suspect)
LOAD_BLOCK_ADDRESS = BACKUP_LOAD_POWER_ADDRESS  # 35169
LOAD_BLOCK_COUNT = (TOTAL_LOAD_POWER_ADDRESS + 2) - LOAD_BLOCK_ADDRESS  # 4

# Meter detail (Meter device). Energy totals 36015/36017 (float32) are
# DEAD on this firmware — permanent 0.00, proven 2026-12-23 (#33: day-
# sell read 25.6 kWh while the totals read zero) — and their entities
# were RETIRED the same day. The block below is still read for the
# per-phase + total powers (36019..36026, S32 W); 36015/36017 are
# never decoded.
METER_POWER_R_ADDRESS = 36019  # S32 W, 2 regs
METER_POWER_S_ADDRESS = 36021  # S32 W, 2 regs
METER_POWER_T_ADDRESS = 36023  # S32 W, 2 regs
METER_POWER_TOTAL_ADDRESS = 36025  # S32 W, 2 regs (observed 0..79)
METER_BLOCK_ADDRESS = 36015  # block start; 36015/36017 floats retired (#33)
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
# (-1642 W) is plausible but the official type contradicts it.
# PROMOTED 2026-12-22 from raw-only: two-state field evidence confirms
# S32 W, negative = charge (discharge 2026-12-21: +7210 tracks 35182
# +7354; charge 2026-12-22: -672 tracks -509..-596 — two's complement).
# The official map's "U32" label is wrong for semantics.
BMS_POWER_ADDRESS = 37080  # S32 W, 2 regs (promoted 2026-12-22)

# --- Slow-tier config/status registers (ticket #5, added 2026-12-21) ------
# Read-only config/status sensors from the confirmed EMS map. Types/units
# per the official GoodWe "Modbus Protocol Hybrid" EMS map (V1.2 PDF;
# community transcriptions: voltrus.id/registers/goodwe/hybrid-inverter-ems
# V1.1.1, CC BY 4.0; mbmap.nobrega.me hybrid-ems rev 4 — tested on
# identical GW9.999K-EHA-G20 firmware). Values field-observed 2026-12-21
# (vault Appendix A.2/A.4; seeds in tests/fake_slave.py). v1 ships NO
# writable entity — read-back status only (control levers are phase 2,
# out of scope). TOU time-group registers (47547+) are NOT exposed as
# entities: their semantics are per-installation and the app-reflection
# lag makes them unreliable read-back; the 47612 master switch is the
# one TOU register exposed here.

EMS_MODE_A_ADDRESS = 42000  # U16 enum EMS_MODES (observed 1 = Auto/self-use)
EMS_POWER_SET_A_ADDRESS = 42001  # U32 W, 2 regs (observed 0)
EXPORT_LIMIT_ENABLE_A_ADDRESS = 42003  # U16 enum ENABLED_DISABLED (observed 1)
EXPORT_LIMIT_A_ADDRESS = 42004  # S32 W, 2 regs (observed 6000)
WORK_MODE_SETTING_ADDRESS = 47000  # U16 enum WORK_MODE_SETTINGS (observed 0)
EMS_FALLBACK_MODE_ADDRESS = 47505  # U16 enum EMS_FALLBACK_MODES (observed 10)
EXPORT_LIMIT_ENABLE_B_ADDRESS = 47509  # U16 enum ENABLED_DISABLED (observed 1)
EXPORT_LIMIT_B_ADDRESS = 47510  # S16 W, 1 reg (observed 6000)
EMS_MODE_B_ADDRESS = 47511  # U16 enum EMS_MODES (observed 1)
EMS_POWER_SET_B_ADDRESS = 47512  # U16 W (observed 0)
FAST_CHARGE_ENABLE_ADDRESS = 47545  # U16 enum ENABLED_DISABLED (observed 0)
FAST_CHARGE_STOP_SOC_ADDRESS = 47546  # U16 % (observed 100)
TOU_MASTER_SWITCH_ADDRESS = 47612  # U16 enum ON_OFF (observed 1 = On)
# RAW-ONLY: official map says U16 "Ah" (range 25..2000, flash-saved);
# observed 942 — the same value as 37076, which drifted 942 -> 9420
# between morning and evening, and "Ah" is absurd for a ~9 kWh pack
# (~365 kWh at the implied 387 V). Suspect mislabel, scale unresolved
# (GLOSSARY raw-only rule; vault evening correction).
BATTERY_CAPACITY_CONFIG_ADDRESS = 45350  # RAW-ONLY U16 (observed 942)
BATTERY_MIN_SOC_CONFIG_ADDRESS = 45356  # U16 % (observed 5)

# EMS power-mode enum (42000/47511) — mbmap rev 4 full table; the
# voltrus.id V1.1.1 transcription agrees on the codes it lists (0x0001
# self-use, 0x0002 charge from PV, 0x0003 discharge, 0x0004 import,
# 0x0005 export, 0x0008 battery standby, 0x000B charge to set power,
# 0x000C discharge to set power, 0x00FF stopped).
EMS_MODES = {
    0x0001: "Auto (self-use)",
    0x0002: "Charge-PV",
    0x0003: "Discharge+PV",
    0x0004: "Import-AC",
    0x0005: "Export-AC",
    0x0006: "Conserve",
    0x0007: "Off-grid",
    0x0008: "Battery standby",
    0x0009: "Buy power",
    0x000A: "Sell power",
    0x000B: "Charge-BAT",
    0x000C: "Discharge-BAT",
    0x00FF: "Stopped",
}

# Simple switch enums: 42003/47509/47545 enable flags, 47612 TOU master.
ENABLED_DISABLED = {0: "Disabled", 1: "Enabled"}
ON_OFF = {0: "Off", 1: "On"}

# EMS fallback mode (47505): behaviour when no EMS instruction arrives
# within 30 s. voltrus.id V1.1.1 and mbmap rev 4 agree.
EMS_FALLBACK_MODES = {2: "Shut down", 3: "Self-use", 10: "Keep last mode"}

# Work-mode SETTING (47000) — distinct from the work-mode STATUS
# (35187, WORK_MODES above). mbmap rev 4 + marcelblijleven/goodwe
# library enum; observed 0 with TOU slots running under General.
WORK_MODE_SETTINGS = {
    0: "General (self-use)",
    1: "Off-grid",
    2: "Backup",
    3: "Eco",
    4: "Peak shaving",
    5: "Self-use",
}

# --- Control write path (ticket #15) ---------------------------------------
# Opt-in via the reconfigure flow (enable_control, default false). When
# enabled, the integration exposes a GUARDED single-register write path for
# the TOU slot type bytes. Design settled in the 2026-12-22 grilling:
# dedicated single-flight writes (never batched with or joined to a polling
# tier), per-register cooldown + daily budget (SEMS write-endurance),
# write-then-verify with exactly one retry on transient failure. Addresses
# outside the validated whitelist are rejected WITHOUT touching the device:
# ticket #18 field evidence shows the firmware silently accepts writes to
# arbitrary addresses (the group-3 region is writable but functionally
# dead), so a buggy automation writing a wrong address would get zero
# feedback from the device alone.
WRITE_COOLDOWN_SECONDS = 60  # minimum gap between writes to the same register
WRITE_DAILY_BUDGET = 20  # max writes per rolling 24h window (in-memory; resets on reload)
WRITE_BUDGET_WINDOW_SECONDS = 86400.0  # rolling 24-hour budget window
WRITE_VERIFY_DELAY_SECONDS = 2.0  # readback delay after a write (verification)
TOU_SLOT_TABLE_ADDRESS = 47547  # first slot register (group 1 window start)
TOU_SLOT_REGISTERS = 6  # registers per group: start, end, type+week, p1, p2, months
TOU_GROUPS = 2  # field-proven groups (g1 discharge, g2 charge); 47559+ (g3/g4)
# is writable but functionally dead on this firmware (ticket #18, 2026-12-22)
TOU_GROUPS_TOTAL = 8  # layout fact: 8 time groups x 6 registers @ 47547 (vault A.4)
TOU_TABLE_READ_COUNT = TOU_GROUPS_TOTAL * TOU_SLOT_REGISTERS  # 48 regs: 47547-47594
TOU_TYPE_BYTE_OFFSET = 2  # type byte (arm semantics) inside each slot block

# Writable-address whitelist: TOU slot type bytes (the field-proven lever
# writes, 2026-12-22: FC16 qty=1, effect in <60 s, persisted for hours)
# plus the fast-charge pair (ticket #30 / T12 — proven writable AND
# functional in the 2026-12-23 supervised session, issue #18 / vault A.6:
# enable engages ~10 kW grid charge, stop SOC gates the firmware auto-stop
# exactly at target). Extend only with addresses proven writable by
# supervised probing (ticket #18 method).
TOU_TYPE_BYTE_ADDRESSES = frozenset(
    TOU_SLOT_TABLE_ADDRESS + group * TOU_SLOT_REGISTERS + TOU_TYPE_BYTE_OFFSET
    for group in range(TOU_GROUPS)
)  # {47549, 47555}

FAST_CHARGE_ADDRESSES = frozenset(
    {FAST_CHARGE_ENABLE_ADDRESS, FAST_CHARGE_STOP_SOC_ADDRESS}
)  # {47545, 47546}

#: Every field-proven writable address the control guard accepts.
CONTROL_WRITABLE_ADDRESSES = TOU_TYPE_BYTE_ADDRESSES | FAST_CHARGE_ADDRESSES

# --- TOU read-back + discovery watchdog (ticket #16) -----------------------
# The slow tier reads the FULL 8-group table every cycle (~10 s) — the
# summary sensors are unconditional read-back, and the ~10 s cadence is
# what makes the ticket's "~30 s" debounce arithmetic work (3 confirms).
# The watchdog keys on window/structure fields ONLY: the type byte (arm
# state) reflection is lagged (field-proven 2026-12-22), so discovery
# must not use it.
WATCHDOG_CONFIRM_POLLS = 3  # consecutive confirming polls before an action
EVENT_TOU_GROUP_CHANGED = "goodwe_eha_tou_group_changed"
# Ticket #17: the automation-facing lever service (goodwe_eha.set_tou_group).
SERVICE_SET_TOU_GROUP = "set_tou_group"
# Ticket #30 (T12): the fast-charge lever service (goodwe_eha.set_fast_charge).
SERVICE_SET_FAST_CHARGE = "set_fast_charge"

# 47606 / 47616: RAW-ONLY per the ticket #16 kill criteria — the official
# map/vault claim per-mille scaling, but the only field observations are
# single-state (47606 = 0, 47616 = 500) with no behavioural cross-check
# (TOU charge slots do not honour 47606 at all — vault A.5). GLOSSARY
# raw-only rule: ship raw integers, document the uncertainty, promote on
# two-state evidence.
MAX_GRID_CHARGE_POWER_ADDRESS = 47606  # RAW-ONLY (per-mille claimed, unconfirmed)
PARALLEL_STRONG_CHARGE_ADDRESS = 47616  # RAW-ONLY (per-mille claimed, unconfirmed)

# --- Undocumented diagnostic regions (ticket #5) --------------------------
# The 2026-12-21 blind scan (~7,300 single-register FC03 probes) answered
# in two regions absent from every official map: 48901-49014 (93 of 114
# addresses answered) and 60001-60255 (255 of 255). A 9-snapshot
# multi-sample capture (50 s apart) showed ~35 of the region addresses
# MOVE between samples — the only live-behaving registers in either
# region (likely SEMS-internal telemetry); everything else held static
# (fixed config/constants or 0x0000/0xFFFF fill).
#
# Exposed subset: exactly those 35 moving addresses, read as contiguous
# exact-address runs (no block walks, ADR-0002) on an isolated diagnostic
# coordinator with its own failure budget, so firmware drift in
# unverified regions can never blank core telemetry or SOC. The other
# ~330 region addresses are deliberately NOT exposed: static during the
# capture, so polling them adds nothing. See docs/registers.md.
DIAGNOSTIC_REGION_48K = (48901, 49014)
DIAGNOSTIC_REGION_60K = (60001, 60255)

# (base_address, count) runs covering the 35 observed-moving addresses:
#   48k: 48920-48925, 48928, 48930, 48933, 48936, 48939-48940, 48943,
#        48946-48947, 48949, 48979-48983, 48985
#   60k: 60072-60073, 60080, 60084, 60086, 60088, 60090, 60092, 60095,
#        60103-60104, 60106, 60190
# Every address in every run answered the field scan; runs never span an
# unanswered gap (48961/48965-48978/49003-49008 are excluded).
DIAGNOSTIC_READ_PLAN: tuple[tuple[int, int], ...] = (
    (48920, 6),
    (48928, 1),
    (48930, 1),
    (48933, 1),
    (48936, 1),
    (48939, 2),
    (48943, 1),
    (48946, 2),
    (48949, 1),
    (48979, 5),
    (48985, 1),
    (60072, 2),
    (60080, 1),
    (60084, 1),
    (60086, 1),
    (60088, 1),
    (60090, 1),
    (60092, 1),
    (60095, 1),
    (60103, 2),
    (60106, 1),
    (60190, 1),
)

# Addresses of every diagnostic register, in read-plan order (the sensor
# platform derives one disabled-by-default diagnostic entity per address).
DIAGNOSTIC_ADDRESSES: tuple[int, ...] = tuple(
    base + offset for base, count in DIAGNOSTIC_READ_PLAN for offset in range(count)
)

# Undocumented-marker note carried by every diagnostic entity's runtime
# attributes (strings.json disallows entity description keys; the entity
# name also carries "(undocumented)").
DIAGNOSTIC_UNDOCUMENTED_NOTE = (
    "Undocumented: not in any official GoodWe map. Moved during the "
    "2026-12-21 multi-sample scan (likely SEMS-internal telemetry); "
    "raw U16 value, scale unknown — do not use in automations."
)

# Scales
BATTERY_CURRENT_SCALE = 0.1  # A per raw count (35181)
VOLTAGE_SCALE = 0.1  # V per raw count (PV/phase/meter voltages)
CURRENT_SCALE = 0.1  # A per raw count (PV/phase/meter currents)
FREQUENCY_SCALE = 0.01  # Hz per raw count (phase frequencies)
PV_ENERGY_SCALE = 0.1  # kWh per raw count (35191/35193, U32)
ENERGY_COUNTER_SCALE = 0.1  # kWh per raw count (35199..35211 family, ticket #39)
TEMPERATURE_SCALE = 0.1  # C per raw count (35174..35176, S16, ticket #40)
POWER_FACTOR_SCALE = 0.001  # per raw count (36010..36013, S16)

# Fail-safe: after MAX_CONSECUTIVE_FAILURES consecutive read failures the
# sensor goes unavailable and the client reconnects with backoff. Stale
# values are never served as fresh.
MAX_CONSECUTIVE_FAILURES = 3
RECONNECT_BACKOFF_BASE_SECONDS = 5
RECONNECT_BACKOFF_MAX_SECONDS = 60
