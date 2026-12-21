# GoodWe EHA G20 — Local Modbus Integration for Home Assistant

A **local-only** Home Assistant custom integration for the GoodWe GW9.999K-EHA-G20 hybrid inverter and its battery, speaking Modbus TCP directly to the LAN dongle. No cloud, no SEMS API.

> **Status: field-test phase.** Two-tier local Modbus TCP telemetry (ticket #2): a fast tier (~2 s) carrying battery power/current/mode, PV power, inverter power and grid exchange across **Battery**, **Inverter** and **Meter** devices, and a slow tier (~10 s, independently configurable) carrying state of charge (FC03 decimal address `37007`) and work mode (`35187`). UI config flow with Modbus connectivity verification, per-tier fail-safe unavailable/backoff handling, and fake-slave tests are implemented and unit-tested on branch `integration`. The HACS install loop is validated for packaging (see `docs/packaging-validation.md`) and is being field-tested on a real HA 2026.12 server (see `docs/field-test.md`). Remaining telemetry registers are in progress. See `docs/adr/` for decisions and `GLOSSARY.md` for language.

## Scope

- **v1 (read-only):** full telemetry capture across Inverter, Battery (BMS), and Grid Meter devices, with tiered polling (fast tier ~2 s for live power values and battery mode, slow tier ~10 s for SOC, work mode and the rest).
- **Phase 2 (control):** TOU time-group toggles, fast charge, EMS mode, and power-limit entities over the proven FC16 write levers.
- Ambiguous-scale registers ship **raw values only** until scales are cross-checked.

## Hardware

| Piece | Detail |
|---|---|
| Inverter | GoodWe GW9.999K-EHA-G20 (hybrid, 745 platform) |
| Battery | GoodWe GW9.0-BAT-D-G20 (BMS over inverter Modbus) |
| Dongle | GoodWe WiFi/LAN Kit — Modbus TCP endpoint, port 502 |

## Install

Two paths — follow either one **literally**. The full field-test checklist
(cadence, soak, plausibility ranges, update-path test) lives in
[`docs/field-test.md`](docs/field-test.md).

> **Repo visibility prerequisite (verified):** HACS and the built-in
> Marketplace (HA 2026.11+) only read **public** GitHub repositories —
> [HACS FAQ](https://www.hacs.xyz/docs/faq/private_repositories/):
> "Private GitHub repositories can not be used with HACS at all." This
> repository is currently private, so **make it public** (permanently or
> temporarily) for Path A. Path B works while the repo stays private.
>
> **Token rule:** if you need a GitHub personal access token (PAT) for your
> own workflow (e.g. git access to a private repo on the server), type it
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
   submit. The flow verifies the dongle really answers Modbus before
   accepting; a wrong IP fails with an explicit error instead of a silent
   hang.
8. You get three devices — **Battery** (GoodWe GW9.0-BAT-D-G20),
   **Inverter** (GW9.999K-EHA-G20) and **Meter** — carrying the power-flow
   sensors: `sensor.battery_power`, `sensor.battery_current`,
   `sensor.battery_mode`, `sensor.inverter_pv_power`,
   `sensor.inverter_power`, `sensor.meter_grid_exchange` (fast tier, ~2 s),
   plus `sensor.battery_state_of_charge` (%, device class battery) and
   `sensor.inverter_work_mode` (slow tier, ~10 s). The grid-exchange sign
   convention is flagged pending cross-check against the SEMS app.

Versions offered by HACS/Marketplace come from **published GitHub
releases** (a bare tag is not enough —
[HACS docs](https://www.hacs.xyz/docs/publish/start/)). Dev builds are
tagged `v0.1.0-dev.N` on `integration` and published as releases; the
stable `v0.1.0` is the first release-gated version. See
[`docs/field-test.md`](docs/field-test.md) §7 for the update-path test.

### Path B — manual copy (works with a private repo)

1. Get the `integration` branch code onto the HA server. Private repo? Git
   will prompt for credentials — username `Yobbo69`, password
   `<YOUR_GITHUB_PAT>` (typed only into the prompt):
   ```bash
   git clone --depth 1 --branch integration https://github.com/Yobbo69/goodwe-eha-g20-local.git /tmp/goodwe-src
   ```
   (Or: GitHub → **Code** → **Download ZIP** on the `integration` branch.)
2. Copy the integration folder into your HA config directory (create
   `custom_components/` if needed):
   ```bash
   cp -r /tmp/goodwe-src/custom_components/goodwe_eha <config>/custom_components/
   ```
3. **Restart Home Assistant** (custom components are detected at startup).
4. Add the integration exactly as in Path A steps 6–8.
5. To update: repeat steps 1–3 with the new tag/commit, then restart.

The manifest requires `pymodbus>=3.11.2`; Home Assistant installs manifest
requirements into its own environment automatically on first setup. (HA
2026.12 core pins `pymodbus==3.13.1` in its `package_constraints.txt`,
which satisfies the floor — a floor above the core pin would fail to
install.)

## Provenance

Register addresses and encodings were field-verified on the target device (all 67 documented EMS-protocol addresses answered; TOU time-group layout and write levers live-tested). Official protocol doc: GoodWe "Third-Party EMS Protocol MODBUS" V1.1.1. Community transcriptions: voltrus.id (CC BY 4.0), mbmap.nobrega.me.