# Register Map & Field Provenance

Complete FC03 holding-register map for the GoodWe **GW9.999K-EHA-G20** hybrid inverter and **GW9.0-BAT-D-G20** battery (GoodWe WiFi/LAN Kit dongle, default port `502`, unit id `247`).

All addresses are **decimal FC03 holding registers** using **big-endian word order** (high word first, `"AB CD"`). FC04 is dead on this firmware and block walks mislead (`0xFFFF` fills / EXC2), so every batch below is an exact-address FC03 read.

Primary references:
- GoodWe *Third-Party EMS Protocol MODBUS* V1.1.1 / *Modbus Protocol Hybrid* V1.2 PDF
- Community transcription: `voltrus.id/registers/goodwe/hybrid-inverter-ems` (CC BY 4.0)
- Live read-only probes on physical hardware (2026-12-21)

---

## Fast Tier (`goodwe_eha_fast`, default `2 s`)

Three FC03 batches per cycle: `35181 ×4`, `35137 ×4`, `35301 ×2`.

| Address | Regs | Official type / scale | Device | Entity ID | Observations & notes |
|---:|---:|---|---|---|---|
| `35181` | 1 | `S16 ×0.1 A` | Battery | `sensor.battery_current` | Negative = charging, positive = discharging. Observed `-4.1 A` charging. |
| `35182` | 2 | `S32 W` | Battery | `sensor.battery_power` | Negative = charging, positive = discharging. Observed `-504..-713 W` charging. |
| `35184` | 1 | `U16` enum | Battery | `sensor.battery_mode` | `0` none, `1` standby, `2` discharging, `3` charging. Unknown codes render `unknown (<code>)`. |
| `35137` | 2 | `S32 W` | Inverter | `sensor.inverter_power` | Total inverter active power. Observed `1496..1719 W`. |
| `35139` | 2 | `S32 W` | Meter | `sensor.meter_grid_exchange` | **Sign confirmed 2026-12-21 (ticket #2):** positive = export, negative = import (`+6009 W` during ~6 kW export, agreeing with meter total `36025` at `+6027 W`). Earlier observed `-128..+33 W`. |
| `35301` | 2 | `U32 W` | Inverter | `sensor.inverter_pv_power` | Total PV power. Observed `2435..2446 W`. |

---

## Slow Tier (`goodwe_eha_slow`, default `10 s`)

Ten FC03 batches per cycle: `35001 ×1`, `35103 ×16`, `35121 ×15`, `35169 ×4`, `35187 ×1`, `36015 ×12`, `36052 ×6`, `37004 ×5`, `37076 ×1`, `37080 ×2`.

### Inverter — Status & Rated Power

| Address | Regs | Official type / scale | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `35001` | 1 | `U16` (no unit printed) | `sensor.inverter_rated_power_raw` | **RAW-ONLY.** Official map prints no unit while parallel-system mirror `10438` declares `U32 W`. Observed `16384` (`0x4000`) constantly across morning and evening probes — likely bitfield/flag, implausible as W. |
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

### Inverter — Per-Phase V/I/Frequency/Power (`35121..35135`)

Single-phase installation: phase R carries live readings while S and T stay `0` (all three phases are exposed for 3-phase installs). V/I/frequency use `uint16_scaled`.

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
| `35169` | 2 | `S32 W` | `sensor.inverter_load_backup_power_raw` | **RAW-ONLY.** Morning probe saw `891` vs ~1.9 kW implied load. Evening TOU discharge probes saw `1239 → 1051 W` matching implied ~1.0 kW house load (`×1 W` promotion candidate awaiting charging-window confirmation). |
| `35171` | 2 | `S32 W` | `sensor.inverter_load_total_power_raw` | **RAW-ONLY.** Morning probe saw `137`; evening discharge probes saw `-45 → -65 W`. Does not track total house load; meaning unknown. |

### Meter — Energy Totals & Powers (`36015..36026`)

| Address | Regs | Official type / scale | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `36015` | 2 | `float32` (no unit printed) | `sensor.meter_energy_sell` | **Anomaly watch.** Observed `0.0` and not accumulating on 2026-12-21; unit assumed `kWh`. Non-finite IEEE-754 payloads (e.g. `0xFFFF_FFFF` → `NaN`) raise `GoodWeProtocolError`. **`state_class` withheld** until confirmed so unverified stats never enter Energy Dashboard / LTS. |
| `36017` | 2 | `float32` (no unit printed) | `sensor.meter_energy_buy` | **Anomaly watch.** Same as `36015`. |
| `36019` | 2 | `S32 W` | `sensor.meter_power_r` | Phase R active power. |
| `36021` | 2 | `S32 W` | `sensor.meter_power_s` | Phase S active power (single-phase: `0`). |
| `36023` | 2 | `S32 W` | `sensor.meter_power_t` | Phase T active power (single-phase: `0`). |
| `36025` | 2 | `S32 W` | `sensor.meter_power_total` | Observed `0..79 W` morning; `+6027 W` during evening ~6 kW export (agrees with `35139`). |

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

### Battery / BMS (`37004..37008`, `37076`, `37080`)

| Address | Regs | Official type / scale | Entity ID | Observations & notes |
|---:|---:|---|---|---|
| `37004` | 1 | `U16 A` | `sensor.battery_bms_max_charge_current_raw` | **RAW-ONLY.** Observed `471`; implausible as A (`×0.1 → 47.1 A` plausible; promotion candidate awaiting charging-window confirmation). |
| `37005` | 1 | `U16 A` | `sensor.battery_bms_max_discharge_current_raw` | **RAW-ONLY.** Observed `489`; implausible as A (`×0.1 → 48.9 A` plausible; promotion candidate awaiting charging-window confirmation). |
| `37006` | 1 | reserved | *(not exposed)* | Read as part of `37004 ×5` block so SOC/SOH stay in one batch. |
| `37007` | 1 | `U16 %` | `sensor.battery_state_of_charge` | Validated `0..100 %`; out-of-range (e.g. `0xFFFF`) raises `GoodWeProtocolError`. Observed `49 %`, `92 %`, `96 %`. |
| `37008` | 1 | `U16 %` | `sensor.battery_state_of_health` | Validated `0..100 %`; out-of-range raises `GoodWeProtocolError`. Observed `100 %`. |
| `37076` | 1 | `U16 ×0.1 kWh` | `sensor.battery_bms_rated_capacity_raw` | **RAW-ONLY.** Likely mislabelled: GW9.0-BAT-D-G20 datasheet is `9.0 kWh` nominal / `8.7 kWh` usable, and reading drifted between morning (`942`) and evening (`9420`). |
| `37080` | 2 | `U32 W` | `sensor.battery_bms_power_raw` | **RAW-ONLY (shipped unsigned).** Morning saw words `0xFFFF_F996` (`4294965654` unsigned, `-1642` signed — note earlier vault text `-1610` was an arithmetic slip). Evening discharge probes saw `7210 → 7157 W` matching `35182` (`7314/7307 W`), suggesting `U32 W` positive = discharge; awaiting charging-window confirmation. |
