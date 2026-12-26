# Register Map & Field Provenance

Complete FC03 holding-register map for the GoodWe **GW9.999K-EHA-G20** hybrid inverter and **GW9.0-BAT-D-G20** battery (GoodWe WiFi/LAN Kit dongle, default port `502`, unit id `247`).

All addresses are **decimal FC03 holding registers** using **big-endian word order** (high word first, `"AB CD"`). FC04 is dead on this firmware and block walks mislead (`0xFFFF` fills / EXC2), so every batch below is an exact-address FC03 read.

Primary references:
- GoodWe *Third-Party EMS Protocol MODBUS* V1.1.1 / *Modbus Protocol Hybrid* V1.2 PDF
- Community transcription: `voltrus.id/registers/goodwe/hybrid-inverter-ems` (CC BY 4.0)
- Live read-only probes on physical hardware (2026-12-21)

---

## Fast Tier (`goodwe_eha_fast`, default `2 s`)

Four FC03 batches per cycle: `35182 ×2`, `35139 ×2`, `35301 ×2`, `35169 ×2`.
Every successful cycle also feeds the decoded `35139` into the DERIVED
grid-energy integrator (`grid_energy.py`, ticket #33 amended scope — see
below); the two derived totals are **displayed on the slow tier** since
2026-12-24. Battery current (`35181`), battery mode (`35184`) and
inverter power (`35137`) re-tiered here → slow the same day.

| Address | Regs | Official type / scale | Device | Entity ID | Observations & notes |
|---:|---:|---|---|---|---|
| `35182` | 2 | `S32 W` | Battery | `sensor.battery_power` | Negative = charging, positive = discharging. Observed `-504..-713 W` charging. |
| `35139` | 2 | `S32 W` | Meter | `sensor.meter_grid_exchange` | **Sign confirmed 2026-12-21 (ticket #2):** positive = export, negative = import (`+6009 W` during ~6 kW export, agreeing with meter total `36025` at `+6027 W`). Earlier observed `-128..+33 W`. **This is the integration source for the derived grid totals** (`sensor.meter_grid_export_total` / `sensor.meter_grid_import_total`, ticket #33 amended scope) **and their midnight-reset daily counterparts** (`sensor.meter_grid_export_today` / `sensor.meter_grid_import_today`, ticket #49). |
| `35301` | 2 | `U32 W` | Inverter | `sensor.inverter_pv_power` | Total PV power. Observed `2435..2446 W`. |
| `35169` | 2 | `S32 W` | Inverter | `sensor.inverter_house_load` | House load. **RE-TIERED slow → fast 2026-12-24** (owner decision — the 2 s rail exists for values automations act on). See *Inverter — Load Powers* below. |

---

## Slow Tier (`goodwe_eha_slow`, default `10 s`)

Thirty-four FC03 batches per cycle: telemetry — `35103 ×16`, `35191 ×8`, `33006 ×2`, `35141 ×4`, `35180 ×1`, `35137 ×2`, `35181 ×1`, `35184 ×1`, `35185 ×1`, `35345 ×4`, `35353 ×12`, `36010 ×4`, `36014 ×1`, `36033 ×2`, `36041 ×2`, `35199 ×13`, `35174 ×3`, `35121 ×15`, `35187 ×1`, `36015 ×12`, `36052 ×6`, `37007 ×2`, `37080 ×2`; config/status (ticket #5) — `42000 ×3`, `42003 ×3`, `47000 ×1`, `47505 ×1`, `47509 ×4`, `47545 ×2`, `47612 ×1`, `45356 ×1`; TOU read-back (ticket #16) — `47547 ×48`, `47606 ×1`, `47616 ×1`. (The `35001`, `35365`, `36001`, `10476`, `37076` and `45350` batches were retired 2026-12-23; `35185` shrank to `×1`; the BMS block re-anchored to `37007 ×2`. Re-tiered fast → slow 2026-12-24: `35137 ×2`, `35181 ×1`, `35184 ×1` in; `35169 ×2` out.)

### Inverter — Status

| Address | Regs | Official type / scale | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `35001` | 1 | `U16` (no unit printed) | — | **RETIRED 2026-12-23** (owner decision — low-value noise): the `sensor.inverter_rated_power_raw` entity and its read were removed. Official map prints no unit while parallel-system mirror `10438` declares `U32 W`; observed `16384` (`0x4000`) constantly — likely bitfield/flag, implausible as W. |
| `35187` | 1 | `U16` enum | `sensor.inverter_work_mode` | `0` wait, `1` on-grid, `2` off-grid, `3` fault, `4` flash (upgrade), `5` power-on self-check. Observed `1` (`on-grid`). Unknown codes render `unknown (<code>)`. |

### Inverter — PV Strings & MPPT Powers (`35103..35118`)

All PV string voltage/current registers are decoded as **unsigned** `U16` (`uint16_scaled`) so a `0xFFFF` fill sentinel reads `6553.5` rather than `-0.1`.

| Address | Regs | Official type / scale | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `35103` | 1 | `U16 ×0.1 V` | `sensor.inverter_pv1_voltage` | Observed `89.6 V`. |
| `35104` | 1 | `U16 ×0.1 A` | `sensor.inverter_pv1_current` | Observed `4.3 A`. |
| `35105` | 2 | `U32 W` | `sensor.inverter_mppt1_power` | Observed `400 W`. |
| `35107` | 1 | `U16 ×0.1 V` | `sensor.inverter_pv2_voltage` | Observed `343.8 V`. |
| `35108` | 1 | `U16 ×0.1 A` | `sensor.inverter_pv2_current` | Observed `4.7 A`. |
| `35109` | 2 | `U32 W` | `sensor.inverter_mppt2_power` | Observed `1659 W`. |
| `35111` | 1 | `U16 ×0.1 V` | `sensor.inverter_pv3_voltage` | String 3 unused on this install (`0`). |
| `35112` | 1 | `U16 ×0.1 A` | `sensor.inverter_pv3_current` | String 3 unused (`0`). |
| `35113` | 2 | `U32 W` | `sensor.inverter_mppt3_power` | Observed `543 W`. |
| `35115` | 1 | `U16 ×0.1 V` | `sensor.inverter_pv4_voltage` | String 4 unused (`0`). |
| `35116` | 1 | `U16 ×0.1 A` | `sensor.inverter_pv4_current` | String 4 unused (`0`). |
| `35117` | 2 | `U32 W` | `sensor.inverter_mppt4_power` | Observed `0 W`. |

### Inverter — PV Energy Totals (`35191..35194`, ticket #34)

Official map V1.2 rows 70/71 — **absent from the voltrus community transcription**;
the official PDF is the source of record. Read-only; one `35191 ×8` slow-tier
batch covers both pairs plus Hour-Total (widened from `×4` by ticket #36).
Field-verified 2026-12-23 by direct probe.

| Address | Regs | Official type / scale | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `35191` | 2 | `U32 ×0.1 kWh` | `sensor.inverter_pv_energy_total` | Total PV production since installation. Probe 2026-12-23: raw `21995` → `2199.5 kWh`. |
| `35193` | 2 | `U32 ×0.1 kWh` | `sensor.inverter_pv_energy_day` | Daily total; midnight reset per official spec — **not yet field-observed**. Probe 2026-12-23: raw `410` → `41.0 kWh`, cross-checked against the owner's app figure. |

`35197` Hour-Total (`U32 ×1 h`) is exposed by ticket #36 via the widened
batch (see the expanded-telemetry section below). `35195..35196` are
undocumented — read as part of the widened batch but never decoded or exposed.

### Expanded Read-Only Telemetry (ticket #36)

Owner-approved exposure of the remaining documented read-only registers from
the 2026-12-23 survey (moderate + high + low value lists; dangerous writable
registers stay out). Field-probed read-only 2026-12-23, unit 247. Decoded
where the probe cross-checked the scale; **RAW-ONLY** where it did not —
raw-only entities carry no device class/unit and an uncertainty note.
Deferred: `35328` extended warning bits (not probed this session).

| Address | Regs | Official type / scale | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `33006` | 2 | `U32 W` | `sensor.inverter_max_pv_power` | PV array sizing limit. Observed `20000`. |
| `35141` | 2 | `S32 var` | `sensor.inverter_ac_reactive_power` | Total AC reactive power. Observed `-537 var`. |
| `35143` | 2 | `S32 VA` | `sensor.inverter_ac_apparent_power` | Total AC apparent power. Observed `2541 VA`; cross-check √(S²−Q²) ≈ 2483 W ≈ live inverter power. |
| `35185` | 1 | `U16` bitfield | `sensor.inverter_warning_code` | **RAW-ONLY.** Observed `0` (no warnings); the official bit table was not extracted — no guessed decoding. (The `35186` safety-country read that shared this batch was retired 2026-12-23 — see below.) |
| `35186` | 1 | `U16` | — | **RETIRED 2026-12-23** (owner decision — low-value noise): the `sensor.inverter_safety_country` entity and its read were removed. Observed `9`; country labels not confirmable from the primary source. |
| `35197` | 2 | `U32 ×1 h` | `sensor.inverter_hour_total` | Accumulated running hours; reset via `45217` (do not touch). Observed `1156`, +1 h since the morning probe ✓. |
| `35345..35348` | 1 each | `U16 ×0.1 A` | `sensor.inverter_mppt1..4_current` | MPPT total currents (not per-string). Observed `4.5/4.6/5.1/0.0 A`. |
| `35353..35358` | 2 each | `S32 var` | `sensor.inverter_phase_r/s/t_reactive_power` | Per-phase reactive power. R `-537`; S/T `0` (single-phase install). |
| `35359..35364` | 2 each | `S32 VA` | `sensor.inverter_phase_r/s/t_apparent_power` | Per-phase apparent power. R `2570`; S/T `0` (single-phase install). |
| `35365` | 1 | `U16` | — | **RETIRED 2026-12-23** (owner decision — low-value noise): the `sensor.inverter_iso_value_raw` entity and its read were removed. Observed `7140`; the PDF's "SF 10, KΩ" would read 71 400 kΩ (implausible) — unit ambiguity unresolved. |
| `35368` | 1 | `S16 ×0.1 °C` | — | **RETIRED 2026-12-23** (#33 amended scope, owner decision): the `sensor.inverter_bms_temperature_raw` entity and its read were removed. Observed `0`; scale never verified in field. |
| `36001` | 1 | `U16` | — | **RETIRED 2026-12-23** (owner decision — low-value noise): the `sensor.inverter_rssi_raw` entity and its read were removed. Observed `0`; the LAN dongle has no WiFi radio. |
| `35180` | 1 | `U16 ×0.1 V` | `sensor.battery_voltage` | Battery pack voltage. Observed `3823` → `382.3 V`. |
| `10476` | 2 | `U32` | — | **RETIRED 2026-12-23** (owner decision — low-value noise): the `sensor.battery_charge_allowance_raw` entity and its read were removed. Observed `270` raw at SOC 49%; ×0.1 kWh vs Wh scales contradict; parallel-system mirrors, not field-validated. |
| `10478` | 2 | `U32` | — | **RETIRED 2026-12-23** (owner decision — low-value noise): the `sensor.battery_discharge_allowance_raw` entity and its read were removed. Observed `25650` raw; same scale contradiction as `10476`. |
| `36003` | 1 | `U16` enum | — | **RETIRED 2026-12-23** (#33 amended scope, owner decision): the `sensor.meter_connect_status` entity and its read were removed. CT wiring check enum (`0` not checked, `1` correct, `2` reverse CT, `4` incorrect); observed `0`. |
| `36010..36013` | 1 each | `S16 ×0.001` | `sensor.meter_power_factor_r/s/t/total` | Power factors. Observed `0.083/1.0/1.0/0.083` (S/T `1.0` = single-phase zero-fill, not meaningful). |
| `36014` | 1 | `U16 ×0.01 Hz` | `sensor.meter_frequency` | Grid frequency at the meter. Observed `5001` → `50.01 Hz`. |
| `36033` | 2 | `S32 var` | `sensor.meter_total_reactive_power` | Total meter reactive power. Observed `-540 var`. |
| `36041` | 2 | `S32 VA` | `sensor.meter_total_apparent_power` | Total meter apparent power. Observed `733 VA`. |

### Energy-Counter Family (`35199..35211`, ticket #39)

Official map V1.2 rows 74–82 — **absent from the voltrus community transcription**
(same blind spot as the PV-energy rows); one `35199 ×13` slow-tier batch covers
the whole family. Day counters are U16, totals U32 (high word first), all
`×0.1 kWh`; day counters are inverter-measured ("Not from BMS" per the map).
Field-probed read-only 2026-12-23, unit 247.

| Address | Regs | Official type / scale | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `35199` | 1 | `U16 ×0.1 kWh` | — | **RETIRED 2026-12-23** (#33 amended scope): read `256` → `25.6 kWh` "grid export today" while the GoodWe app showed **0 kWh exported** and grid exchange never left single-digit watts — the register is wrong on this firmware (stale/mis-scaled mirror, like the dead float32 totals). The batch is still read for `35203..35211`; this address is never decoded. |
| `35200..35201` | — | undocumented | — | Gaps inside the batch — read but **never decoded or exposed** (`35195..35196` precedent). Observed `0` / `727`. |
| `35202` | 1 | `U16 ×0.1 kWh` | — | **RETIRED 2026-12-23** (#33 amended scope): read `38` → `3.8 kWh` "grid import today" vs the app's **1.10 kWh** — and the raw word never moved between probes while the day progressed. Wrong on this firmware; read but never decoded. |
| `35203` | 2 | `U32 ×0.1 kWh` | `sensor.inverter_load_energy_total` | House load since installation, **excludes backup load**. Observed `0/13794` → `1379.4 kWh`. |
| `35205` | 1 | `U16 ×0.1 kWh` | `sensor.inverter_load_energy_day` | Load today, excludes backup load. Observed `267` → `26.7 kWh` — cross-check ✓ (~1.4 kW house load × ~19 h). |
| `35206` | 2 | `U32 ×0.1 kWh` | `sensor.battery_charge_energy_total` | Energy into the battery since installation. Observed `0/8989` → `898.9 kWh`. |
| `35208` | 1 | `U16 ×0.1 kWh` | `sensor.battery_charge_energy_day` | Charge today. Observed `266` → `26.6 kWh`, consistent with SOC 95% solar top-up. |
| `35209` | 2 | `U32 ×0.1 kWh` | `sensor.battery_discharge_energy_total` | Energy out of the battery since installation. Observed `0/8727` → `872.7 kWh`; round-trip 872.7/898.9 ≈ 97% ✓ plausible LiFePO4. |
| `35211` | 1 | `U16 ×0.1 kWh` | `sensor.battery_discharge_energy_day` | **Discharge today — the owner's original ask.** Observed `67` → `6.7 kWh`, consistent with SOC 95% (minimal discharge). |

Grid-energy verdict 2026-12-23 (#33 amended scope): **no register in this
family is trustworthy for grid sell/buy on this firmware.** The float32
totals `36015/36017` are dead (permanent `0.00`) and the day counters
`35199/35202` contradict the GoodWe app (0 kWh exported / 1.10 kWh imported)
and fail the energy balance by ~24 kWh. The remaining counters
(`35203..35211`) balance-checked fine and stay exposed. Cumulative grid
totals are DERIVED from the field-verified `35139` instead — see
*Derived Grid Energy Totals* below.

### Inverter — Temperatures (`35174..35176`, ticket #40)

Official map V1.2 rows 55–57; one `35174 ×3` slow-tier batch. S16 **signed**
`×0.1 °C` — winter negatives must survive (unit-tested). Field-probed
read-only 2026-12-23.

| Address | Regs | Official type / scale | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `35174` | 1 | `S16 ×0.1 °C` | `sensor.inverter_air_temperature` | Inverter internal air temperature. Observed `336` → `33.6 °C`. |
| `35175` | 1 | `S16 ×0.1 °C` | `sensor.inverter_module_temperature` | Power-module temperature. Observed `509` → `50.9 °C`. |
| `35176` | 1 | `S16 ×0.1 °C` | `sensor.inverter_heatsink_temperature` | Heat-sink temperature. Observed `423` → `42.3 °C`. |
| `35227` | — | `S16 ×0.1 °C` (map row 95) | — | **NOT EXPOSED — dropped per kill criterion:** FC03 exception code 2 (illegal data address) on this firmware. Never guess an address that does not answer. |

### Inverter — Per-Phase V/I/Frequency/Power (`35121..35135`)

Single-phase installation: phase R carries live readings while S and T stay `0` (all three phases are exposed for 3-phase installs). V/I/frequency use `uint16_scaled`.

**Phase-system option (ticket #43):** the setup form asks single/three (default three, stored on the config entry, changeable via Reconfigure). Choosing **single** means the 20 S/T phase entities — inverter V/I/freq/power + reactive/apparent, and meter power/voltage/current/power-factor — are never created (no registry entries). Phase R is never gated and the read plan is untouched: the S/T registers stay in their batches; the dongle still reports them, the integration just stops exposing entities. The same gating applies to the meter per-phase rows below and the `35353..35364` reactive/apparent block.

| Address | Regs | Official type / scale | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `35121` | 1 | `U16 ×0.1 V` | `sensor.inverter_phase_r_voltage` | Observed `242.5 V`. |
| `35122` | 1 | `U16 ×0.1 A` | `sensor.inverter_phase_r_current` | No morning observation recorded. |
| `35123` | 1 | `U16 ×0.01 Hz` | `sensor.inverter_phase_r_frequency` | Observed `49.97 Hz`. |
| `35124` | 2 | `S32 W` | `sensor.inverter_phase_r_power` | No morning observation recorded. |
| `35126` | 1 | `U16 ×0.1 V` | `sensor.inverter_phase_s_voltage` | Single-phase: `0`. |
| `35127` | 1 | `U16 ×0.1 A` | `sensor.inverter_phase_s_current` | Single-phase: `0`. |
| `35128` | 1 | `U16 ×0.01 Hz` | `sensor.inverter_phase_s_frequency` | Single-phase: `0`. |
| `35129` | 2 | `S32 W` | `sensor.inverter_phase_s_power` | Single-phase: `0`. |
| `35131` | 1 | `U16 ×0.1 V` | `sensor.inverter_phase_t_voltage` | Single-phase: `0`. |
| `35132` | 1 | `U16 ×0.1 A` | `sensor.inverter_phase_t_current` | Single-phase: `0`. |
| `35133` | 1 | `U16 ×0.01 Hz` | `sensor.inverter_phase_t_frequency` | Single-phase: `0`. |
| `35134` | 2 | `S32 W` | `sensor.inverter_phase_t_power` | Single-phase: `0`. |

### Inverter — Load Powers (`35169..35172`)

| Address | Regs | Official type / scale | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `35169` | 2 | `S32 W` | `sensor.inverter_house_load` | **PROMOTED 2026-12-22** (`×1 W`): tracks house load across discharge (1239 → 1051 W vs implied ~1.0–1.3 kW) and charge (steady 1024 W) states. **RENAMED 2026-12-24** from "Load Backup Power" — the map's "backup load" label is a misnomer; this is the house load. **RE-TIERED slow → fast 2026-12-24** (listed under the Fast Tier table above). 35171 "total load" never tracked anything. |
| `35171` | 2 | `S32 W` | — | **RETIRED 2026-12-23** (owner decision — low-value noise): the `sensor.inverter_load_total_power_raw` entity and its read were removed. Morning probe saw `137`; evening discharge probes saw `-45 → -65 W`. Does not track total house load; meaning unknown. |

### Meter — Energy Totals & Powers (`36015..36026`)

| Address | Regs | Official type / scale | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `36015` | 2 | `float32` (no unit printed) | — | **DEAD — entities RETIRED 2026-12-23** (#33 amended scope): permanent `0.00` across probes (2026-12-21 and 2026-12-23) while the app showed real grid flows. The float32 decode was removed with them; the block is still read for the powers below, never decoded as energy. |
| `36017` | 2 | `float32` (no unit printed) | — | **DEAD — same as `36015`.** |
| `36019` | 2 | `S32 W` | `sensor.meter_power_r` | Phase R active power. |
| `36021` | 2 | `S32 W` | `sensor.meter_power_s` | Phase S active power (single-phase: `0`). |
| `36023` | 2 | `S32 W` | `sensor.meter_power_t` | Phase T active power (single-phase: `0`). |
| `36025` | 2 | `S32 W` | `sensor.meter_power_total` | Observed `0..79 W` morning; `+6027 W` during evening ~6 kW export (agrees with `35139`). |

### Derived Grid Energy Totals (ticket #33 amended scope, 2026-12-23)

No register on this firmware carries trustworthy cumulative grid
import/export (see the verdicts above), so the two cumulative sensors are
**derived** — they integrate the field-verified grid-exchange power `35139`
every fast-tier cycle (~2 s) in `grid_energy.py`. The integration feed
stays on the fast tier; the two **entities are displayed on the slow
tier** (~10 s) since 2026-12-24 — the accumulator is delta-time based,
so the slower display cadence changes nothing about the values, only
how often they refresh:

| Entity ID | Source | Notes |
|---|---|---|
| `sensor.meter_grid_export_total` | `35139` > 0 | kWh, `total_increasing`; not register-backed (`register` attribute absent). Displayed on the slow tier (~10 s). |
| `sensor.meter_grid_import_total` | `35139` < 0 | kWh, `total_increasing`; not register-backed. Displayed on the slow tier (~10 s). |
| `sensor.meter_grid_export_today` | `35139` > 0 | kWh, `total_increasing`; not register-backed. Same integration as the export total, reset at local midnight (ticket #49). |
| `sensor.meter_grid_import_today` | `35139` < 0 | kWh, `total_increasing`; not register-backed. Same integration as the import total, reset at local midnight (ticket #49). |

Mechanics and honest caveats (baked into the entity notes and unit tests):

- **Trapezoidal rule** at fast cadence (the feed is every ~2 s even
  though the entities refresh every ~10 s); accuracy well under 1% for
  household loads — not a revenue-grade meter.
- **Counts only while HA runs.** The lifetime figures start at sensor
  install and will never match the app's lifetime numbers.
- **Restarts persist** the totals (HA `Store`, entry-scoped key); the
  first feed after a restore only re-baselines — no integration across
  the gap. A save is refused until a restore happened, so an unwired
  integrator can never zero real totals.
- **Gaps never fabricate energy:** a feed gap longer than 60 s
  (tier unavailable, HA suspended) re-baselines, and a FAILED read cycle
  re-baselines immediately — the power during an unreadable window is
  unknown.
- Sign convention per `35139`: positive = export, negative = import
  (confirmed 2026-12-21).
- **Daily counters** (ticket #49): the two `*_today` entities integrate
  the same power but reset at local midnight (the HA host's timezone).
  The interval that straddles midnight is credited to the new day.
  They persist with the date they belong to, so a same-day restart
  restores them and a cross-midnight restart starts at zero. The
  midnight drop reads as a meter reset to HA's `total_increasing`
  handling — the standard daily-counter pattern.
- **Kill criterion:** if the derived totals ever drift from observed
  app behaviour beyond the trapezoidal-rule error, re-derive from
  primary sources — do not patch the accumulator.

### Meter — Voltage & Current (`36052..36057`)

Decoded with `uint16_scaled`.

| Address | Regs | Official type / scale | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `36052` | 1 | `U16 ×0.1 V` | `sensor.meter_voltage_r` | Observed `244.0 V`. |
| `36053` | 1 | `U16 ×0.1 V` | `sensor.meter_voltage_s` | Single-phase: `0`. |
| `36054` | 1 | `U16 ×0.1 V` | `sensor.meter_voltage_t` | Single-phase: `0`. |
| `36055` | 1 | `U16 ×0.1 A` | `sensor.meter_current_r` | Observed `1.1 A`. |
| `36056` | 1 | `U16 ×0.1 A` | `sensor.meter_current_s` | Single-phase: `0`. |
| `36057` | 1 | `U16 ×0.1 A` | `sensor.meter_current_t` | Single-phase: `0`. |

### Battery / BMS (`37007..37008`, `37080`)

| Address | Regs | Official type / scale | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `37004` | 1 | `U16 A` | — | **RETIRED 2026-12-23** (owner decision — low-value noise): the `sensor.battery_bms_max_charge_current_raw` entity and its read were removed. Observed `471`; implausible as A (`×0.1 → 47.1 A` plausible). |
| `37005` | 1 | `U16 A` | — | **RETIRED 2026-12-23** (owner decision — low-value noise): the `sensor.battery_bms_max_discharge_current_raw` entity and its read were removed. Observed `489`; implausible as A (`×0.1 → 48.9 A` plausible). |
| `37006` | 1 | reserved | *(not exposed)* | Not read — the BMS block re-anchored to `37007..37008` (SOC + SOH) on 2026-12-23. |
| `37007` | 1 | `U16 %` | `sensor.battery_state_of_charge` | Validated `0..100 %`; out-of-range (e.g. `0xFFFF`) raises `GoodWeProtocolError`. Observed `49 %`, `92 %`, `96 %`. |
| `37008` | 1 | `U16 %` | `sensor.battery_state_of_health` | Validated `0..100 %`; out-of-range raises `GoodWeProtocolError`. Observed `100 %`. |
| `37076` | 1 | `U16 ×0.1 kWh` | — | **RETIRED 2026-12-23** (owner decision — low-value noise): the `sensor.battery_bms_rated_capacity_raw` entity and its read were removed. Likely mislabelled: GW9.0-BAT-D-G20 datasheet is `9.0 kWh` nominal / `8.7 kWh` usable, and reading drifted between morning (`942`) and evening (`9420`). |
| `37080` | 2 | `S32 W` (map says U32 — label wrong for semantics) | `sensor.battery_bms_power` | **PROMOTED 2026-12-22** (S32 W, negative = charge): discharge +7210 tracked `35182` (+7354) within ~2%; charge −672 tracked −509..−596 (two's complement). The U32 raw passthrough rendered charging as ~4.29 billion — the "huge number" owners saw. |

### Inverter — Config/Status (ticket #5, read-only)

Read-only **sensors** of the EMS mode/limit config the app writes. v1 ships **no writable entity anywhere**; control levers are phase 2. Enum labels come from the mbmap rev 4 transcription (see Primary references); `enum_label()` renders `unknown (<code>)` for anything else, so a diverging firmware enum stays visible. Setpoints carry **no `state_class`** until field-confirmed as measurements (meter-energy precedent) — they stay out of LTS/Energy Dashboard.

| Address | Regs | Official type | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `42000` | 1 | `U16` enum (EMS mode A) | `sensor.inverter_ems_mode_a` | Observed `1` = Auto (self-use). |
| `42001` | 2 | `U32 W` (EMS power set A) | `sensor.inverter_ems_power_set_a` | Observed `0` W. |
| `42003` | 1 | `U16` enum (export limit A enable) | `sensor.inverter_export_limit_enable_a` | Observed `1` = Enabled. |
| `42004` | 2 | `S32 W` (export limit A) | `sensor.inverter_export_limit_a` | Observed `6000` W. |
| `47000` | 1 | `U16` enum (work-mode setting) | `sensor.inverter_work_mode_setting` | Observed `0` = General (self-use). Distinct from the running work mode `35187`. |
| `47505` | 1 | `U16` enum (EMS fallback mode) | `sensor.inverter_ems_fallback_mode` | Observed `10` = Keep last mode. |
| `47509` | 1 | `U16` enum (export limit B enable) | `sensor.inverter_export_limit_enable_b` | Observed `1` = Enabled. |
| `47510` | 1 | `S16 W` (export limit B) | `sensor.inverter_export_limit_b` | Observed `6000` W. Official map declares `S16`; signedness is a protocol fact (`int16_signed`), the W scale is taken as printed. |
| `47511` | 1 | `U16` enum (EMS mode B) | `sensor.inverter_ems_mode_b` | Observed `1` = Auto (self-use). |
| `47512` | 1 | `U16` (EMS power set B) | `sensor.inverter_ems_power_set_b` | Observed `0` W. |
| `47545` | 1 | `U16` enum (fast-charge enable) | `sensor.inverter_fast_charge_enable` | Observed `0` = Disabled. **Lever-proven (ticket #30, 2026-12-23):** writable + functional — see Opt-in Control Levers below. |
| `47546` | 1 | `U16 %` (fast-charge stop SOC) | `sensor.inverter_fast_charge_stop_soc` | Observed `100` %. **Lever-proven (ticket #30):** stop-SOC target — see Opt-in Control Levers below. |
| `47612` | 1 | `U16` enum (TOU master switch) | `sensor.inverter_tou_master_switch` | Observed `1` = On. The TOU time-group registers `47547+` are exposed per-group by ticket #16 (see below); app-reflection lag still applies to writes. |

### Inverter — TOU Time Groups & Charge Config (ticket #16, read-only)

| Address | Regs | Official type / scale | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `47547` | 48 | Slot table: 8 groups × 6 regs (group N base = `47547 + (N−1)×6`) | `sensor.inverter_tou_group_1..8` (dynamic — one per **configured** group, never deleted) | Offsets per group: +0 start / +1 end time (**binary** hour:minute — `0x121F` = 18:31), +2 mode (high byte = type byte `0xF9` ON / `0x06` OFF, low byte = days bitmask, bit0 Sun, `0x7F` daily), +3 param 1 **S16 ×0.1 %** (sign = direction: −1000 = charge 100 %, +850 = discharge 85 %), +4 param 2 = target/cut-off SOC %, +5 param 3 = months mask (`0x0FFF` all year; live g1 reads `0x1FFF` — bit 12 undocumented, kept visible). Live 2026-12-22: g1 = 18:31–21:00 **ON** daily discharge +85 % floor 40 %, g2 = 11:01–15:59 **OFF** daily charge −100 % target 100 %, g3–g8 empty. State = human summary; attributes = full decoded view + raw words. Cleared group → sensor unavailable (no registry surgery) + persistent notification under the control opt-in; discovery debounce 3 confirming polls (~30 s), keyed on structure fields only (type-byte reflection is lagged). |
| `47606` | 1 | Claimed per-mille — **unconfirmed** | `sensor.inverter_max_grid_charge_power_raw` | **RAW-ONLY.** Observed `0` (single state); TOU charge slots do **not** honour it (vault A.5). Scale never field-cross-checked — raw-only rule; promote on two-state evidence. |
| `47616` | 1 | Claimed per-mille — **unconfirmed** | `sensor.inverter_parallel_strong_charge_raw` | **RAW-ONLY.** Observed `500` (single state). Scale never field-cross-checked — raw-only rule. |

### Inverter — Opt-in Control Levers (`enable_control`, FC16 qty=1)

Loaded only when `enable_control` is enabled via **Reconfigure** (default off — zero writes when disabled). TOU levers go through `ControlWritePath.write_lever` (fresh FC03 read-modify-write preserving `week_bits`, no-op skip); the fast-charge pair (ticket #30) goes through `ControlWritePath.write` with orchestration-level validation and skip-if-unchanged. All writes share the guard: whitelist, 60 s per-register cooldown, rolling 24h budget of 20 writes, FC03 write-then-verify with no blind retry on mismatch.

| Address | Regs | Encoding | Entities / Service | Observations & notes |
|---:|---:|---|---|---|
| `47545` | 1 | `U16` enum ENABLED_DISABLED (`1` engage, `0` off) | `switch.inverter_fast_charge_lever` / `goodwe_eha.set_fast_charge` | Whitelisted & field-verified 2026-12-23 (issue #18 / vault A.6): `1` engages ≈ −10 kW grid charge; does **not** self-reset after the firmware auto-stop — disable must write `0` explicitly ("enabled" ≠ "charging"). Enable order: `47546` target first, then `47545=1`. |
| `47546` | 1 | `U16 %` stop-SOC target (slider range 10–100) | `number.inverter_fast_charge_stop_soc_target` / `goodwe_eha.set_fast_charge` (`stop_soc`) | Whitelisted & field-verified 2026-12-23: charge auto-stops exactly at target (proven at 50 %). Snapshot semantics: the slider writes nothing; the target reaches the device only on enable. |
| `47549` | 1 | Group 1 `+2` mode word (high = type byte: disabled = `type`, enabled = `255 − type`; low = `week_bits`) | `switch.inverter_tou_group_1_lever` / `goodwe_eha.set_tou_group` | Whitelisted & field-verified bidirectionally (type 6: ON `0xF9`, OFF `0x06`). |
| `47555` | 1 | Group 2 `+2` mode word (same derived encoding) | `switch.inverter_tou_group_2_lever` / `goodwe_eha.set_tou_group` | Whitelisted & field-verified bidirectionally (type 6: ON `0xF9`, OFF `0x06`). |
| `47561+` | 1 | Groups 3–8 `+2` mode words | `switch.inverter_tou_group_3..8_lever` (only when configured and watchdog-confirmed) | **Not whitelisted** — writes are rejected before any I/O with a notification and error until supervised probing confirms behaviour (ticket #18). |

Service `goodwe_eha.set_tou_group` accepts `group` (`1..8`, strict integer), `enabled` (`bool`), and optional `entry_id` (config entry ID for multi-entry setups). On success the slow tier refreshes immediately so the switch and summary sensor reflect read-back truth.

Service `goodwe_eha.set_fast_charge` (ticket #30) accepts `enabled` (`bool`), optional `stop_soc` (`10..100`, strict integer, **enable-only** — rejected together with `enabled=false`), and optional `entry_id`. Enable writes `47546` first, then `47545=1` (a target that does not stick aborts before the enable); disable writes `47545=0` only. Values the device already holds are skipped (zero writes, zero budget).

### Battery — Config/Status (ticket #5, read-only)

| Address | Regs | Official type | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `45350` | 1 | Official `Ah` — suspect mislabel | — | **RETIRED 2026-12-23** (owner decision — low-value noise): the `sensor.battery_capacity_config_raw` entity and its read were removed. Same `942` as `37076`; raw drifted `942 → 9420` across the evening scan; `Ah` is implausible for a ~9 kWh pack (datasheet `9.0 kWh` nominal / `8.7 kWh` usable). Scale unresolved. |
| `45356` | 1 | `U16 %` (min SOC config) | `sensor.battery_min_soc_config` | Observed `5` %. |

---

## Diagnostic Tier — REMOVED 2026-12-23 (owner decision)

The diagnostic tier (`goodwe_eha_diag`, ticket #5) — 35 undocumented-region
sensors, disabled by default — was removed entirely on 2026-12-23 at the
owner's discretion: an empty tier polling nothing is dead weight, and
probing those regions is a one-off read-only activity, not a permanent
10 s poll. Gone with it: the `GoodWeDiagnosticCoordinator`, the
`DIAGNOSTIC_READ_PLAN` / `DIAGNOSTIC_ADDRESSES` / `DIAGNOSTIC_REGION_*`
constants in `const.py`, the 35 entity descriptions, the runtime field and
setup wiring, and the `inverter_diag_*` translation keys.

**Historical note (if this is ever revisited):** the two undocumented
regions (`48901–49014`, `60001–60255`) held ~40 *moving* registers in the
2026-12-21 nine-snapshot scan — 22 moving addresses in `48901–49014` and
13 in `60001–60255` (the exact seeded samples live in this file's git
history). The rest of each region was dominated by addresses that held
constant across all nine snapshots (a ~330-address static block), so
exposing all ~275 blindly would add wire traffic without information.
Those moving registers were likely SEMS-internal telemetry with no scale
ever field-confirmed. A future re-add should start from a fresh read-only
scan and the owner's explicit go-ahead — do not resurrect a permanent
tier for unconfirmed internals.
