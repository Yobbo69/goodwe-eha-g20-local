"""Shared fixtures for the GoodWe EHA G20 local integration tests.

Uses pytest-homeassistant-custom-component (HA test framework). The repo
root's ``custom_components/goodwe_eha`` is discovered via the
``enable_custom_integrations`` fixture.
"""

from __future__ import annotations

import socket

import habluetooth.util as _habluetooth_util
import pytest
import pytest_socket

if not hasattr(_habluetooth_util, "recover_adapter"):
    # habluetooth 10 renamed recover_adapter -> recover_adapter_with_result;
    # PHACC 0.13.375 still patches the old name in its autouse session
    # fixture. Alias it so the patch target exists.
    vars(_habluetooth_util)["recover_adapter"] = (
        _habluetooth_util.recover_adapter_with_result
    )

try:
    import bluetooth_auto_recovery as _bar

    if not hasattr(_bar, "recover_adapter"):
        vars(_bar)["recover_adapter"] = _bar.recover_adapter_with_result
except (ImportError, AttributeError):
    pass

pytest_plugins = "pytest_homeassistant_custom_component"


_LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost", None, b"\x7f\x00\x00\x01")


def _patched_disable_socket(allow_unix_socket: bool = False) -> None:
    """pytest_socket.disable_socket that still allows 127.0.0.1.

    PHACC disables *all* socket creation, but on Windows merely creating an
    asyncio event loop needs socket.socketpair() (Proactor self-pipe), and
    our fake Modbus dongle listens on loopback. Everything outside
    127.0.0.1/::1/localhost stays blocked, preserving PHACC's guard intent.
    """
    del allow_unix_socket
    real_socket = pytest_socket._true_socket
    real_connect = pytest_socket._true_connect

    class LoopbackSocket(real_socket):  # type: ignore[valid-type, misc]
        """socket subclass: creation allowed; connects restricted to loopback."""

        def connect(self, address):  # type: ignore[override]
            host = address[0] if isinstance(address, tuple) else address
            if host in _LOOPBACK_HOSTS:
                return real_connect(self, address)
            raise pytest_socket.SocketConnectBlockedError(["127.0.0.1"], str(host))

        def connect_ex(self, address):  # type: ignore[override]
            host = address[0] if isinstance(address, tuple) else address
            if host in _LOOPBACK_HOSTS:
                return real_socket.connect_ex(self, address)
            raise pytest_socket.SocketConnectBlockedError(["127.0.0.1"], str(host))

        def bind(self, address):  # type: ignore[override]
            host = address[0] if isinstance(address, tuple) else address
            if host in ("127.0.0.1", "::1", "localhost", "", None):
                return real_socket.bind(self, address)
            raise pytest_socket.SocketBlockedError()

    socket.socket = LoopbackSocket  # type: ignore[misc, assignment]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable loading of the custom integration under test."""
    del enable_custom_integrations


@pytest.fixture
async def dongle():
    """Shared fake GoodWe Modbus TCP dongle fixture."""
    from .helpers import Dongle

    d = Dongle()
    await d.start()
    yield d
    await d.close()


def pytest_configure() -> None:
    """Swap PHACC's blanket socket disable for a loopback-only variant.

    PHACC's own pytest_runtest_setup calls pytest_socket.disable_socket()
    for every test; on Windows that breaks asyncio event-loop creation
    (socketpair) before any test code runs. This runs at configure time so
    the patched function is in place when PHACC's per-test hook fires.
    """
    pytest_socket.disable_socket = _patched_disable_socket
