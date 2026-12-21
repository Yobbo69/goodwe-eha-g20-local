# GoodWe EHA G20 — Local Modbus Integration for Home Assistant

A **local-only** Home Assistant custom integration for the GoodWe GW9.999K-EHA-G20 hybrid inverter and its battery, speaking Modbus TCP directly to the LAN dongle. No cloud, no SEMS API.

> **Status: field-test phase (tickets #1–#4 implemented).** Two-tier local Modbus TCP telemetry with **52 read-only sensors** across **Inverter** (30), **Battery** (9) and **Meter** (13) devices — fast tier (`goodwe_eha_fast`, default `2 s`) for live power flow, slow tier (`goodwe_eha_slow`, default `10 s`) for SOC, work mode, PV strings/MPPT powers, per-phase inverter values, load powers (raw-only), meter energy/power/V/I, and BMS detail. Both poll intervals are configurable via the UI options flow, and host/port/unit id can be updated via reconfigure without losing entity history. Grid-exchange sign (`+ = export`, `− = import`) was field-confirmed on 2026-12-21. See [`docs/registers.md`](docs/registers.md) for the full register map, `docs/packaging-validation.md` for packaging/translation checks, `docs/field-test.md` for live verification, `docs/adr/` for decisions, and `GLOSSARY.md` for domain language.

## Scope

- **v1 (read-only):** full telemetry capture across Inverter, Battery (BMS), and Grid Meter devices, with tiered polling (fast tier ~2 s default for live power values and battery mode, slow tier ~10 s default for SOC, work mode and the rest).
- **Phase 2 (control):** TOU time-group toggles, fast charge, EMS mode, and power-limit entities over the proven FC16 write levers.
- Ambiguous-scale registers ship **raw values only** until scales are cross-checked.
- Meter energy totals (`36015`/`36017`) withhold `state_class` until their not-accumulating anomaly and unit are confirmed.

## Hardware

| Piece | Detail |
|---|---|
| Inverter | GoodWe GW9.999K-EHA-G20 (hybrid, 745 platform) |
| Battery | GoodWe GW9.0-BAT-D-G20 (BMS over inverter Modbus; parent `via_device`: Inverter) |
| Dongle | GoodWe WiFi/LAN Kit — Modbus TCP endpoint, port 502 |

## Install

Two paths — follow either one **literally**. The full field-test checklist
(cadence, soak, plausibility ranges, update-path test) lives in
[`docs/field-test.md`](docs/field-test.md).

> **Repo visibility prerequisite (verified):** HACS and the built-in
> Marketplace (HA 2026.11+) only read **public** GitHub repositories —
> [HACS FAQ](https://www.hacs.xyz/docs/faq/private_repositories/):
> "Private GitHub repositories can not be used with HACS at all." The
> repository was made public for Path A field testing; if you keep a fork
> private, use Path B.
>
> **Token rule:** if you need a GitHub personal access token (PAT) for your
> own workflow (e.g. git access to a private fork on the server), type it
> only into the server's credential prompt — below it appears as the
> placeholder `<YOUR_GITHUB_PAT>`. Never paste a token into chat, issues, or
> any file in this repository. If one is ever exposed, revoke it immediately
> (GitHub → Settings → Developer settings → Personal access tokens).

### Path A — HACS / Marketplace custom repository

1. In Home Assistant, open **Marketplace** in the sidebar (HA 2026.11+;
   **HACS** on older versions) and complete the GitHub connection if asked.
2. Click the **⋮** (three dots, top-right) → **Custom repositories**.
3. Paste the repository URL:
   `https://github.com/Yobbo69/goodwe-eha-g20-local`
4. Category: **Integration** → **Add**.
5. On the repository page, click **Download**. The first install needs no HA
   restart (the custom-component cache is reloaded automatically); updates
   raise a restart-required prompt — restart HA when it appears.
6. Go to **Settings → Devices & services → Add Integration**, search for
   **GoodWe EHA G20**, and pick **"GoodWe EHA G20 (Local Modbus)"**.
7. Enter the dongle's IP (port defaults to **502**, unit id to **247**) and
   submit. The flow verifies the dongle answers Modbus TCP with an in-range
   SOC reading (`0..100`) before accepting; a wrong IP or non-GoodWe
   endpoint fails with an explicit error instead of a silent hang.
8. You get three devices — **Inverter** (`GW9.999K-EHA-G20`), **Battery**
   (`GW9.0-BAT-D-G20`, `via_device` Inverter) and **Meter** (`via_device`
   Inverter) — carrying **52 read-only sensors**:
   - **Fast tier (`2 s` default):** `sensor.battery_power`,
     `sensor.battery_current`, `sensor.battery_mode`,
     `sensor.inverter_pv_power`, `sensor.inverter_power`,
     `sensor.meter_grid_exchange` (`+ = export`, `− = import`).
   - **Slow tier (`10 s` default):** `sensor.battery_state_of_charge`,
     `sensor.inverter_work_mode`, plus the 44 ticket #4 telemetry sensors
     (PV1–4 V/I and MPPT1–4 power, per-phase R/S/T V/I/freq/power, rated
     power and load powers raw-only, meter energy/power/V/I, BMS SOH and
     raw-only detail). See [`docs/registers.md`](docs/registers.md) for the
     complete table.
9. Use **Configure** (options flow) to tune fast and slow polling intervals
   independently, or **Reconfigure** to update the dongle host/port/unit id
   without losing entity history.

Versions offered by HACS/Marketplace come from **published GitHub
releases** (a bare tag is not enough —
[HACS docs](https://www.hacs.xyz/docs/publish/start/)). Dev builds are
tagged `v0.1.0-dev.N` and published as releases; the stable `v0.1.0` is the
first release-gated version. See [`docs/field-test.md`](docs/field-test.md)
§7 for the update-path test.

### Path B — manual copy (works with a private fork)

1. Get the code onto the HA server. If using a private fork, git will prompt
   for credentials — username `Yobbo69`, password `<YOUR_GITHUB_PAT>` (typed
   only into the prompt):
   ```bash
   git clone --depth 1 https://github.com/Yobbo69/goodwe-eha-g20-local.git /tmp/goodwe-src
   ```
   (Or: GitHub → **Code** → **Download ZIP**.)
2. Copy the integration folder into your HA config directory (create
   `custom_components/` if needed):
   ```bash
   cp -r /tmp/goodwe-src/custom_components/goodwe_eha <config>/custom_components/
   ```
3. **Restart Home Assistant** (custom components are detected at startup).
4. Add the integration exactly as in Path A steps 6–9.
5. To update: repeat steps 1–3 with the new tag/commit, then restart.

The manifest requires `pymodbus>=3.11.2`; Home Assistant installs manifest
requirements into its own environment automatically on first setup. (HA
2026.12 core pins `pymodbus==3.13.1` in its `package_constraints.txt`,
which satisfies the floor — a floor above the core pin would fail to
install.)

## Provenance

Register addresses and encodings were field-verified on the target device (all 67 documented EMS-protocol addresses answered; TOU time-group layout and write levers live-tested). Official protocol doc: GoodWe "Third-Party EMS Protocol MODBUS" V1.1.1 / "Modbus Protocol Hybrid" V1.2. Community transcriptions: voltrus.id (CC BY 4.0), mbmap.nobrega.me. Full per-register notes live in [`docs/registers.md`](docs/registers.md).