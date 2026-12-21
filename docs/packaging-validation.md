# Packaging Validation Record (ticket #3)

What was validated for the HACS/HA install loop, against which rules, with
which sources, and what was fixed. Reproducible: run

```bash
PYTHONPATH= uv run python scripts/validate_packaging.py
```

in the PHACC test environment (Python ≥ 3.14 via `uv`;
`pytest-homeassistant-custom-component` 0.13.375 pins
`homeassistant==2026.10.4` — the nearest PHACC release to the 2026.12
target; the test env resolves/installs `pymodbus` 3.16.3 against the
`>=3.11.2` floor in `requirements_test.txt`).

**Result at ticket-#3 time: 28/28 checks passed** (after the fixes listed
in §4). Post-ticket-#4 review added hassfest-parity translation validation
(Section 7 of `scripts/validate_packaging.py`), switched the script to
`probatio` directly, fixed the requirements satisfaction check to assert
`satisfies` for every entry in `manifest.json`, and added
`.github/workflows/ci.yml` running pytest, `validate_packaging.py`, and
`home-assistant/actions/hassfest`. The same run also exercises the real Home
Assistant loader path, so "it validates" means real HA 2026.10.4 code
discovered and loaded the integration from a temp config directory laid out
exactly like a HACS install (`<config>/custom_components/goodwe_eha/`).

## 1. Repository layout

Rule source: HACS integration requirements —
https://www.hacs.xyz/docs/publish/integration/ ("one integration per
repository", everything under `custom_components/<domain>/`, `hacs.json` and
README in the root) and the runtime structure check in hacs/integration@main
`custom_components/hacs/repositories/integration.py` (`validate_repository`:
first directory under `custom_components/`, `manifest.json` inside it).

Checked: exactly one directory under `custom_components/` (`goodwe_eha`);
`__init__.py`, `manifest.json`, `strings.json`, `translations/en.json`
present inside it; `hacs.json` + `README.md` in the repo root. All pass.

Note: `translations/en.json` is a full copy with no `[%key:...]` references,
so the HA custom-integration localization rule
(https://developers.home-assistant.io/docs/development_tips) is satisfied.

## 2. hacs.json

Rule source: `HACS_MANIFEST_JSON_SCHEMA` in hacs/integration@main
`custom_components/hacs/utils/validate.py` (vendored verbatim into
`scripts/validate_packaging.py`, including the `LOCALE` country list from
`custom_components/hacs/const.py`): `name` required (string); optional
`content_in_root`, `country` (ISO-3166 alpha-2 string or list), `filename`,
`hacs`, `hide_default_branch`, `homeassistant` (string),
`persistent_directory`, `render_readme` (bool), `zip_release` (bool);
**`extra=PREVENT_EXTRA`** (unknown keys fail). Key documentation:
https://www.hacs.xyz/docs/publish/start/ and
https://contributors.home-assistant.io/marketplace/reference/hacs-json/.

Checked and passing: `name` ✓; `render_readme` (bool) ✓; `country: ["AU"]`
("AU" ∈ LOCALE) ✓; no unknown keys ✓; `zip_release`/`filename` rule not
applicable (neither set) ✓.

### 2.1 The `homeassistant` minimum-version gate (semantic check beyond the schema)

The schema only checks the type. The *semantic* gate lives in hacs/integration@main
`custom_components/hacs/repositories/base.py`:

- `can_download`: when the repo has releases,
  `version_left_higher_or_equal_then_right(ha_version.string, homeassistant)`
  must hold, else the repository cannot be downloaded/updated.
- Download time: `ha_version < target_manifest.homeassistant` raises
  "This version requires Home Assistant X or newer."

Both compare with `awesomeversion` (the library HA itself uses). The
validation script replays the gate with the real `awesomeversion`
(25.8.0 in the test env) for candidate server versions.

**Finding (fixed):** with `"homeassistant": "2026.12"` (two segments),
`awesomeversion` treats `2026.12` and `2026.12.0` as *incomparable* for
ordering (`AV("2026.12.0") > AV("2026.12")` is `False`), so the gate
**rejected** a server running exactly `2026.12.0` — the target release —
once the repository had releases. Measured before the fix:
`min='2026.12'` → 2026.12.0 allowed=**False**, 2026.12.1 allowed=True,
2026.11.9 rejected=True. After the fix (`"2026.12.0"`): 2026.12.0
allowed=True, 2026.12.1 allowed=True, 2026.11.9 rejected=True. The
three-segment form also matches the documented convention
(`"2026.11.0"` in the hacs.json reference docs). Beta servers would need
`"2026.12.0b0"` (the `b0` suffix rule, hacs.xyz/docs/publish/start) — not
needed for the stable 2026.12 target.

## 3. manifest.json

Rule sources:

- **HACS schema:** `INTEGRATION_MANIFEST_JSON_SCHEMA` in the same HACS file
  (`utils/validate.py`): required `codeowners` (list), `documentation`
  (URL, via HA's `config_validation.url`), `domain` (str), `issue_tracker`
  (URL), `name` (str), `version` (coerced to `AwesomeVersion`);
  `extra=ALLOW_EXTRA`. Matches the documented minimum key set at
  https://www.hacs.xyz/docs/publish/integration/.
- **Home Assistant manifest rules:** `CUSTOM_INTEGRATION_MANIFEST_SCHEMA` +
  `validate_manifest` in home-assistant/core@2026.12.0
  `script/hassfest/manifest.py`, with the `IntegrationType` enum from
  `packages/hassfest/hassfest/model.py`@2026.12.0 and the developer
  reference https://developers.home-assistant.io/docs/creating_integration_manifest/.
  Re-expressed with `voluptuous` in the validation script because hassfest
  now depends on `probatio` (not present in the PHACC env); the rule set is
  identical.

Checked and passing:

| Rule | Value | Result |
|---|---|---|
| HACS required keys (codeowners/documentation/domain/issue_tracker/name/version) | all present | pass |
| `version` parseable (hassfest `verify_version`: CALVER/SEMVER/SIMPLEVER/BUILDVER/PEP440) | `0.1.0` → SEMVER | pass |
| `version` present (required for custom integrations, hassfest `validate_version`) | `0.1.0` | pass |
| `domain` == directory name (hassfest `validate_manifest`) | `goodwe_eha` | pass |
| `domain` valid lowercase identifier | `goodwe_eha` | pass |
| No collision with a core integration directory | core has `goodwe` (cloud/SEMS, verified present in core@2026.12.0); `goodwe_eha` distinct; real loader reports `overwrites_built_in=False` | pass |
| `iot_class` ∈ supported set | `local_polling` | pass |
| `integration_type` ∈ `IntegrationType` | `device` | pass |
| `documentation` https, not a core-docs URL (hassfest custom rule) | repo URL | pass |
| `issue_tracker` https URL | repo issues URL | pass |
| `codeowners` list of `@user` | `["@Yobbo69"]` | pass |
| `requirements` PEP 508 (parsed with `packaging.requirements.Requirement`) | `pymodbus>=3.11.2`; HA core 2026.12 pins `pymodbus==3.13.1` (`package_constraints.txt` — satisfies the floor); test-env pymodbus 3.16.3 also satisfies | pass |
| `config_flow` bool | `true` | pass |

### 3.1 Real HA load path

`homeassistant.loader.async_get_custom_components` (HA 2026.10.4) against a
temp config directory containing `custom_components/goodwe_eha/` (the exact
layout HACS installs): the integration is discovered, the manifest is read,
and the loader reports `config_flow=True`, `integration_type=device`,
`iot_class=local_polling`, `version=0.1.0`,
`requirements=['pymodbus>=3.11.2']`, `overwrites_built_in=False`. Pass.
(Re-run after the `be89f86` merge: 28/28 again.)

## 4. Fixes made by this validation

1. **`hacs.json`: `"homeassistant": "2026.12"` → `"2026.12.0"`** — the
   two-segment form fails HACS's AwesomeVersion gate against a server
   running exactly `2026.12.0` (§2.1). Measured before/after with the real
   library and the real gate code. *Convergence note:* the ticket #1 review
   fix on `integration` (`be89f86`) made the identical change
   independently; the merge auto-resolved with no semantic conflict.
2. **`manifest.json`: removed the `$schema` key** — it pointed at
   `http://json.schemastore.org/home-assistant`, which returns **404**
   (verified 2026-12-21). Dead editor-hint URL; no HACS/HA rule uses it.
   (`be89f86` kept the key; this removal survived the merge.)
3. **Added `custom_components/goodwe_eha/brand/icon.png`** — HACS
   integration-repo requirements list brand assets ("you must provide brand
   assets … a `brand` directory … with at least an `icon.png`",
   hacs.xyz/docs/publish/integration); HACS's brands validator
   (`validate/brands.py`) looks for `custom_components/<domain>/brand/icon.png`
   for non-`content_in_root` integrations and falls back to the HA brands
   repository, where `goodwe_eha` is not listed. The icon is a simple
   programmatically-generated 128×128 PNG (battery glyph); replace it with
   proper artwork any time.

## 5. Version / tagging strategy (decision record)

- No tags exist yet; **`v0.1.0` is reserved for ticket #6's release gate**
  and must match the manifest `version` (`0.1.0`).
- Dev tags for HACS update-path testing: **`v0.1.0-dev.N`** on `integration`
  commits, **published as GitHub releases with the pre-release checkbox
  unchecked**. Rationale (all verified against hacs/integration@main code +
  docs):
  - HACS versions come from the releases API; bare tags are invisible
    ("Just publishing tags is not enough, you need to publish releases" —
    hacs.xyz/docs/publish/start).
  - With zero releases HACS tracks the default branch — and this repo's
    default branch is `main`, which currently lags `integration` (at
    ticket-#3 time: `main` = `63d971e`, `integration` = `be89f86`). Dev
    releases make the update path testable without merging to `main` first;
    HACS downloads the *tag* tree, so tags on `integration` work regardless
    of the default branch.
  - The default download version is the latest non-pre-release release tag
    (`version_to_download` → `last_version`); a new release therefore shows
    up as an update automatically. Pre-release-checked releases are hidden
    unless the repository's Pre-release switch is enabled (`show_beta`,
    default `False`).
  - Once releases exist, the `hacs.json` minimum-HA gate activates
    (`can_download` checks it only when the repo has releases) — hence fix
    #1 above matters for the first dev release onward.
- Tags/releases are **user actions** for this ticket: the agent creates no
  tags (ticket instruction) — see `docs/field-test.md` §0.2/§7.

## 6. Test suite

Unchanged code, metadata-only edits; the ticket-1 harness was re-run in the
ticket-#3 worktree after the fixes, and again after merging the integration
tip (`be89f86`, ticket #1 review fixes — the suite grew 16 → 32 tests):

```bash
PYTHONPATH= uv run python run_tests.py
# 32 passed (merged tree; 16 passed pre-merge)
```

(`PYTHONPATH=` prefix required on this Windows machine — the Hermes venv
leaks in otherwise; see the `phacc-windows-harness` skill.)

## 7. What this validation does NOT cover

- **Runtime field behavior** against the physical dongle (that is
  `docs/field-test.md`, executed on the user's HA 2026.12 server).
- **HA 2026.12 exactly**: PHACC pins HA 2026.10.4 (nearest available pin to
  the 2026.12 target). The manifest rules were checked against the
  *2026.12.0 tag* of core's hassfest (identical file to `dev` at validation
  time), and the HACS rules against hacs/integration@main.
- **The HACS/Marketplace UI flow itself** (private-repo visibility, release
  publishing, install clicks) — user actions on the real server, scripted in
  `docs/field-test.md`.