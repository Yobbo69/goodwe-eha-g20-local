"""Pytest entry point for Windows.

Home Assistant's ``homeassistant.runner`` imports ``fcntl`` (POSIX-only) at
module import time, which breaks pytest-homeassistant-custom-component on
Windows before any test runs. This runner installs a minimal stub into
``sys.modules`` first, then delegates to pytest.

Usage::

    PYTHONPATH= uv run python run_tests.py [pytest args...]
"""

from __future__ import annotations

import sys
import types


def _make_stub(name: str, attrs: dict) -> types.ModuleType:
    stub = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(stub, key, value)
    return stub


def _install_posix_stubs() -> None:
    """Stub POSIX-only stdlib modules HA imports unconditionally (Windows)."""
    if "fcntl" not in sys.modules:
        try:
            import fcntl  # noqa: F401
        except ImportError:
            sys.modules["fcntl"] = _make_stub(
                "fcntl",
                {
                    "LOCK_EX": 2,
                    "LOCK_SH": 1,
                    "LOCK_NB": 4,
                    "LOCK_UN": 8,
                    "flock": lambda fd, operation: None,
                    "fcntl": lambda fd, operation, arg: 0,
                },
            )
    if "resource" not in sys.modules:
        try:
            import resource  # noqa: F401
        except ImportError:
            sys.modules["resource"] = _make_stub(
                "resource",
                {
                    "RLIMIT_NOFILE": 5,
                    "getrlimit": lambda which: (1024, 1024),
                    "setrlimit": lambda which, limits: None,
                },
            )


_install_posix_stubs()

import pytest  # noqa: E402

raise SystemExit(pytest.main(sys.argv[1:]))