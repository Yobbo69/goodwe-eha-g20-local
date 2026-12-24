<p align="center">
  <img src="docs/logo.png" alt="GoodWe EHA G20 Local" width="140">
</p>

# GoodWe EHA G20 — Local Modbus Integration for Home Assistant

[![CI](https://github.com/Yobbo69/goodwe-eha-g20-local/actions/workflows/ci.yml/badge.svg)](https://github.com/Yobbo69/goodwe-eha-g20-local/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/Yobbo69/goodwe-eha-g20-local)](https://github.com/Yobbo69/goodwe-eha-g20-local/releases)
[![Home Assistant 2026.12+](https://img.shields.io/badge/home%20assistant-2026.12%2B-blue)](https://www.home-assistant.io/)
[![Local only — Modbus TCP](https://img.shields.io/badge/local%20only-Modbus%20TCP-green)](#)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**Watch your solar and battery in real time — straight from the inverter, over your own LAN.**

This integration talks Modbus TCP directly to the GoodWe LAN dongle, so every value comes from the hardware itself: live power flow updates every couple of seconds, and nothing ever leaves your network. No cloud account, no third-party API, no five-minute polling cycle.

## Why local?

- **Speed.** The SEMS cloud refreshes roughly every five minutes. The fast tier here reads live power values every **2 seconds** (configurable) — charge/discharge swings, export spikes and PV changes are visible as they happen.
- **Privacy.** No account, no cloud round-trip. Telemetry never leaves your LAN.
- **Depth.** Per-PV-string voltage/current, per-MPPT power, per-phase values, BMS state of health and limits — the granularity that monitoring apps rarely expose.
- **Honesty engineering.** Any register whose scale or meaning cannot be field-verified ships as a **raw value** with the uncertainty documented — never a guessed number, never a silently wrong one. Unknown enum codes stay visible as `unknown (N)` instead of being mapped to a plausible label.

## Supported hardware

| Piece | Verified on |
|---|---|
| Inverter | GoodWe **GW9.999K-EHA-G20** hybrid (firmware DSP 04082-07-S08 / ARM 02169-06-S01) |
| Battery | GoodWe **GW9.0-BAT-D-G20** (BMS via the inverter's Modbus) |
| Dongle | GoodWe WiFi/LAN kit with Modbus TCP enabled (SolarGo setting), port 502 |

Other G20-class firmware may work — the register map follows GoodWe's official *Third-Party EMS Protocol MODBUS* documentation — but only the hardware above has been field-verified. If you try it on a different model, issues with your firmware revision are welcome.

## Features

- **97 read-only entities** across three devices — Inverter, Battery and Meter — grouped the way you think about them
- **Two-tier polling:** a fast tier (default 2 s) for live power flow, a slow tier (default 10 s) for SOC, work mode, PV strings, per-phase values, meter detail and BMS data — both intervals adjustable in the UI
- **Options & reconfigure flows:** tune polling or point the integration at a new dongle IP without losing entity history
- **Phase-system selection (ticket #43):** the setup form asks single or three phase. On a single-phase install the S/T phase registers are permanently zero, so choosing **single** never creates the 20 S/T entities (12 inverter + 8 meter) — phase R and everything else are always kept. The choice is stored on the entry and changeable later via **Reconfigure**; entries created before this option resolve to **three** (the default, show-everything).
- **Diagnostic entities** for the inverter's undocumented internal telemetry regions — diagnostic-category, disabled by default, so raw device noise never clutters your dashboards unless you deliberately enable it
- **Fail-safe by design:** after consecutive read failures the affected tier goes unavailable with backoff reconnection — stale values are never served as fresh
- **Read-only by default, opt-in control:** with `enable_control` off (the shipped default) the integration issues zero writes and loads no switch platform. Enabling `enable_control` via **Reconfigure** adds guarded TOU lever switches (`switch.inverter_tou_group_1..8_lever`), the `goodwe_eha.set_tou_group` service, and the debounced `goodwe_eha_tou_group_changed` discovery watchdog — all behind a whitelist, 60 s per-register cooldown, rolling 24h budget (20 writes), fresh read-modify-write, and write-then-verify checks

## Install

### HACS (recommended)

1. HACS → **⋮** → **Custom repositories**
2. Add `https://github.com/Yobbo69/goodwe-eha-g20-local` with category **Integration**
3. Download **GoodWe EHA G20 Local**, then restart Home Assistant when prompted
4. **Settings → Devices & services → Add Integration → "GoodWe EHA G20 (Local Modbus)"**
5. Enter the dongle's IP (port `502` and unit id `247` are the defaults). The setup flow verifies the dongle actually answers Modbus with an in-range SOC reading before it accepts — a wrong IP fails with a clear error, not a silent hang.

You'll get three devices — **Inverter**, **Battery** and **Meter** — with 71 enabled entities plus 35 opt-in diagnostic ones.

### Manual

```bash
# into your HA config directory
cp -r custom_components/goodwe_eha <config>/custom_components/
# then restart Home Assistant
```

The manifest requires `pymodbus>=3.11.2`; Home Assistant installs it automatically on first setup.

## What you get

| Device | Highlights |
|---|---|
| **Inverter** | PV power + per-string V/I, per-MPPT power, per-phase V/I/frequency/power, total AC power, work mode, EMS/export-limit/fast-charge/TOU status registers |
| **Battery** | State of charge, charge/discharge power & current, mode, state of health, BMS limits |
| **Meter** | Grid exchange (**+ = export, − = import**, field-confirmed), per-phase and total power, voltage/current, energy totals |

The full register-by-register table — addresses, types, scales, verification status — lives in [`docs/registers.md`](docs/registers.md). A ready-made power-flow dashboard is in [`examples/dashboard-power-flow.yaml`](examples/dashboard-power-flow.yaml).

## Project status

Pre-1.0 and in active field testing on real hardware: the register map was verified against the physical device (all documented EMS-protocol addresses answered; live values cross-checked, including the grid-exchange sign convention against a known export period). The stable `v0.1.0` ships after the field-test checklist in [`docs/field-test.md`](docs/field-test.md) is signed off. Development builds are published as `v0.1.0-dev.N` releases.

Design decisions are recorded in [`docs/adr/`](docs/adr/), domain language in [`GLOSSARY.md`](GLOSSARY.md), and packaging/translation checks in [`docs/packaging-validation.md`](docs/packaging-validation.md).

## Provenance & credits

Register addresses and encodings were field-verified on the target device against GoodWe's official *Third-Party EMS Protocol MODBUS* V1.1.1 and *Modbus Protocol Hybrid* V1.2 documents. Community transcriptions consulted: [voltrus.id](https://voltrus.id/registers/goodwe/hybrid-inverter-ems) (CC BY 4.0) and mbmap.nobrega.me.

## AI-assisted development

This integration was built with substantial AI assistance: AI agents pair-programmed the code, tests, documentation and register-map analysis throughout its development. The owner directed the work, made every design decision, and performed all field verification on real hardware. The honesty-engineering policy above applies to AI-generated content without exception — any register scale, enum mapping or behaviour that could not be field-verified ships as a raw value with its uncertainty documented, never as a confident guess. (The project logo is owner-designed; AI-generated design explorations made during its creation are recorded with model and licence provenance in a companion asset ledger.)

## FAQ

**Does this work alongside GoodWe's SEMS cloud?**
Yes. The integration reads the dongle over your LAN; SEMS keeps polling the cloud in parallel. Nothing is disabled or reconfigured on the dongle beyond enabling Modbus TCP.

**Which GoodWe models are supported?**
Field-verified on the **GW9.999K-EHA-G20** hybrid with the **GW9.0-BAT-D-G20** battery. Other G20-class firmware may work — the register map follows GoodWe's official *Third-Party EMS Protocol MODBUS* documentation — but only the hardware above is verified.

**What Modbus settings does the dongle need?**
Enable Modbus TCP in the SolarGo app (WiFi/LAN kit), then point the integration at the dongle's IP. Port `502` and unit id `247` are the defaults.

**Is it read-only?**
Read-only by default. Opt-in control (`enable_control` via Reconfigure) adds guarded TOU lever switches and a `set_tou_group` service behind a whitelist and write budget.

**Where is the full register map?**
In [`docs/registers.md`](docs/registers.md) — every address, type, scale and verification status, plus the field-test checklist in [`docs/field-test.md`](docs/field-test.md).

## Contributing

Bug reports, firmware-revision data points and scale cross-checks are all welcome as [issues](https://github.com/Yobbo69/goodwe-eha-g20-local/issues). Tests run on Windows and Linux via `python run_tests.py`; CI gates every push.

## License

MIT — see [LICENSE](LICENSE).
