"""Constants for the GoodWe EHA G20 local Modbus integration."""

from __future__ import annotations

DOMAIN = "goodwe_eha"

# Connection defaults (verified on-device 2026-12: unit ids 1 and 247 both
# answer identically; 247 is the GoodWe convention and is pinned as default).
DEFAULT_HOST = None  # must be configured; dongle should have a DHCP reservation
DEFAULT_PORT = 502
DEFAULT_UNIT_ID = 247

# Polling tiers (design decision 2026-12-21: fast ~2 s, slow ~10 s, tunable).
FAST_SCAN_INTERVAL = 2
SLOW_SCAN_INTERVAL = 10

# Config keys
CONF_HOST = "host"
CONF_PORT = "port"
CONF_UNIT_ID = "unit_id"

# Battery state of charge (tracer bullet, ticket #1): decimal address 37007
# served via FC03 holding registers as a plain integer percent.
# Field-verified on the physical device 2026-12-21 (observed 49 %).
SOC_ADDRESS = 37007
SOC_MIN_PERCENT = 0
SOC_MAX_PERCENT = 100

# Fail-safe: after MAX_CONSECUTIVE_FAILURES consecutive read failures the
# sensor goes unavailable and the client reconnects with backoff. Stale
# values are never served as fresh.
MAX_CONSECUTIVE_FAILURES = 3
RECONNECT_BACKOFF_BASE_SECONDS = 5
RECONNECT_BACKOFF_MAX_SECONDS = 60
