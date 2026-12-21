# Field-Test Checklist — HACS Install Loop (ticket #3)

Target: this repository installed as a **custom repository** on the user's
Home Assistant **2026.12** server, integration `goodwe_eha` added via the UI,
and the tiered sensors observed live against the physical dongle. Updated
for ticket #2 (amended 2026-12-21): three devices (Battery/Inverter/Meter),
fast tier ~2 s power-flow values, slow tier ~10 s SOC + work mode.

Everything below is written to be followed **literally**. Steps marked
**[USER]** are actions only the user can take (tokens, repo visibility,
GitHub releases, physical access to the hardware). No token ever enters this
repository, this document, or any chat.

---

## 0. Prerequisites

### 0.1 Repository visibility — required for the HACS path **[USER]**

Verified constraint (2026-12-21, sources at the bottom of this document):

- HACS: *"Private GitHub repositories can not be used with HACS at all. HACS
  can only get publicly available information."* (HACS FAQ)
- The built-in Marketplace (HA 2026.11+, which the 2026.12 server uses): the
  GitHub connection *"only reads public information, the same as anyone
  without an account"* (Marketplace config-flow strings), and the
  `marketplace/repositories/add` command accepts only a URL + category —
  there is **no token field** anywhere in the custom-repository flow.
- This repository (`Yobbo69/goodwe-eha-g20-local`) was made **public**
  for the HACS/Marketplace field test (v0.1.0-dev.1+).

**Action:** if you ever mirror or fork it privately, keep it public for the
HACS/Marketplace install path or use **Path B (manual copy)** in §8, which
works with a private repository.

### 0.2 Dev releases for the update-path test **[USER]**

HACS/Marketplace offers versions from **published GitHub releases** — a bare
tag is invisible to it ("Just publishing tags is not enough, you need to
publish releases" — HACS publish docs). With no releases at all, HACS tracks
the repository's **default branch** (`main`). For the update-path test (§7):

1. Tag the commit to test as `v0.1.0-dev.N` (see §7.1 for the convention).
2. Publish it as a GitHub **release** — leave the *pre-release* checkbox
   **unchecked** so it appears as a normal version (checked pre-releases are
   hidden unless the repository's Pre-release switch is turned on).

The agent work for ticket #3 does **not** create tags; tagging and releasing
are user/release-gate actions.

### 0.3 Token handling rules (PAT)

- A GitHub **personal access token (PAT)** may be needed by *you* for
  private-repo access on the server (Path B git clone) or for your own
  GitHub workflow. It is a **user action**.
- **Never** paste a token into chat, commit messages, issues, logs, or any
  file in this repository. This document uses the placeholder
  `<YOUR_GITHUB_PAT>` wherever a token would be typed — replace it in your
  terminal prompt only, never in a file.
- Create the token with the minimum scope needed (e.g. fine-grained,
  read-only access to this one repository).
- If a token is ever exposed (pasted somewhere, committed, logged):
  GitHub → Settings → Developer settings → Personal access tokens →
  **revoke it immediately** and create a replacement.

### 0.4 Environment

- HA server: 2026.12.x (check: Settings → System → Info, or the footer).
- The GoodWe dongle is reachable from the HA server on the LAN (Modbus TCP,
  port 502) and has a DHCP reservation (its IP must not drift).
- Python environment note: the manifest requires `pymodbus>=3.11.2`. HA
  core 2026.12 pins `pymodbus==3.13.1` in its `package_constraints.txt`
  ("This ensures all use the same version"), so the server runs **3.13.1**;
  the dev harness tests against **3.16.3**. HA installs/uses manifest
  requirements from its own environment automatically on first setup
  (§4.3 verifies the result on the server).

---

## 1. Add the repository as a HACS/Marketplace custom repository **[USER]**

Literal steps (HACS "Custom Repositories" flow; the Marketplace on HA
2026.11+ uses the same flow):

1. Open the Home Assistant web UI.
2. In the sidebar, open **Marketplace** (HA 2026.11+; on older installs this
   is **HACS**).
3. If prompted, complete the GitHub connection (device code shown in the
   UI; enter it at the GitHub page it points to). This connection reads
   public information only — see §0.1.
4. Click the **⋮** (three dots, top-right corner) of the Marketplace/HACS
   page.
5. Select **Custom repositories**.
6. In the repository field, paste the URL:
   `https://github.com/Yobbo69/goodwe-eha-g20-local`
7. Select the category **Integration**.
8. Click **Add** (or **ADD**).

**Expect:** the repository appears in the list with its display name
("GoodWe EHA G20 Local", from `hacs.json`), and a version — the latest
published release tag if releases exist (§0.2), otherwise the default-branch
commit.

**If the repository cannot be read:** it is private (§0.1) or unreachable —
fix visibility first, or use Path B (§8).

## 2. Install

1. On the repository page, click **Download** (install the shown version).
2. First install: HACS/Marketplace reloads the custom-component cache
   automatically — **no HA restart is needed for the first install** of a
   config-flow integration (verified in HACS `async_post_installation`).
   On later **updates** a *"restart required"* issue/repair is raised —
   restart HA then (§7).
3. Verify the files landed: `<config>/custom_components/goodwe_eha/` exists
   and contains `manifest.json`, `__init__.py`, `sensor.py`, `coordinator.py`,
   `modbus.py`, `config_flow.py`, `const.py`, `strings.json`,
   `translations/en.json`, `brand/icon.png`.

## 3. Add the integration via the UI + config-flow checks

1. **Settings → Devices & services → Add Integration** (bottom-right).
2. Search for **GoodWe EHA G20** and pick **"GoodWe EHA G20 (Local Modbus)"**.

Checks (each one is a pass/fail item):

- [x] **3.1 Defaults pre-filled:** the form shows `port` = **502** and
      `unit_id` = **247** already filled; `host` is empty and required.
      Bounds are enforced by the form: port 1–65535, unit id 1–247
      (out-of-range input is rejected on the form, not by the dongle).
      The host is stripped/lower-cased for the unique id (one dongle = one
      entry).
      *(Owner-verified 2026-12-22: issue #1 closure — "All field items for
      this ticket are now owner-verified: config-flow checks (§3)".)*
- [x] **3.2 Unreachable host is rejected with the exact error string:**
      enter a bogus host (e.g. `192.0.2.1`), submit. Expect the error
      (`config.error.cannot_connect`):
      *"The dongle did not answer on Modbus TCP. Check the IP, that Modbus
      TCP is enabled on the dongle, and that you are on the right VLAN."*
      (The flow performs one real FC03 read of the SOC register through the
      same pymodbus path the coordinator uses — a merely-open TCP port is
      not enough.)
      *(Owner-verified 2026-12-22: issue #1 — "Phase 3 (config-flow negative
      tests) completed — bogus-host rejection … tested on v0.1.0-dev.3".)*
- [x] **3.3 Valid host is accepted:** enter the dongle's reserved IP,
      submit. Expect the entry to be created, titled
      `GoodWe EHA G20 (<host>)`.
      *(Owner-verified 2026-12-21: issue #1 — "config flow accepted the
      dongle, Battery device SOC sensor live reading 96%".)*
- [x] **3.4 Duplicate guard (optional):** start the flow again with the same
      host. Expect the abort message *"This dongle is already configured."*
      *(Owner-verified 2026-12-22: issue #1 — "duplicate guard, and re-add
      all tested on v0.1.0-dev.3".)*
- [ ] **3.5 Reconfigure & Options flow (optional):** open the integration's
      **Reconfigure** dialog and verify host/port/unit id pre-fill and keep
      the same entry/entity history on save; open **Configure** (options
      flow) and verify `fast_scan_interval` (default `2`) and
      `slow_scan_interval` (default `10`) are editable independently.
      *(NOT field-verified: the owner never reported the reconfigure/options
      dialogs in issues #1/#2/#4/#5. Optional nicety, non-decode — left
      unticked deliberately; the options-flow intervals ARE covered by the
      simulated suite (test_config_flow.py).)*

## 4. Runtime checks

- [x] **4.1 Entity shape (ticket #2 amended + ticket #4 telemetry):** the entry carries **three
      devices** — **Inverter** (manufacturer GoodWe, model
      **GW9.999K-EHA-G20**), **Battery** (model **GW9.0-BAT-D-G20**,
      `via_device` Inverter) and **Meter** (manufacturer GoodWe,
      `via_device` Inverter). Ticket #2's eight entities:
      - Battery: `sensor.battery_state_of_charge` (unit `%`, device class
        battery — slow tier ~10 s), `sensor.battery_power` (W, device class
        power, negative = charge), `sensor.battery_current` (A, device
        class current, negative = charge), `sensor.battery_mode` (label:
        none/standby/discharging/charging).
      - Inverter: `sensor.inverter_pv_power` (W), `sensor.inverter_power`
        (W), `sensor.inverter_work_mode` (label; expect **on-grid**).
      - Meter: `sensor.meter_grid_exchange` (W; **sign confirmed
        2026-12-21: positive = export, negative = import** — live probe
        read +6009 W during an owner-verified ~6 kW export).
      Ticket #4 adds **44 telemetry entities** (§4.5): PV strings + MPPT
      powers, per-phase V/I/freq/power, rated power + load powers (raw),
      meter energy/power/V/I, BMS SOH + raw detail — on the same three
      devices.
      *(Owner-verified 2026-12-22: issues #2/#4/#5 closure comments —
      entities populated across all three devices, dashboard
      "pretty much reflecting the app"; #5 adds the 15 config/status +
      35 diagnostic entities verified populated / disabled-by-default.)*
- [x] **4.2 Cadence (two tiers):** the fast tier polls every 2 s
      (`FAST_SCAN_INTERVAL = 2`, logger name `goodwe_eha_fast`), the slow
      tier every 10 s (`SLOW_SCAN_INTERVAL = 10`, logger name
      `goodwe_eha_slow`, configurable in the options flow). Observe:
      - *Live change latency (primary):* watch `sensor.battery_power`
        during a charge/discharge transition — the state should move
        within ~2 s of the real change. `sensor.battery_state_of_charge`
        and `sensor.inverter_work_mode` update on the ~10 s slow tier
        (SOC moves slowly anyway; work mode is stable on-grid).
      - *Failure-warning cadence (secondary):* unplug the dongle's LAN
        cable (see 4.4). Warnings
        `goodwe_eha_fast: dongle read failed (N consecutive): …` and
        `goodwe_eha_slow: dongle read failed (N consecutive): …`
        appear once per tier poll cycle — ~2 s apart for the fast tier,
        ~10 s apart for the slow tier (N = 1, 2, 3 per tier) before the
        backoff schedule takes over.
      *(Owner-verified 2026-12-22: issue #1 closure — "cadence (§4.2)"
      owner-verified; issue #2 closure — "two-tier cadence observed
      (Phase 2)", power ~2 s vs SOC/work mode ~10 s.)*
- [ ] **4.3 pymodbus version on the server:** the manifest requires
      `pymodbus>=3.11.2`; HA core 2026.12 pins `pymodbus==3.13.1`
      (`package_constraints.txt`), so **expect 3.13.1** on the server.
      Check the installed version in Home Assistant's Python environment:
      - Container install:
        `docker exec homeassistant python -c "import importlib.metadata as m; print(m.version('pymodbus'))"`
      - Core (venv) install:
        `<venv>/bin/python -c "import importlib.metadata as m; print(m.version('pymodbus'))"`
      - HAOS: run the same one-liner with core's Python from a host shell
        with access to the core environment.
      Expect **≥ 3.11.2** (normally exactly 3.13.1 on HA 2026.12). If it is
      older/missing, restart HA so HA re-processes manifest requirements,
      and re-check. Note: the dev harness tests against 3.16.3, so the
      server's 3.13.1 is the version this field test actually exercises —
      checks 3.x and the soak double as its compatibility proof. (Behavioral
      floor: if the requirement could not be satisfied, the config flow in
      §3 would have failed to set up.)
      *(NOT ticked: the owner never reported the version-display check in
      issues #1/#2/#4/#5 — non-decode nicety. The behavioral floor IS
      evidenced: the integration set up and polled fine on the server
      2026-12-21/22, which is only possible if the requirement was
      satisfied.)*
- [x] **4.4 Fail-safe (never stale-as-fresh, per tier):** with the
      integration running, unplug the dongle's LAN cable. Expect:
      - a `goodwe_eha_<tier>: dongle read failed (N consecutive): …`
        warning per tier per cycle (each tier counts its own failures
        1 → 2 → 3; fast tier cycles ~every 2 s, slow tier ~every 10 s);
      - after the **3rd consecutive failure on a tier**, transport errors
        close the shared client (register-level protocol errors do NOT
        close it, so the other tier stays healthy), that tier's entities
        go **unavailable**, and the log shows
        `goodwe_eha_<tier>: dongle unavailable; next reconnect attempt in 5.0s`
        (debug level); the listener notification fires exactly once on
        that transition per tier. Timing: ≈5–15 s after the pull (read
        timeout 2 s, no client retries, 2 s / 10 s poll intervals);
      - retries then follow each coordinator's backoff via
        `UpdateFailed(retry_after=…)`: next attempt ≈+5 s, then +10 s,
        +20 s, +40 s, +60 s (capped) — while the dongle stays down.
      Replug the cable. Expect the next scheduled attempt to reconnect
      and the entities to return to available with fresh values within
      one backoff window (≤60 s); the last *stale* value is never served
      as fresh while unavailable (`serveable_data` is None per tier).
      *(Owner-verified 2026-12-22: issue #1 — "Phase 6 (unplug/fail-safe)
      completed — worked as expected (tiers log per-cycle warnings,
      entities unavailable never stale-as-fresh, backoff + recovery within
      window)"; issue #4 closure — fail-safe coverage of the 44 telemetry
      entities ✓.)*
- [x] **4.5 Ticket #4 telemetry (44 new entities, all slow tier ~10 s):**
      - *PV strings:* `sensor.inverter_pv1_voltage`/`_pv1_current` …
        `pv4`. Reference observation (2026-12-21): string 1 ≈ **89.6 V /
        4.3 A**, string 2 ≈ **343.8 V / 4.7 A**, strings 3/4 unused (0).
        MPPT powers `sensor.inverter_mppt1_power` …`mppt4_power`
        (uint32 W): observed **400 / 1659 / 543 / 0 W**; they should
        sum to roughly `sensor.inverter_pv_power` (2435–2446 W observed).
      - *Per-phase:* `sensor.inverter_phase_r_voltage` ≈ **242.5 V**,
        `phase_r_frequency` ≈ **49.97 Hz**; this installation is
        single-phase — **S/T entities exist and read 0**; if S/T ever
        show non-zero values on this install, that is a decode bug.
      - *Meter:* `sensor.meter_power_total` observed **0–79 W**;
        `sensor.meter_voltage_r` ≈ **244.0 V**, `meter_current_r` ≈
        **1.1 A**; S/T zero (single-phase).
      - *Energy-totals anomaly watch:* `sensor.meter_energy_sell` /
        `meter_energy_buy` were observed **0.0 / 0.0 and NOT
        accumulating** on 2026-12-21, and **`state_class` is withheld**
        until verified so unconfirmed stats cannot enter Energy Dashboard
        or long-term statistics. Watch them over the soak (§6): if they
        stay 0.0 while real energy flows (compare against the SEMS app's
        daily yield/import-export figures), the meter totals are not
        being populated by the firmware — a device-side anomaly, not a
        decode bug (the decode follows the official float32 type).
        Record the outcome; do not "fix" the decode.
      - *Raw-only entities (no unit, no device class — plain integers):*
        *(2026-12-22 update: `load_backup_power` (35169, ×1 W) and `bms_power`
        (37080, S32 W negative = charge) PROMOTED to scaled W entities after
        two-state field evidence — see `docs/registers.md`. Remaining raw set:
        35001, 35171, 37004/37005, 37076, 45350.)*
        `sensor.inverter_rated_power_raw` (observed **16384**),
        `sensor.inverter_load_total_power_raw` (**137**; never tracked load
        in any observed state — #4 closure: stays raw/do-not-use),
        `sensor.battery_bms_max_charge_current_raw` (**471**),
        `sensor.battery_bms_max_discharge_current_raw` (**489** → **263**
        between discharge and charge states — state-dependent, stays raw),
        `sensor.battery_bms_rated_capacity_raw` (**942** morning / **9420**
        evening — suspect mislabel, stays raw),
        (promoted 2026-12-22, no longer raw: `sensor.inverter_load_backup_power`
        35169 ×1 W — 891/1239/1051/1024 W evidence; `sensor.battery_bms_power`
        37080 S32 W — −1642/−672 charge vs +7210 discharge evidence).
        Cross-check each against the SEMS app
        where a comparable figure exists (battery max current, capacity,
        house load); record which plausible scale (if any) matches —
        that is what promotes a raw entity to a scaled one later.
        *(Owner-verified 2026-12-22: issue #4 closure — S/T phases zero ✓,
        MPPT sum ✓, raw cross-checks ✓, SOH 100 ✓; energy-totals anomaly
        CONFIRMED device-side (probe 08:20: literal [0,0] words while real
        energy flowed) — recorded, decode NOT fixed, state_class stays
        withheld.)*
      - *BMS SOH:* `sensor.battery_state_of_health` = **100 %**
        (plain integer percent, validated `0..100`).
      - *Fail-safe coverage:* the §4.4 unplug test now also makes all 44
        telemetry entities unavailable (they ride the same slow-tier
        failure budget); the fast-tier entities must be unaffected.

## 5. Plausibility ranges

- [x] **SOC:** `sensor.battery_state_of_charge` stays within **0–100 %** at
      all times; no `NaN`/`unknown` flicker during normal operation. The
      coordinator itself validates the decoded value against 0–100 and
      treats an out-of-range reading as a read failure (→ unavailable after
      3 consecutive), so a bogus decode cannot silently flow through — a
      `SOC @37007 out of range` warning in the logs is a hard stop, not a
      blip. Reference observation: the last live probe read **92 %** on
      **2026-12-21** (decimal address 37007, FC03, plain integer percent).
      *(Owner-verified 2026-12-21/22: issue #1 — SOC live at 96 %; issue #4
      — probes read 9 % / 63 % across charge/discharge states; no
      out-of-range warnings or flicker reported in any closure comment.)*
- [x] **Powers within nameplate limits (ticket #2 entities now live):**
      `sensor.battery_power`, `sensor.battery_current`,
      `sensor.inverter_pv_power`, `sensor.inverter_power` and
      `sensor.meter_grid_exchange` stay within nameplate limits. Reference
      nameplate: inverter GW9.999K-EHA-G20 → 9.999 kW class; battery per
      GW9.0-BAT-D-G20 datasheet. Field-verified reference observation
      (2026-12-21, charging): battery power −504…−713 W, battery current
      −4.1 A, PV power 2435–2446 W, inverter power 1496–1719 W, grid
      exchange −128…+33 W. Any power value outside the nameplate is a
      decode bug, not a rounding artifact.
      *(Owner-verified 2026-12-21/22: issue #2 closure — all field items
      verified; issue #4 probes — discharge 7.35 kW / charge −509/−596 W,
      all within nameplate; no decode-bug report.)*
- [x] **Grid-exchange sign cross-check (ticket #2 pending item):**
      RESOLVED 2026-12-21 during an owner-verified ~6 kW export (battery
      discharging): 35139 read +6009 W, meter total 36025 agreed at
      +6027 W → **positive = export, negative = import** (signed mirror).
      PENDING flag cleared in strings.json/translations (commit fa05045).
      Optional residual: observe a negative value during the next charging
      session.
- [x] **Dashboard plausibility vs SEMS:** during the demo-dashboard field
      test, compare the power-flow values against the SEMS app at the
      same moment (PV, battery charge/discharge, grid exchange); they
      should agree within metering tolerance.
      *(Owner-verified 2026-12-22: issue #2 closure — dashboard plausibility
      vs SEMS app ✓ ("pretty much reflecting the app"); issue #4 — dashboard
      plausibility ✓, MPPT sum ✓.)*
- [x] **No unavailable storms:** unavailable transitions only coincide with
      real network/dongle events (§4.4), never spontaneously.
      *(Owner-verified 2026-12-22: issue #1 — overnight soak on dev.3 with
      "no unavailable storms, no log spam".)*

## 6. Multi-hour soak

- [x] Run **≥ 4 hours (overnight preferred)** with the dongle connected and
      the integration loaded.
      *(Owner-verified 2026-12-22: issue #1 — "Soak criterion met — dev.3
      ran overnight unattended with no issues reported (owner considers
      Phase 7 complete)".)*
- [x] Pass criteria: no unavailable transition without a matching physical
      event; no error/warning spam in `custom_components.goodwe_eha` logs;
      SOC stays in 0–100 and tracks real charge/discharge; the ~2 s cadence
      is still observable after the soak; HA memory for the integration does
      not grow unbounded (optional: Settings → System → Info).
      *(Owner-verified 2026-12-22: issue #1 — same comment: no unavailable
      storms, no log spam; SOC tracking confirmed by the #4 probe series
      (96 % → 92 % → 63 % → 9 % across the soak window). Memory-growth
      check was optional and not separately reported.)*

## 7. Update-path check (HACS update → new version loads without manual copying)

### 7.1 Dev-tag convention (recommended, verified against HACS behavior)

- Dev tags: **`v0.1.0-dev.N`** (N = 1, 2, 3, …) on commits of `integration`.
- **Publish each dev tag as a GitHub release** (pre-release checkbox
  *unchecked*). A tag without a release is invisible to HACS; without any
  release HACS tracks the default branch (`main`) instead — and `main`
  currently lags `integration`.
- HACS/Marketplace downloads the **tag tree** (not the branch), so tags on
  `integration` work even though the default branch is `main`.
- The default installed/updated version is the **latest non-pre-release
  release tag** (verified in HACS `version_to_download`); a new release makes
  the repository show an update.
- If you ever mark a release as *pre-release* instead, it is hidden unless
  the repository's **Pre-release** switch is turned on (Marketplace: open the
  repository page and enable the Pre-release switch/entity; HACS ≤ 2.x-era:
  ⋮ → Redownload → "Need a different version?"). The unchecked convention
  avoids that extra step.
- **`v0.1.0` (no suffix) is reserved** for ticket #6's release gate — the
  first stable release should match the manifest `version` (`0.1.0`).
- Put the first `v0.1.0-dev.1` on the current tip of `integration` (after
  the ticket #1 review fixes, `be89f86` or later) so the field test runs
  against reviewed code.

### 7.2 Update test steps **[USER]**

1. Note the currently installed version (repository page in
   Marketplace/HACS shows the version tag).
2. Make any observable change on `integration` (or reuse the next planned
   one), tag the tip `v0.1.0-dev.(N+1)` and publish it as a GitHub release
   (unchecked pre-release).
3. In Marketplace/HACS, open the repository → it should offer an **update**
   to the new tag (use "Check for updates"/refresh if needed).
4. Click **Update/Install**, then **restart HA** when the restart-required
   issue appears (updates always need the restart; first installs do not).
5. Verify **without touching any file**: the new version's behavior/entities
   are live (e.g. the version shown matches the new tag; a change introduced
   in that release is visible). No manual copying may be needed at any point.
6. Roll back (optional): ⋮ → reinstall/choose the previous version tag →
   restart → old version live again.

## 8. Path B — manual-copy fallback (works while the repo stays private)

Literal steps (Home Assistant developer docs: copy the integration folder
into `/config/custom_components/`, restart HA):

1. Get the code onto the server. If the repo is private, git will prompt for
   credentials — username `Yobbo69`, password `<YOUR_GITHUB_PAT>` (your
   token, typed only into the server's prompt; see §0.3):
   ```bash
   git clone --depth 1 --branch integration https://github.com/Yobbo69/goodwe-eha-g20-local.git /tmp/goodwe-src
   ```
   (Alternatively: GitHub → Code → Download ZIP on the `integration` branch,
   then unzip on the server. No token needed if you are logged in via the
   browser.)
2. Copy the integration folder into the HA config directory:
   ```bash
   cp -r /tmp/goodwe-src/custom_components/goodwe_eha <config>/custom_components/
   ```
   Create `<config>/custom_components/` if it does not exist.
3. **Restart Home Assistant** (custom components are detected at startup;
   the GUI restart under Settings → System → Restart is sufficient).
4. Add the integration via the UI exactly as in §3 (checks 3.1–3.4 apply).
5. Update path for manual installs: repeat steps 1–3 with the new tag/commit
   (there is no HACS update button on this path — that is precisely what §7
   validates for the HACS path).

## 9. Teardown (if the field test is abandoned)

1. Settings → Devices & services → the GoodWe EHA G20 entry → **Delete**.
2. HACS/Marketplace path: repository page → ⋮ → **Remove** (deletes
   `<config>/custom_components/goodwe_eha/`). Manual path: delete the folder
   yourself.
3. Restart HA.

---

## Sign-off

**Results 2026-12-21/22:** the owner ran the field test against the real
dongle over 2026-12-21/22 on `v0.1.0-dev.1` → `dev.3` via the HACS custom-
repository path. Evidence lives in the closure comments of issues
[#1](https://github.com/Yobbo69/goodwe-eha-g20-local/issues/1),
[#2](https://github.com/Yobbo69/goodwe-eha-g20-local/issues/2),
[#4](https://github.com/Yobbo69/goodwe-eha-g20-local/issues/4) and
[#5](https://github.com/Yobbo69/goodwe-eha-g20-local/issues/5) — each ticked
item above cites its source inline. Items with no owner-reported evidence
(§3.5 reconfigure/options dialogs, §4.3 pymodbus version display) are
deliberately left unticked with a note. The §4.5 energy-totals anomaly
(36015/36017) was confirmed **device-side** by the owner's 2026-12-22 08:20
probe — recorded, decode intentionally not "fixed".

| Section | Check | Result (pass/fail + date) |
|---|---|---|
| 1 | Custom repository added | Pass 2026-12-21 — issue #1: installed via HACS custom repository (repo made public, release v0.1.0-dev.1) |
| 2 | Files installed | Pass 2026-12-21 — issue #1: integration set up from the HACS install; config flow accepted the dongle, SOC sensor live (96 %) |
| 3.1–3.4 | Config-flow checks | Pass 2026-12-22 — issue #1: Phase 3 negative tests (bogus host, duplicate guard, re-add) on dev.3 + closure comment. §3.5 (optional) NOT field-verified |
| 4.1–4.5 | Runtime checks | Pass 2026-12-21/22 — issues #1/#2/#4/#5: entity shape, cadence (Phase 2), fail-safe (Phase 6 unplug test), 44 telemetry entities + anomaly watch. §4.3 (pymodbus version display) NOT field-verified |
| 5 | Plausibility ranges | Pass 2026-12-22 — issue #2 closure: dashboard plausibility vs SEMS ✓, grid-exchange sign resolved 2026-12-21 (+6009 W export) with zero-crossing re-observed 2026-12-22; SOC/powers within range across the #4 probe series |
| 6 | Multi-hour soak | Pass 2026-12-22 — issue #1: dev.3 ran overnight unattended, no unavailable storms, no log spam |
| 7 | Update path (HACS) | Pass 2026-12-22 — issue #5: "dev.3 update via HACS ✓"; issue #1: dev.1 → dev.3 updates with no manual copying |
| 8 | Manual-copy fallback (if used) | N/A — HACS path used throughout; §8 never exercised |

---

## Sources (verified 2026-12-21)

- HACS custom-repository flow: https://www.hacs.xyz/docs/faq/custom_repositories/
- HACS private-repository constraint: https://www.hacs.xyz/docs/faq/private_repositories/
- HACS integration repository requirements (layout, manifest keys, brand
  assets): https://www.hacs.xyz/docs/publish/integration/
- HACS general requirements + hacs.json keys + "Versions" (releases vs tags,
  default-branch fallback): https://www.hacs.xyz/docs/publish/start/
- HACS 2026.11 → Marketplace transition: https://www.hacs.xyz/docs/use/configuration/basic/
- HACS source (hacs/integration@main): `custom_components/hacs/utils/validate.py`
  (hacs.json + manifest schemas), `custom_components/hacs/repositories/base.py`
  (`version_to_download`, `can_download`, release/prerelease handling,
  `async_post_installation` restart semantics in
  `repositories/integration.py`).
- Home Assistant core @2026.12.0: `homeassistant/package_constraints.txt`
  (`pymodbus==3.13.1` pin — "This ensures all use the same version"),
  `homeassistant/components/marketplace/strings.json`
  (GitHub connection "only reads public information"),
  `marketplace/websocket/repositories.py` (`marketplace/repositories/add` —
  URL + category only, no token field), `script/hassfest/manifest.py` +
  `packages/hassfest/hassfest/model.py` (manifest rules — see
  `docs/packaging-validation.md`).
- Manual custom-integration install: https://developers.home-assistant.io/docs/development_tips
- Marketplace/HACS pre-release switch flow (community-verified on current
  Marketplace): https://github.com/BottlecapDave/HomeAssistant-OctopusEnergy/blob/develop/_docs/faq.md