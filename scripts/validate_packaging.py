"""Validate HACS + Home Assistant packaging metadata for this repository.

Runs inside the PHACC test environment (Python >= 3.14, homeassistant
2026.10.4 pinned by pytest-homeassistant-custom-component):

    .venv/bin/python scripts/validate_packaging.py

What is checked, and against which rules (full citations in
docs/packaging-validation.md):

1. Repository layout — HACS integration requirements
   (hacs.xyz/docs/publish/integration): one integration per repository in
   ``custom_components/<domain>/`` at the repo root, ``hacs.json`` and a
   README in the root.
2. ``hacs.json`` against ``HACS_MANIFEST_JSON_SCHEMA`` — vendored verbatim
   from hacs/integration@main ``custom_components/hacs/utils/validate.py``
   (``name`` required; known optional keys; ``extra=PREVENT_EXTRA``).
3. HACS minimum-Home-Assistant-version gate — simulation of
   ``version_left_higher_or_equal_then_right`` / ``can_download`` from
   hacs/integration@main ``custom_components/hacs/repositories/base.py``
   using the real ``awesomeversion`` library HA uses.
4. ``manifest.json`` against ``INTEGRATION_MANIFEST_JSON_SCHEMA`` — vendored
   verbatim from the same HACS file (``codeowners``, ``documentation``,
   ``domain``, ``issue_tracker``, ``name``, ``version`` required).
5. Home Assistant manifest rules for custom integrations —
   ``CUSTOM_INTEGRATION_MANIFEST_SCHEMA`` and ``validate_manifest`` from
   home-assistant/core@2026.12.0 ``script/hassfest/manifest.py`` (domain ==
   directory name, no core-domain collision, ``iot_class`` from the supported
   set, ``integration_type`` from the ``IntegrationType`` enum, ``version``
   present and version-strategy-valid, all ``requirements`` parseable and
   satisfied in the test environment).
6. Real HA load path — ``homeassistant.loader.async_get_custom_components``
   against a temp config directory laid out exactly like a HACS install
   (``<config>/custom_components/goodwe_eha/``).
7. Translations parity with HA Core ``script/hassfest/translations.py`` —
   ``strings.json`` matches ``translations/en.json``, no ``[%key:...]``
   references, strict ``ENTITY_TRANSLATION_SCHEMA`` keys (disallowing
   ``description``), valid flow step keys, no leading/trailing spaces, and
   no inline URLs.
"""

from __future__ import annotations

import asyncio
import importlib.metadata as _md
import json
import pathlib
import re
import shutil
import sys
import tempfile
from functools import lru_cache
from urllib.parse import urlparse

import probatio as vol

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DOMAIN = "goodwe_eha"

# --------------------------------------------------------------------------
# Vendored from hacs/integration@main:
#   custom_components/hacs/const.py  (LOCALE)
#   custom_components/hacs/utils/validate.py (schemas + country validator)
# --------------------------------------------------------------------------
LOCALE = [
    "AF", "AL", "DZ", "AS", "AD", "AO", "AI", "AQ", "AG", "AR", "AM", "AW",
    "AU", "AT", "AZ", "BS", "BH", "BD", "BB", "BY", "BE", "BZ", "BJ", "BM",
    "BT", "BO", "BQ", "BA", "BW", "BV", "BR", "IO", "BN", "BG", "BF", "BI",
    "KH", "CM", "CA", "CV", "KY", "CF", "TD", "CL", "CN", "CX", "CC", "CO",
    "KM", "CG", "CD", "CK", "CR", "HR", "CU", "CW", "CY", "CZ", "CI", "DK",
    "DJ", "DM", "DO", "EC", "EG", "SV", "GQ", "ER", "EE", "ET", "FK", "FO",
    "FJ", "FI", "FR", "GF", "PF", "TF", "GA", "GM", "GE", "DE", "GH", "GI",
    "GR", "GL", "GD", "GP", "GU", "GT", "GG", "GN", "GW", "GY", "HT", "HM",
    "VA", "HN", "HK", "HU", "IS", "IN", "ID", "IR", "IQ", "IE", "IM", "IL",
    "IT", "JM", "JP", "JE", "JO", "KZ", "KE", "KI", "KP", "KR", "KW", "KG",
    "LA", "LV", "LB", "LS", "LR", "LY", "LI", "LT", "LU", "MO", "MK", "MG",
    "MW", "MY", "MV", "ML", "MT", "MH", "MQ", "MR", "MU", "YT", "MX", "FM",
    "MD", "MC", "MN", "ME", "MS", "MA", "MZ", "MM", "NA", "NR", "NP", "NL",
    "NC", "NZ", "NI", "NE", "NG", "NU", "NF", "MP", "NO", "OM", "PK", "PW",
    "PS", "PA", "PG", "PY", "PE", "PH", "PN", "PL", "PT", "PR", "QA", "RO",
    "RU", "RW", "RE", "BL", "SH", "KN", "LC", "MF", "PM", "VC", "WS", "SM",
    "ST", "SA", "SN", "RS", "SC", "SL", "SG", "SX", "SK", "SI", "SB", "SO",
    "ZA", "GS", "SS", "ES", "LK", "SD", "SR", "SJ", "SZ", "SE", "CH", "SY",
    "TW", "TJ", "TZ", "TH", "TL", "TG", "TK", "TO", "TT", "TN", "TR", "TM",
    "TC", "TV", "UG", "UA", "AE", "GB", "US", "UM", "UY", "UZ", "VU", "VE",
    "VN", "VG", "VI", "WF", "EH", "YE", "ZM", "ZW",
]


def _country_validator(values):
    """Vendored verbatim from hacs/integration utils/validate.py."""
    countries = []
    if isinstance(values, str):
        countries.append(values.upper())
    elif isinstance(values, list):
        for value in values:
            countries.append(value.upper())
    else:
        raise vol.Invalid(f"Value '{values}' is not a string or list.", path=["country"])

    for country in countries:
        if country not in LOCALE:
            raise vol.Invalid(f"Value '{country}' is not in {LOCALE}.", path=["country"])

    return countries


HACS_MANIFEST_JSON_SCHEMA = vol.Schema(
    {
        vol.Optional("content_in_root"): bool,
        vol.Optional("country"): _country_validator,
        vol.Optional("filename"): str,
        vol.Optional("hacs"): str,
        vol.Optional("hide_default_branch"): bool,
        vol.Optional("homeassistant"): str,
        vol.Optional("persistent_directory"): str,
        vol.Optional("render_readme"): bool,
        vol.Optional("zip_release"): bool,
        vol.Required("name"): str,
    },
    extra=vol.PREVENT_EXTRA,
)

from awesomeversion import AwesomeVersion, AwesomeVersionStrategy  # noqa: E402
from homeassistant.helpers.config_validation import url as _ha_url_validator  # noqa: E402

INTEGRATION_MANIFEST_JSON_SCHEMA = vol.Schema(
    {
        vol.Required("codeowners"): list,
        vol.Required("documentation"): _ha_url_validator,
        vol.Required("domain"): str,
        vol.Required("issue_tracker"): _ha_url_validator,
        vol.Required("name"): str,
        vol.Required("version"): vol.Coerce(AwesomeVersion),
    },
    extra=vol.ALLOW_EXTRA,
)

# --------------------------------------------------------------------------
# Home Assistant rules (home-assistant/core@2026.12.0):
#   script/hassfest/manifest.py — CUSTOM_INTEGRATION_MANIFEST_SCHEMA +
#     validate_manifest + verify_version + SUPPORTED_IOT_CLASSES
#   packages/hassfest/hassfest/model.py — IntegrationType enum
#   script/hassfest/translations.py — ENTITY_TRANSLATION_SCHEMA + flow keys
# Uses `probatio` directly (Home Assistant Core 2026.9+ validation engine).
# --------------------------------------------------------------------------
SUPPORTED_IOT_CLASSES = [
    "assumed_state",
    "calculated",
    "cloud_polling",
    "cloud_push",
    "local_polling",
    "local_push",
]
INTEGRATION_TYPES = {"device", "entity", "hardware", "helper", "hub", "service", "system"}
_VERSION_STRATEGIES_OK = ("CALVER", "SEMVER", "SIMPLEVER", "BUILDVER", "PEP440")
_CORE_DOC_BASE = "https://www.home-assistant.io/integrations"

_ALLOWED_ENTITY_KEYS = {"name", "state", "state_attributes", "unit_of_measurement"}
_ALLOWED_FLOW_STEP_KEYS = {
    "title",
    "description",
    "data",
    "data_description",
    "sections",
    "menu_options",
    "menu_option_descriptions",
    "submit",
}
_URL_RE = re.compile(r"https?://", re.IGNORECASE)

results: list[tuple[bool, str]] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    results.append((ok, label))
    mark = "PASS" if ok else "FAIL"
    line = f"[{mark}] {label}"
    if detail:
        line += f" — {detail}"
    print(line)


def _iter_leaf_strings(obj: object, path: str = ""):
    if isinstance(obj, dict):
        for key, value in obj.items():
            child = f"{path}.{key}" if path else str(key)
            yield from _iter_leaf_strings(value, child)
    elif isinstance(obj, str):
        yield path, obj


def _validate_translations(integ_dir: pathlib.Path) -> None:
    strings_path = integ_dir / "strings.json"
    en_path = integ_dir / "translations" / "en.json"
    strings_text = strings_path.read_text(encoding="utf-8")
    en_text = en_path.read_text(encoding="utf-8")
    strings_data = json.loads(strings_text)
    en_data = json.loads(en_text)

    check(
        strings_text == en_text,
        "translations: strings.json and translations/en.json match exactly",
    )

    key_refs = [
        path for path, val in _iter_leaf_strings(en_data) if "[%key:" in val
    ]
    check(
        not key_refs,
        "translations: translations/en.json contains no [%key:...] references",
        f"found in {key_refs}" if key_refs else "",
    )

    bad_entity_keys: list[str] = []
    for entity_domain, entries in strings_data.get("entity", {}).items():
        if not isinstance(entries, dict):
            bad_entity_keys.append(f"entity.{entity_domain} (not a mapping)")
            continue
        for trans_key, entry in entries.items():
            if not isinstance(entry, dict):
                bad_entity_keys.append(f"entity.{entity_domain}.{trans_key} (not a mapping)")
                continue
            extra = sorted(set(entry.keys()) - _ALLOWED_ENTITY_KEYS)
            if extra:
                bad_entity_keys.append(
                    f"entity.{entity_domain}.{trans_key}: unexpected {extra}"
                )
    check(
        not bad_entity_keys,
        "translations: entity.<domain>.<key> keys match hassfest ENTITY_TRANSLATION_SCHEMA",
        f"{len(bad_entity_keys)} violation(s): {bad_entity_keys[:3]}" if bad_entity_keys else "",
    )

    bad_flow_keys: list[str] = []
    for section in ("config", "options"):
        steps = strings_data.get(section, {}).get("step", {})
        if not isinstance(steps, dict):
            bad_flow_keys.append(f"{section}.step (not a mapping)")
            continue
        for step_id, step_body in steps.items():
            if not isinstance(step_body, dict):
                bad_flow_keys.append(f"{section}.step.{step_id} (not a mapping)")
                continue
            extra = sorted(set(step_body.keys()) - _ALLOWED_FLOW_STEP_KEYS)
            if extra:
                bad_flow_keys.append(f"{section}.step.{step_id}: unexpected {extra}")
    check(
        not bad_flow_keys,
        "translations: flow step keys match hassfest schema",
        f"{bad_flow_keys}" if bad_flow_keys else "",
    )

    bad_leaves: list[str] = []
    for path, val in _iter_leaf_strings(strings_data):
        if val != val.strip():
            bad_leaves.append(f"{path}: leading/trailing whitespace")
        if _URL_RE.search(val):
            bad_leaves.append(f"{path}: inline URL")
    check(
        not bad_leaves,
        "translations: leaf strings have no outer whitespace or inline URLs",
        f"{bad_leaves}" if bad_leaves else "",
    )


def main() -> int:
    print(f"Validating {REPO_ROOT} (domain: {DOMAIN})\n")

    # ---- 1. repository layout (hacs.xyz/docs/publish/integration) --------
    cc_root = REPO_ROOT / "custom_components"
    subdirs = sorted(p.name for p in cc_root.iterdir() if p.is_dir()) if cc_root.is_dir() else []
    check(
        subdirs == [DOMAIN],
        "layout: exactly one integration directory under custom_components/",
        f"found {subdirs}",
    )
    integ_dir = cc_root / DOMAIN
    for required in ("__init__.py", "manifest.json", "strings.json", "translations/en.json"):
        check((integ_dir / required).is_file(), f"layout: {required} present")
    check((REPO_ROOT / "hacs.json").is_file(), "layout: hacs.json in repo root")
    check((REPO_ROOT / "README.md").is_file(), "layout: README.md in repo root")

    # ---- 2. hacs.json vs HACS_MANIFEST_JSON_SCHEMA ------------------------
    hacs_json = json.loads((REPO_ROOT / "hacs.json").read_text(encoding="utf-8"))
    try:
        HACS_MANIFEST_JSON_SCHEMA(hacs_json)
        check(True, "hacs.json validates against HACS_MANIFEST_JSON_SCHEMA")
    except vol.Invalid as err:
        check(False, "hacs.json validates against HACS_MANIFEST_JSON_SCHEMA", str(err))
    if hacs_json.get("zip_release") and not hacs_json.get("filename"):
        check(False, "hacs.json zip_release/filename rule")
    else:
        check(True, "hacs.json zip_release/filename rule (not applicable)")

    # ---- 3. HACS minimum-HA-version gate simulation -----------------------
    @lru_cache(maxsize=1024)
    def _higher(left: str, right: str):
        lv, rv = AwesomeVersion(left), AwesomeVersion(right)
        if (lv.strategy != AwesomeVersionStrategy.UNKNOWN
                and rv.strategy != AwesomeVersionStrategy.UNKNOWN):
            return lv > rv
        return None

    def vleq(left: str, right: str) -> bool:
        if left == right:
            return True
        return bool(_higher(left, right))

    min_ha = hacs_json.get("homeassistant")
    if min_ha:
        gate_26120 = vleq("2026.12.0", min_ha)
        gate_26121 = vleq("2026.12.1", min_ha)
        gate_2611 = not vleq("2026.11.9", min_ha)
        check(
            gate_26120 and gate_26121 and gate_2611,
            "hacs.json homeassistant minimum passes HACS gate on HA 2026.12.x",
            f"min={min_ha!r}: 2026.12.0 allowed={gate_26120}, "
            f"2026.12.1 allowed={gate_26121}, 2026.11.9 rejected={gate_2611}",
        )
    else:
        check(True, "hacs.json homeassistant minimum (key absent — gate inactive)")

    # ---- 4. manifest.json vs HACS INTEGRATION_MANIFEST_JSON_SCHEMA --------
    manifest = json.loads((integ_dir / "manifest.json").read_text(encoding="utf-8"))
    try:
        INTEGRATION_MANIFEST_JSON_SCHEMA(manifest)
        check(True, "manifest.json validates against HACS INTEGRATION_MANIFEST_JSON_SCHEMA")
    except vol.Invalid as err:
        check(
            False,
            "manifest.json validates against HACS INTEGRATION_MANIFEST_JSON_SCHEMA",
            str(err),
        )

    # ---- 5. Home Assistant manifest rules (hassfest, custom) --------------
    check(manifest.get("domain") == DOMAIN and DOMAIN == integ_dir.name,
          "manifest domain matches directory name (hassfest validate_manifest)")
    check(bool(re.fullmatch(r"[a-z0-9_]+", manifest.get("domain", ""))),
          "domain is a valid lowercase Python identifier")
    check(bool(manifest.get("name")), "manifest has name")
    check(manifest.get("integration_type") in INTEGRATION_TYPES,
          "integration_type in IntegrationType enum (hassfest model.py)",
          str(manifest.get("integration_type")))
    check(manifest.get("iot_class") in SUPPORTED_IOT_CLASSES,
          "iot_class in SUPPORTED_IOT_CLASSES (hassfest manifest.py)",
          str(manifest.get("iot_class")))
    version = manifest.get("version")
    check(bool(version), "manifest has version (required for custom integrations)")
    if version:
        try:
            av = AwesomeVersion(version, ensure_strategy=[
                getattr(AwesomeVersionStrategy, s) for s in _VERSION_STRATEGIES_OK])
            check(True, "manifest version passes hassfest verify_version strategies",
                  f"{version} -> {av.strategy}")
        except Exception as err:  # noqa: BLE001
            check(False, "manifest version passes hassfest verify_version strategies", str(err))
    doc_url = manifest.get("documentation", "")
    parsed = urlparse(doc_url)
    check(parsed.scheme == "https" and not doc_url.startswith(_CORE_DOC_BASE),
          "documentation URL is https and not a core-docs URL (hassfest custom rule)")
    check(bool(manifest.get("issue_tracker")) and urlparse(manifest["issue_tracker"]).scheme == "https",
          "issue_tracker is an https URL")
    check(isinstance(manifest.get("codeowners"), list)
          and all(re.fullmatch(r"@[A-Za-z0-9-]+", c) for c in manifest["codeowners"]),
          "codeowners is a list of @user strings")
    reqs = manifest.get("requirements")
    check(isinstance(reqs, list) and len(reqs) > 0, "requirements is a non-empty list")
    if isinstance(reqs, list) and reqs:
        try:
            from packaging.requirements import Requirement
            from packaging.specifiers import SpecifierSet
        except ImportError:
            check(False, "requirements parse as PEP 508 (packaging unavailable)")
        else:
            for req_str in reqs:
                try:
                    req = Requirement(req_str)
                    installed = _md.version(req.name)
                    satisfies = SpecifierSet(str(req.specifier)).contains(installed)
                    check(
                        satisfies,
                        f"requirement satisfies installed version: {req_str}",
                        f"test-env {req.name}=={installed} satisfies: {satisfies}",
                    )
                except Exception as err:  # noqa: BLE001
                    check(
                        False,
                        f"requirement satisfies installed version: {req_str}",
                        str(err),
                    )
    check(isinstance(manifest.get("config_flow"), bool), "config_flow is a bool")

    # ---- 6. real HA load path ---------------------------------------------
    from homeassistant import loader as ha_loader
    from homeassistant.core import HomeAssistant

    async def _load() -> object:
        tmp = tempfile.mkdtemp()
        try:
            cfg = pathlib.Path(tmp) / "config"
            shutil.copytree(integ_dir, cfg / "custom_components" / DOMAIN)
            sys.path.insert(0, str(cfg))
            hass = HomeAssistant(str(cfg))
            hass.data[ha_loader.DATA_PRELOAD_PLATFORMS] = set()
            hass.data[ha_loader.DATA_COMPONENTS] = {}
            hass.data[ha_loader.DATA_MISSING_PLATFORMS] = {}
            comps = await ha_loader.async_get_custom_components(hass)
            integration = comps.get(DOMAIN)
            try:
                await hass.async_stop()
            except Exception:  # noqa: BLE001
                pass
            return integration
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    integration = asyncio.run(_load())
    check(integration is not None,
          "HA loader discovers the integration (async_get_custom_components, "
          "HA 2026.10.4/PHACC pin)",
          "" if integration else "not discovered")
    if integration is not None:
        check(not integration.overwrites_built_in,
              "integration does not overwrite a built-in core domain")
        core_components = pathlib.Path(sys.modules["homeassistant"].__file__).parent / "components"
        check(not (core_components / DOMAIN).exists(),
              "domain does not collide with a core integration directory",
              f"core has 'goodwe' (cloud/SEMS); '{DOMAIN}' is distinct")
        check(integration.config_flow is True, "loader reports config_flow=True")

    # ---- 7. translations parity with hassfest -----------------------------
    _validate_translations(integ_dir)

    # ---- 8. services.yaml validation (hassfest services parity) -----------
    _validate_services(integ_dir)

    failed = [label for ok, label in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    if failed:
        print("FAILED:")
        for label in failed:
            print(f"  - {label}")
        return 1
    print("ALL CHECKS PASSED")
    return 0


def _validate_services(integ_dir: pathlib.Path) -> None:
    import yaml
    from homeassistant.helpers import selector as ha_selector

    services_path = integ_dir / "services.yaml"
    if not services_path.is_file():
        check(False, "services.yaml: file present")
        return
    check(True, "services.yaml: file present")
    data = yaml.safe_load(services_path.read_text(encoding="utf-8"))
    svc = data.get("set_tou_group") if isinstance(data, dict) else None
    has_fields = isinstance(svc, dict) and isinstance(svc.get("fields"), dict)
    check(has_fields, "services.yaml: set_tou_group defines fields mapping")
    if not has_fields:
        return
    bad_selectors: list[str] = []
    for field_name, field_def in svc["fields"].items():
        if not isinstance(field_def, dict) or "selector" not in field_def:
            continue
        try:
            ha_selector.validate_selector(field_def["selector"])
        except Exception as err:  # noqa: BLE001
            bad_selectors.append(f"{field_name}: {err}")
    check(
        not bad_selectors,
        "services.yaml: field selectors pass HA selector.validate_selector",
        f"{bad_selectors}" if bad_selectors else "",
    )


if __name__ == "__main__":
    raise SystemExit(main())