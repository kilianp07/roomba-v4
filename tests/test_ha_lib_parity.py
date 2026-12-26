"""Parity checks between src/roomba_v4 and the vendored custom_components lib copy."""

import importlib.util
import io
import json
import logging
import sys
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIR = ROOT / "src" / "roomba_v4"
VENDOR_DIR = ROOT / "custom_components" / "roomba_v4" / "lib"
VENDORED_MODULES = ("__init__.py", "cloud.py", "cloud_mqtt.py", "rest.py")


def _load_vendored(module_name: str):
    """Load a vendored module directly, without importing the HA component."""
    path = VENDOR_DIR / f"{module_name}.py"
    spec = importlib.util.spec_from_file_location(f"_vendored_{module_name}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def vendored_cloud():
    return _load_vendored("cloud")


@pytest.fixture(scope="module")
def vendored_cloud_mqtt():
    return _load_vendored("cloud_mqtt")


def _mqtt_creds() -> dict:
    return {
        "mqtt_endpoint": "wss://mqtt.example.invalid/mqtt",
        "iot_clientid": "client-test",
        "iot_token": "token-secret",
        "iot_authorizer_name": "auth-test",
        "iot_signature": "sig-secret",
        "irbtTopics": "irbt-test",
    }


def _shadow_topic(blid: str = "X705000") -> str:
    return f"$aws/things/{blid}/shadow/name/ro-currentstate/get/accepted"


def _shadow_payload(*, bat_pct: int = 64, version: int = 1) -> str:
    return json.dumps(
        {
            "state": {
                "reported": {
                    "cleanMissionStatus": {
                        "phase": "run",
                        "cycle": "clean",
                        "batPct": bat_pct,
                        "nMssn": 1,
                    },
                    "bin": {"present": True, "full": False},
                }
            },
            "version": version,
            "timestamp": time.time(),
        }
    )


@pytest.mark.parametrize("name", VENDORED_MODULES)
def test_vendored_module_exists(name):
    assert (VENDOR_DIR / name).is_file(), f"missing vendored module {name}"


@pytest.mark.parametrize("name", VENDORED_MODULES)
def test_vendored_module_is_byte_identical_to_source(name):
    source = (SOURCE_DIR / name).read_bytes()
    vendored = (VENDOR_DIR / name).read_bytes()
    assert vendored == source, (
        f"{name} differs from src/roomba_v4/{name}; run scripts/sync_lib.py"
    )


@pytest.mark.parametrize("name", VENDORED_MODULES)
def test_vendored_module_has_no_homeassistant_imports(name):
    text = (VENDOR_DIR / name).read_text(encoding="utf-8")
    assert "homeassistant" not in text


def test_cloud_invalid_json_raises_cloud_error(vendored_cloud, monkeypatch):
    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def read(self):
            return b"<html>not json</html>"

    monkeypatch.setattr(
        vendored_cloud.urllib.request,
        "urlopen",
        lambda req, timeout=15: _Response(),
    )

    with pytest.raises(vendored_cloud.CloudError) as excinfo:
        vendored_cloud.discover_endpoints()

    assert excinfo.value.auth_failed is False
    assert "Invalid JSON" in str(excinfo.value)


def test_cloud_http_error_carries_status_without_auth_flag(vendored_cloud, monkeypatch):
    def fake_urlopen(req, timeout=15):
        raise urllib.error.HTTPError(
            req.full_url, 503, "Unavailable", {}, io.BytesIO(b"down")
        )

    monkeypatch.setattr(vendored_cloud.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(vendored_cloud.CloudError) as excinfo:
        vendored_cloud.discover_endpoints()

    assert excinfo.value.status == 503
    assert excinfo.value.auth_failed is False
    assert "HTTP 503" in str(excinfo.value)


def test_cloud_login_401_is_flagged_as_auth_failure(vendored_cloud, monkeypatch):
    def fake_urlopen(req, timeout=15):
        raise urllib.error.HTTPError(
            req.full_url, 401, "Unauthorized", {}, io.BytesIO(b"denied")
        )

    monkeypatch.setattr(vendored_cloud.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(vendored_cloud.CloudError) as excinfo:
        vendored_cloud.login_irobot(
            {
                "uid": "uid-test",
                "uid_signature": "sig-test",
                "signature_timestamp": "1",
            },
            "https://api.example.invalid",
        )

    assert excinfo.value.status == 401
    assert excinfo.value.auth_failed is True
    assert "iRobot login failed" in str(excinfo.value)


def test_cloud_network_error_is_not_auth_failure(vendored_cloud, monkeypatch):
    def fake_urlopen(req, timeout=15):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(vendored_cloud.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(vendored_cloud.CloudError) as excinfo:
        vendored_cloud.fetch_robot_credentials("user@example.invalid", "pw")

    assert excinfo.value.auth_failed is False
    assert "Network error" in str(excinfo.value)


def test_cloud_gigya_error_code_is_auth_failure(vendored_cloud, monkeypatch):
    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def read(self):
            return json.dumps({"errorCode": 403043, "errorMessage": "bad"}).encode()

    monkeypatch.setattr(
        vendored_cloud.urllib.request,
        "urlopen",
        lambda req, timeout=15: _Response(),
    )

    with pytest.raises(vendored_cloud.CloudError) as excinfo:
        vendored_cloud.login_gigya("a", "b", "key", "https://gigya.example.invalid")

    assert excinfo.value.auth_failed is True
    assert "Gigya login failed" in str(excinfo.value)


def test_cloud_mqtt_connection_callbacks_log_not_print(
    vendored_cloud_mqtt, capsys, caplog
):
    client = vendored_cloud_mqtt.CloudMQTT(
        _mqtt_creds(), robots=[{"blid": "X705000"}], auto_request=False
    )
    connected = []
    callback = connected.append
    client.add_connection_callback(callback)
    ok = SimpleNamespace(is_failure=False)
    failed = SimpleNamespace(is_failure=True)

    client._on_connect(None, None, None, ok, None)
    assert connected == [True]
    assert client.connected is True

    client._on_connect(None, None, None, failed, None)
    assert connected == [True, False]
    assert client.connected is False

    client._on_disconnect(None, None, None, failed, None)
    assert connected == [True, False, False]

    with caplog.at_level(logging.DEBUG):
        client._on_log(None, None, logging.DEBUG, "paho detail token-secret")

    assert capsys.readouterr().out == ""
    assert "mqtt log" in caplog.text
    assert "token-secret" not in caplog.text

    client.remove_connection_callback(callback)
    client._on_connect(None, None, None, ok, None)
    assert connected == [True, False, False]


def test_cloud_mqtt_state_accessors_return_snapshots(vendored_cloud_mqtt):
    client = vendored_cloud_mqtt.CloudMQTT(
        _mqtt_creds(), robots=[{"blid": "X705000"}], auto_request=False
    )
    client.handle_message(_shadow_topic(), _shadow_payload())

    state = client.state_for("x705000")
    assert state is not None
    assert state.battery.level_pct == 64

    docs = client.shadow_documents("X705000")
    assert "ro-currentstate" in docs
    docs.clear()
    assert "ro-currentstate" in client.shadow_documents("X705000")

    deltas = client.pending_deltas("X705000")
    deltas["ro-currentstate"] = {"mutated": True}
    assert client.pending_deltas("X705000") == {}


def test_cloud_mqtt_state_callback_distinguishes_push_and_local(
    vendored_cloud_mqtt,
):
    events = []

    def on_state(state, *, from_push=False):
        events.append(from_push)

    client = vendored_cloud_mqtt.CloudMQTT(
        _mqtt_creds(),
        robots=[{"blid": "X705000"}],
        on_state=on_state,
        auto_request=False,
    )
    client.handle_message(_shadow_topic(), _shadow_payload())
    assert events == [True]

    client.set_last_command("X705000", {"command": "start", "time": 1})
    assert events[-1] is False


def test_cloud_mqtt_state_callback_supports_bound_method_and_legacy_forms(
    vendored_cloud_mqtt,
):
    modern: list[bool] = []
    legacy: list[tuple[str, str]] = []

    class CoordinatorLike:
        def on_state(self, state, from_push=True):
            modern.append(from_push)

    def legacy_callback(blid, state):
        legacy.append((blid, state.robot.blid))

    client = vendored_cloud_mqtt.CloudMQTT(
        _mqtt_creds(), robots=[{"blid": "X705000"}], auto_request=False
    )
    client.add_state_callback(CoordinatorLike().on_state)
    client.add_state_callback(legacy_callback)
    client.handle_message(_shadow_topic(), _shadow_payload())

    assert modern == [True]
    assert legacy == [("X705000", "X705000")]
