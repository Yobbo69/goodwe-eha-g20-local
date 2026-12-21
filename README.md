# GoodWe EHA G20 — Local Modbus Integration for Home Assistant

A **local-only** Home Assistant custom integration for the GoodWe GW9.999K-EHA-G20 hybrid inverter and its battery, speaking Modbus TCP directly to the LAN dongle. No cloud, no SEMS API.

> **Status: tracer bullet (ticket #1).** Live battery SOC over local Modbus TCP (FC03 decimal address `37007`), UI config flow with Modbus connectivity verification, fail-safe unavailable/backoff handling, and fake-slave tests are implemented on branch `integration`. Remaining telemetry registers and HACS release verification are in progress. See `docs/adr/` for decisions and `GLOSSARY.md` for language.

## Scope

- **v1 (read-only):** full telemetry capture across Inverter, Battery (BMS), and Grid Meter devices, with tiered polling (fast tier ~2 s for live power/SOC values, slow tier ~10 s for the rest).
- **Phase 2 (control):** TOU time-group toggles, fast charge, EMS mode, and power-limit entities over the proven FC16 write levers.
- Ambiguous-scale registers ship **raw values only** until scales are cross-checked.

## Hardware

| Piece | Detail |
|---|---|
| Inverter | GoodWe GW9.999K-EHA-G20 (hybrid, 745 platform) |
| Battery | GoodWe GW9.0-BAT-D-G20 (BMS over inverter Modbus) |
| Dongle | GoodWe WiFi/LAN Kit — Modbus TCP endpoint, port 502 |

## Install (not yet available)

Planned: HACS custom repository, or manual copy of `custom_components/goodwe_eha/` into your HA config directory.

## Provenance

Register addresses and encodings were field-verified on the target device (all 67 documented EMS-protocol addresses answered; TOU time-group layout and write levers live-tested). Official protocol doc: GoodWe "Third-Party EMS Protocol MODBUS" V1.1.1. Community transcriptions: voltrus.id (CC BY 4.0), mbmap.nobrega.me.