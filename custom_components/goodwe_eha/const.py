"""Constants for the GoodWe EHA G20 local Modbus integration."""

from __future__ import annotations

DOMAIN = "goodwe_eha"

# Connection defaults (verified on-device 2026-12: unit ids 1 and 247 both
# answer identically; 247 is the GoodWe convention and is pinned as default).
DEFAULT_HOST = None  # must be configured; dongle should have a DHCP reservation
DEFAULT_PORT = 502
DEFAULT_UNIT_ID = 247

# Polling tiers (design decision 2026-12-21: fast ~2 s, slow ~10 s, tunable
# independently — ticket #2 amendment).
FAST_SCAN_INTERVAL = 2
SLOW_SCAN_INTERVAL = 10

# Config keys
CONF_HOST = "host"
CONF_PORT = "port"
CONF_UNIT_ID = "unit_id"

# Battery state of charge (tracer bullet, ticket #1): decimal address 37007
# served via FC03 holding registers as a plain integer percent.
# Field-verified on the physical device 2026-12-21 (observed 49 %).
# Re-tiered fast -> slow by the ticket #2 amendment (2026-12-21): SOC moves
# on the order of percent per minute, not per second.
SOC_ADDRESS = 37007
SOC_MIN_PERCENT = 0
SOC_MAX_PERCENT = 100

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
# SIGN CONVENTION PENDING CROSS-CHECK vs the SEMS app (ticket #2): the
# official map calls 35139 "Total on-grid active power"; whether positive
# means import or export on this installation is not yet field-confirmed.
# Flagged in the entity description until cross-checked.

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

# Scales
BATTERY_CURRENT_SCALE = 0.1  # A per raw count (35181)

# Fail-safe: after MAX_CONSECUTIVE_FAILURES consecutive read failures the
# sensor goes unavailable and the client reconnects with backoff. Stale
# values are never served as fresh.
MAX_CONSECUTIVE_FAILURES = 3
RECONNECT_BACKOFF_BASE_SECONDS = 5
RECONNECT_BACKOFF_MAX_SECONDS = 60
