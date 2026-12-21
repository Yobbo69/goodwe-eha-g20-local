"""Shared fixtures for the GoodWe EHA G20 local integration tests.

Uses pytest-homeassistant-custom-component (HA test framework). The repo
root's ``custom_components/goodwe_eha`` is discovered via the
``enable_custom_integrations`` fixture.
"""

from __future__ import annotations

import socket
import sys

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


def _patch_frame_detector() -> None:
    """Normalize path separators for HA's integration-frame detector (Windows).

    ``homeassistant.helpers.frame.get_integration_frame`` matches
    ``"custom_components/"`` with FORWARD slashes; Windows ``co_filename``
    uses backslashes, so integration-frame attribution fails and
    deprecated-API usage from this integration (DeviceInfo ``via_device``)
    lands in the no-integration ERROR path -> RuntimeError in every test
    that sets up a config entry. The same code passes on Linux CI.

    Test-only shim (no production code touched): the original detector
    runs first; only when it raises ``MissingIntegrationFrame`` does the
    normalized fallback re-walk the stack with backslashes replaced. On
    POSIX the original always succeeds, so behavior there is unchanged.
    """
    from homeassistant.helpers import frame as ha_frame

    original = ha_frame.get_integration_frame
    if getattr(original, "_goodwe_windows_shim", False):
        return  # idempotent

    def _normalized_scan(exclude: set | None) -> ha_frame.IntegrationFrame:
        """Re-walk the stack matching integration paths after normalization."""
        excluded = exclude or set()
        frame = sys._getframe(1)
        integration: str | None = None
        matched_path: str | None = None
        index = 0
        found_frame = None
        while frame is not None:
            filename = frame.f_code.co_filename.replace("\\", "/")
            for path in ("custom_components/", "homeassistant/components/"):
                try:
                    idx = filename.index(path)
                    start = idx + len(path)
                    end = filename.index("/", start)
                except ValueError:
                    continue
                integration = filename[start:end]
                matched_path = path
                index = idx
                if integration not in excluded:
                    found_frame = frame
                break
            if found_frame is not None:
                break
            frame = frame.f_back
        if found_frame is None:
            raise ha_frame.MissingIntegrationFrame()
        found_module: str | None = None
        for module_name, module_obj in dict(sys.modules).items():
            if not hasattr(module_obj, "__file__"):
                continue
            if module_obj.__file__ == found_frame.f_code.co_filename:
                found_module = module_name
                break
        return ha_frame.IntegrationFrame(
            custom_integration=matched_path == "custom_components/",
            integration=integration,
            module=found_module,
            # index was computed on the normalized string; normalization is
            # one-for-one, so it slices the original co_filename correctly.
            relative_filename=found_frame.f_code.co_filename[index:],
            frame=found_frame,
        )

    def _patched_get_integration_frame(exclude_integrations: set | None = None):
        try:
            return original(exclude_integrations=exclude_integrations)
        except ha_frame.MissingIntegrationFrame:
            return _normalized_scan(exclude_integrations)

    _patched_get_integration_frame._goodwe_windows_shim = True  # type: ignore[attr-defined]
    ha_frame.get_integration_frame = _patched_get_integration_frame  # type: ignore[assignment]
    # Modules that did `from .frame import get_integration_frame` hold their
    # own reference; rebind those already imported so every call site sees
    # the shim (device_registry, util.loop, ...).
    for module_obj in list(sys.modules.values()):
        if (
            module_obj is not ha_frame
            and getattr(module_obj, "get_integration_frame", None) is original
        ):
            module_obj.get_integration_frame = _patched_get_integration_frame  # type: ignore[assignment]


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


def _patch_localhost_resolution() -> None:
    """Order IPv4 loopback before IPv6 for 'localhost' (Windows).

    Windows getaddrinfo resolves 'localhost' to ::1 first; a closed IPv6
    loopback port HANGS on Windows (no immediate refusal), so a client
    with a short connect timeout (pymodbus: 0.3 s in tests) burns its
    whole budget on the IPv6 attempt and never falls back to the IPv4
    listener the fake slave binds. Linux CI resolves localhost
    127.0.0.1-first (or ::1 refuses instantly), so the suite was written
    against that order.

    PHACC re-installs its own ``socket.getaddrinfo`` wrapper in every
    test's ``pytest_runtest_setup`` (delegating to the private
    ``_real_getaddrinfo`` it captured at plugin import), so patching
    ``socket.getaddrinfo`` at configure time would be clobbered. Instead
    wrap PHACC's captured real function: its per-test closure reads the
    module global at call time, so the IPv4-first ordering survives.

    Test-only shim; only 'localhost' ordering changes. Explicit IPs and
    other hostnames are untouched; on Linux the stable sort is a no-op
    (127.0.0.1 already comes first).
    """
    import socket as _socket

    try:
        from pytest_homeassistant_custom_component import plugins as _phacc_plugins
    except ImportError:  # pragma: no cover — PHACC is a test requirement
        return

    original = getattr(_phacc_plugins, "_real_getaddrinfo", None)
    if original is None or getattr(original, "_goodwe_localhost_shim", False):
        return  # idempotent

    def _ipv4_first_getaddrinfo(host, port, *args, **kwargs):
        infos = original(host, port, *args, **kwargs)
        if isinstance(host, str) and host.lower() == "localhost":
            infos = sorted(
                infos,
                key=lambda info: 0 if info[0] == _socket.AF_INET else 1,
            )
        return infos

    _ipv4_first_getaddrinfo._goodwe_localhost_shim = True  # type: ignore[attr-defined]
    _phacc_plugins._real_getaddrinfo = _ipv4_first_getaddrinfo  # type: ignore[attr-defined]


def pytest_configure() -> None:
    """Swap PHACC's blanket socket disable for a loopback-only variant.

    PHACC's own pytest_runtest_setup calls pytest_socket.disable_socket()
    for every test; on Windows that breaks asyncio event-loop creation
    (socketpair) before any test code runs. This runs at configure time so
    the patched function is in place when PHACC's per-test hook fires.

    Also installs the Windows frame-detector shim (see
    ``_patch_frame_detector``): HA's integration-frame matcher is
    POSIX-only, which turns deprecated ``via_device`` usage into a
    RuntimeError in every config-entry test on Windows. And the
    localhost-resolution shim (``_patch_localhost_resolution``) so
    short-timeout Modbus clients reach the IPv4 fake slave.
    """
    pytest_socket.disable_socket = _patched_disable_socket
    _patch_frame_detector()
    _patch_localhost_resolution()
