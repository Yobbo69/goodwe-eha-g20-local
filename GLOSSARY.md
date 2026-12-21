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
_Avoid_: slot, schedule, programme

**Type byte**:
The high byte of a time group's mode register; encodes the schedule type and its on/off state. Writing it is the proven local control lever for toggling a **Time group**.
_Avoid_: enable flag, function code

**EMS mode**:
The inverter's requested operating mode (self-use, charge from PV, import, export, charge/discharge to set power, …) set via the EMS mode registers. Distinct from the running work mode reported as telemetry.
_Avoid_: operation mode (ambiguous between the two)

**Control lever**:
A writable register whose effect on inverter behaviour has been live-verified on the target device. Only levers count as proven control paths; everything else is unverified until tested.

### This integration

**Fast tier**:
The ~2-second polling class for live values that automations and dashboards act on (battery/grid/PV power, battery mode). Amended 2026-12-21 (ticket #2): state of charge and work mode are NOT fast-tier values — they move on the order of percent per minute / state per hour and belong to the slow tier.
_Avoid_: real-time tier, live tier

**Slow tier**:
The ~10-second polling class for everything else (state of charge, work mode, PV strings, per-phase values, meter detail, BMS detail, config registers, diagnostic regions). Independently configurable from the fast tier. Amended 2026-12-21 (ticket #4): the telemetry groups (PV strings + MPPT powers, per-phase V/I/freq/power, load powers, meter energy/power/V/I, BMS detail) are now filled in; config/status registers and diagnostic regions remain ticket #5.
_Avoid_: background tier

**Raw-only register**:
A register whose value scale is unresolved (capacity, currents, load conventions, rated power, BMS power); shipped as a raw integer entity — no guessed scaling — until the scale is cross-checked against a trusted source. The entity description must document the uncertainty (what was observed, what the official map claims, why they conflict). Ticket #4 raw-only set: 35001 rated power, 35169/35171 load powers, 37004/37005 BMS max currents, 37076 BMS rated capacity, 37080 BMS power.