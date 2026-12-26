"""Shared fixtures for roomba_v4 tests."""

import json
from unittest.mock import MagicMock

import pytest

try:  # Only installed on Python 3.13+ (dev extra marker for HA tests).
    import pytest_socket
except ImportError:  # pragma: no cover - exercised on CI 3.11/3.12
    pytest_socket = None

try:
    from pytest_homeassistant_custom_component import plugins as ha_plugins
except ImportError:  # pragma: no cover - exercised on CI 3.11/3.12
    ha_plugins = None


SAMPLE_DISCOVERY_JSON = {
    "hostname": "iRobot-AABBCCDD",
    "robotname": "My Roomba",
    "ip": "192.0.2.42",
    "mac": "AA:BB:CC:DD:EE:FF",
    "sw": "22.29.2+ubuntu-HEAD+build1234",
    "sku": "R770060",
    "nc": 0,
    "proto": "mqtt",
    "cap": {"pose": 1, "ota": 2, "multiPass": 2, "carpetBoost": 1},
}


if ha_plugins is not None:

    @pytest.fixture(autouse=True)
    def verify_cleanup(request, expected_lingering_tasks, expected_lingering_timers):
        """Keep HA's strict cleanup checks for HA tests only.

        Legacy library tests intentionally spin up loopback broker threads that
        outlive a single test function.
        """
        if request.node.fspath.basename.startswith("test_ha_"):
            yield from ha_plugins.verify_cleanup.__wrapped__(
                expected_lingering_tasks, expected_lingering_timers
            )
        else:
            yield


if pytest_socket is not None:

    @pytest.fixture(autouse=True)
    def _allow_sockets_for_legacy_tests(request):
        """pytest-homeassistant-custom-component blocks sockets globally.

        The pre-existing library tests run local loopback MQTT/TLS servers, so
        re-enable sockets for them. HA component tests stay isolated.
        """
        module = request.node.fspath.basename
        if not module.startswith("test_ha_"):
            pytest_socket.enable_socket()


@pytest.fixture
def sample_discovery_response():
    """Raw JSON bytes as sent by a Roomba v4 robot."""
    return json.dumps(SAMPLE_DISCOVERY_JSON).encode()


@pytest.fixture
def robot_credentials():
    """Dummy robot credentials for testing."""
    return {
        "ip": "10.0.0.99",
        "blid": "DEADBEEF12345678",
        "password": ":1:9999999999:testpass",
    }


@pytest.fixture
def mock_bridge_process():
    """A mocked subprocess.Popen for the bridge binary."""
    proc = MagicMock()
    proc.poll.return_value = None  # process is running
    proc.terminate.return_value = None
    proc.wait.return_value = 0
    return proc
