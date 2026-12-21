# Use pymodbus for the Modbus transport instead of a hand-rolled socket client

The dongle's TCP stream has a proven desync hazard: one timed-out read on a naive persistent socket shifts every later value by a register (this corrupted a dataset during register scanning). We considered hand-porting the proven transaction-synced raw-socket reader from the probing work, and the marcelblijleven/goodwe library. We chose **pymodbus**, declared in `manifest.json` requirements: it owns MBAP transaction-id matching, timeouts, and reconnection, so we never re-own the socket bug surface. The firmware quirks that matter (FC04 dead, misleading block-read fills) are about *read strategy*, not transport — we keep exact-address batched FC03 reads and never block-walk, regardless of library.

## Considered Options

- **Hand-rolled async client** — zero dependency, direct port of the vault's proven sync pattern, but we maintain socket-level correctness forever.
- **marcelblijleven/goodwe** — proven on this platform, but it brings its own register-map opinions and protocol layer; we want our own map (full capture incl. undocumented regions, tiered cadence).
- **pymodbus (chosen)** — standard for HA integrations, transaction-safe transport; read strategy stays ours.

## Consequences

- `manifest.json` gains a `pymodbus` requirement; HA installs it automatically.
- Read batching/grouping logic lives in our coordinator, not the library.