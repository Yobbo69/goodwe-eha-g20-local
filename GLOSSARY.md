# GoodWe EHA G20 Local

Home Assistant integration context: exposing the GoodWe GW9.999K-EHA-G20 inverter and battery to Home Assistant over local Modbus TCP, with no cloud dependency.

## Language

### Device & connection

**Dongle**:
The GoodWe WiFi/LAN accessory that exposes the inverter's Modbus TCP endpoint on the local network. All communication in this context goes through it.
_Avoid_: gateway, logger, stick

**Decimal address**:
The GoodWe EMS-protocol register addressing scheme — decimal addresses (e.g. 35182, 47547) served via FC03 holding registers, identical to the SEMS cloud API's addressing. This inverter's FC04 space is dead; everything lives in decimal addresses.
_Avoid_: ES map, input register (for this device)

### Inverter behaviour

**Time group**:
One of the inverter's 8 scheduled-behaviour slots: a window (start/end time, days, months) plus power and battery-SOC target. Time groups run under the TOU master switch without changing the base work mode.
_Avoid_: slot, schedule, programme, **channel** (2026-12-22 grilling: "toggle a TOU channel" means toggling a time group's lever — channel is not a domain term here; per-phase R/S/T values are telemetry, not controllable channels)

**Type byte**:
The high byte of a time group's mode register; encodes the schedule type and its on/off state. Writing it is the proven local control lever for toggling a **Time group**.
_Avoid_: enable flag, function code

**EMS mode**:
The inverter's requested operating mode (self-use, charge from PV, import, export, charge/discharge to set power, …) set via the EMS mode registers. Distinct from the running work mode reported as telemetry.
_Avoid_: operation mode (ambiguous between the two)

**Control lever**:
A writable register whose effect on inverter behaviour has been live-verified on the target device. Only levers count as proven control paths; everything else is unverified until tested. The time-group type bytes (`47549` for group 1 and `47555` for group 2) and the fast-charge pair (`47545` enable, `47546` stop SOC) are the live-verified levers to date (TOU bytes verified bidirectionally in the 2026-12-22 soak/lever tests; the fast-charge pair in the 2026-12-23 supervised session — issue #18 / vault A.6: enable engages ≈ −10 kW grid charge, stop SOC gates the firmware auto-stop exactly at target, and the enable register does not self-reset after auto-stop).
_Avoid_: write target, push register

**Opt-in control** (settled 2026-12-22 grilling):
The integration's write surface is off by default; enabling `enable_control` via the reconfigure flow spawns the guarded write path, the time-group lever switches, the fast-charge lever switch + stop-SOC slider (ticket #30), and the group-discovery watchdog. Read-back sensors — including the TOU slot-table summary sensors and standalone config sensors (max grid-charge power, strong charge) — ship unconditionally read-only regardless of the opt-in. v0.1.0's shipped promise — "read-only, no writes to the device" — stays true until the user explicitly enables control. Control writes never join the polling tiers; they travel a dedicated single-flight write path with a whitelist, per-register cooldown, rolling 24-hour write budget, fresh read-modify-write, and write-then-verify.
_Avoid_: control mode (implies inverter state), write mode

### This integration

**Phase system** (ticket #43, 2026-12-23):
The setup-time single/three-phase choice (`CONF_PHASE_SYSTEM`, stored on the config entry, editable via Reconfigure). Default 'three' creates every phase entity; 'single' hides the 20 S/T phase entities (12 inverter + 8 meter) while phase R is always kept. The read plan is unchanged — the S/T registers are still polled, the entities are simply not created.
_Avoid_: phase mode, single-phase mode (for the setting itself)

**Fast tier**:
The ~2-second polling class for live values that automations and dashboards act on (battery/grid/PV power, battery mode). Amended 2026-12-21 (ticket #2): state of charge and work mode are NOT fast-tier values — they move on the order of percent per minute / state per hour and belong to the slow tier.
_Avoid_: real-time tier, live tier

**Slow tier**:
The ~10-second polling class for everything else (state of charge, work mode, PV strings, per-phase values, meter detail, BMS detail, config registers, diagnostic regions). Independently configurable from the fast tier. Amended 2026-12-21 (ticket #4): the telemetry groups (PV strings + MPPT powers, per-phase V/I/freq/power, load powers, meter energy/power/V/I, BMS detail) are now filled in. Amended 2026-12-21 (ticket #5): the read-only config/status registers (EMS modes/setpoints A+B, export limits A+B, work-mode setting, EMS fallback, fast-charge enable/stop-SOC, TOU master switch, battery capacity/min-SOC config) are filled in on this tier.
_Avoid_: background tier

**Diagnostic tier**:
A separate polling class (ticket #5) for the undocumented register regions `48901–49014` and `60001–60255`, running at the slow-tier interval with its own coordinator (`goodwe_eha_diag`), its own failure budget and its own serve-data slot, so undocumented-region drift can never blank the fast/slow tiers or close the shared client. Only the addresses that moved during the 2026-12-21 multi-sample scan are exposed (35 of the ~275 region addresses); every entity is DIAGNOSTIC-category, disabled by default, raw U16, and marked undocumented.
_Avoid_: debug tier, telemetry tier

**Raw-only register**:
A register whose value scale is unresolved (capacity, currents, load conventions, rated power, BMS power); shipped as a raw integer entity — no guessed scaling — until the scale is cross-checked against a trusted source. The entity description must document the uncertainty (what was observed, what the official map claims, why they conflict). Ticket #4 raw-only set (original): 35001 rated power, 35169/35171 load powers, 37004/37005 BMS max currents, 37076 BMS rated capacity, 37080 BMS power. **Promoted 2026-12-22 after two-state field evidence:** 35169 (`×1 W`, tracks house load across discharge and charge states) and 37080 (S32 W, negative = charge — the official map's U32 label is wrong for semantics). Remaining raw-only set: 35001 rated power, 35171 load total (never tracked load — label suspect), 37004/37005 BMS max currents (state-dependent limits: 489→263 observed between SOC states), 37076 BMS rated capacity (suspect-mislabelled). Ticket #5 addition: 45350 battery capacity config — suspect-mislabelled (same 942 as 37076, raw drifted 942→9420, "Ah" implausible for a ~9 kWh pack), shipped raw. The 35 undocumented diagnostic registers are raw U16 by definition (no scale known).