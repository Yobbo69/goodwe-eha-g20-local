# Build a standalone local-Modbus integration instead of adopting existing GoodWe integrations

Home Assistant already has a native `goodwe` integration and mletenay's experimental HACS version, both reported working on the GW9.999K-EHA-G20 over local Modbus. We decided to build a standalone integration anyway, because the goal is a focused, fully-local device model we own: complete register capture (including undocumented regions found by our own device scan), tiered 2 s/10 s polling, raw-only exposure of scale-ambiguous registers, and phase-2 control via live-verified write levers — none of which the existing integrations prioritise. The known cost is maintenance: we own a register map that others have transcribed, and upstream firmware changes land on us first.

## Considered Options

- **Native HA `goodwe` integration + modbus helpers** — least code, but no fast/slow polling tiers, no TOU type-byte levers, and YAML register helpers are fragile against this firmware's quirks (FC04 dead, misleading block reads, TCP desync hazard).
- **Contribute to mletenay/home-assistant-goodwe-inverter** — free maintenance, but ~99 open issues signal a large surface we don't control, and its priorities differ from ours (battery-first, capture-everything, local-only).
- **Build standalone (chosen)** — we own the map and the cadence; patterns from marcelblijleven/goodwe may be borrowed where licensing permits.

## Consequences

- The integration is a daily-driver commitment: firmware updates may break the map before anyone upstream notices.
- Keeping the register map documented in-repo (and cross-referenced to the official EMS protocol doc) is part of maintenance, not optional.
- This project is separate from the home energy automation work (Node-RED TOU flows); the two may tie in later via HA services, but share no code or decisions for now.