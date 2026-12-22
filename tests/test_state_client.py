"""Tests for the typed cloud_mqtt state client and normalised state model."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from roomba_v4.cloud_mqtt import (
    DEFAULT_SHADOW_NAMES,
    CloudMQTT,
    parse_shadow,
    shadow_subscription_topics,
    shadow_topic,
)

from .mock_broker import MockMQTTBroker

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "state_model_fixtures.json"
FIXTURES = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
FIXED_OBSERVED = 1797962400

SAMPLE_CREDS = {
    "mqtt_endpoint": "a1234.iot.us-east-1.amazonaws.com",
    "iot_clientid": "client-abc",
    "iot_token": "token-xyz",
    "iot_authorizer_name": "my-authorizer",
    "iot_signature": "sig-123",
}


def assert_subset(actual, expected, path: str = "state") -> None:
    """Assert that *expected* is a deep subset of *actual*."""

    if isinstance(expected, dict):
        assert isinstance(actual, dict), f"{path}: expected dict, got {type(actual)}"
        for key, value in expected.items():
            assert key in actual, f"{path}: missing key {key!r}"
            assert_subset(actual[key], value, f"{path}.{key}")
    elif isinstance(expected, list):
        assert isinstance(actual, list), f"{path}: expected list, got {type(actual)}"
        assert len(actual) == len(expected), f"{path}: list length mismatch"
        for index, (actual_item, expected_item) in enumerate(
            zip(actual, expected, strict=True)
        ):
            assert_subset(actual_item, expected_item, f"{path}[{index}]")
    else:
        assert actual == expected, f"{path}: {actual!r} != {expected!r}"


@pytest.mark.parametrize("fixture", FIXTURES, ids=lambda item: item["name"])
def test_all_state_model_fixtures(fixture):
    state = parse_shadow(
        fixture["shadow"],
        blid="X705000",
        last_command=fixture["last_command"],
        observed_at=FIXED_OBSERVED,
    )
    data = state.to_dict()
    assert data["schema_version"] == 1
    assert data["source"] == "cloud_shadow"
    assert data["robot"]["blid"] == "X705000"
    assert_subset(data, fixture["expected"])
    if fixture["expected"]["available"]:
        assert data["stale"] is False
    else:
        assert data["stale"] is True


def test_f9_config_only_capabilities_and_no_invented_runtime():
    fixture = next(item for item in FIXTURES if item["name"] == "cloud_config_only")
    state = parse_shadow(
        fixture["shadow"],
        blid="X705000",
        observed_at=FIXED_OBSERVED,
    )
    assert state.available is False
    assert state.activity is None
    assert state.mission is None
    assert state.position is None
    assert state.robot.capabilities.bin_full_detect is True
    assert state.robot.capabilities.mopping is True
    assert state.robot.capabilities.wetness_levels == 3
    assert state.robot.capabilities.persistent_maps is True
    assert state.robot.capabilities.pose is True
    assert state.robot.capabilities.perspective_3d_map is True
    assert state.robot.capabilities.timeline is True
    assert state.robot.sku == "X705000"
    assert state.mop.supported is True


def test_v4_persistent_maps_derives_from_p2map_id_not_legacy_pmaps():
    shadow = {
        "state": {
            "reported": {
                "sku": "X185040",
                "cap": {"pmaps": 0},
                "p2map_id": "TESTMAP-0000000000",
            }
        },
        "timestamp": FIXED_OBSERVED,
    }
    state = parse_shadow(shadow, blid="X185040", observed_at=FIXED_OBSERVED)
    assert state.robot.capabilities.persistent_maps is True
    assert state.map.pmap_id == "TESTMAP-0000000000"

    # Legacy-only cap.pmaps is not the V4/Prime map-capability signal.
    legacy = copy.deepcopy(shadow)
    del legacy["state"]["reported"]["p2map_id"]
    legacy["state"]["reported"]["cap"]["pmaps"] = 9
    legacy_state = parse_shadow(legacy, blid="X185040", observed_at=FIXED_OBSERVED)
    assert legacy_state.robot.capabilities.persistent_maps is False


def test_v4_persistent_maps_from_multiple_p2maps_entries():
    shadow = {
        "state": {
            "reported": {
                "sku": "X185040",
                "cap": {},
                "p2maps": [
                    {"p2map_id": "map-a", "p2mapv_id": "v1"},
                    {"p2map_id": "map-b", "p2mapv_id": "v2"},
                ],
            }
        },
        "timestamp": FIXED_OBSERVED,
    }
    state = parse_shadow(shadow, blid="X185040", observed_at=FIXED_OBSERVED)
    assert state.robot.capabilities.persistent_maps is True
    assert state.map.pmap_id is None


def test_staleness_uses_runtime_metadata_and_can_expire():
    shadow = copy.deepcopy(FIXTURES[0]["shadow"])
    fresh = parse_shadow(
        shadow, blid="X705000", observed_at=FIXED_OBSERVED, stale_after=300
    )
    assert fresh.stale is False
    # Runtime metadata for cleanMissionStatus/bin/dock is 60 s old. 301 s later
    # the newest runtime timestamp is older than stale_after.
    stale = parse_shadow(
        shadow, blid="X705000", observed_at=FIXED_OBSERVED + 241, stale_after=300
    )
    assert stale.available is True
    assert stale.stale is True
    # A metadata timestamp on a config key alone does not drive staleness.
    shadow["metadata"]["reported"]["sku"] = {"timestamp": FIXED_OBSERVED + 9999}
    still_stale = parse_shadow(
        shadow, blid="X705000", observed_at=FIXED_OBSERVED + 241, stale_after=300
    )
    assert still_stale.stale is True


def test_unknown_error_and_readiness_codes():
    shadow = {
        "state": {
            "reported": {
                "cleanMissionStatus": {
                    "cycle": "clean",
                    "phase": "stop",
                    "error": 999,
                    "notReady": 199,
                }
            }
        },
        "timestamp": FIXED_OBSERVED,
    }
    state = parse_shadow(shadow, blid="BLID", observed_at=FIXED_OBSERVED)
    assert state.error.code == 999
    assert state.error.name == "UNKNOWN_ERROR"
    assert state.error.category == "unknown"
    assert state.error.active is True
    assert state.error.message == "Unknown error 999"
    assert state.readiness.code == 199
    assert state.readiness.name == "UNKNOWN_199"
    assert state.readiness.ready is False
    assert state.activity == "error"


def test_wetness_validation_and_vacuum_only_start_clears():
    base = copy.deepcopy(FIXTURES[1]["shadow"])

    def with_last_command(pad_wetness):
        last = {
            "command": "start",
            "params": {"operatingMode": 6},
            "time": FIXED_OBSERVED - 100,
            "initiator": "cloud",
        }
        if pad_wetness is not ...:
            last["params"]["padWetness"] = {
                "disposable": pad_wetness,
                "reusable": pad_wetness,
            }
        return parse_shadow(
            base,
            blid="X705000",
            last_command=last,
            observed_at=FIXED_OBSERVED,
        )

    assert with_last_command(2).mop.wetness_level == 2
    assert with_last_command(0).mop.wetness_level is None
    assert with_last_command(4).mop.wetness_level is None
    assert with_last_command("2").mop.wetness_level is None
    assert with_last_command(3).mop.wetness_level == 3
    assert with_last_command(...).mop.wetness_level is None


def test_bin_precedence_and_overrides():
    base = copy.deepcopy(FIXTURES[0]["shadow"])

    # error 14 forces bin present false
    base["state"]["reported"]["cleanMissionStatus"]["error"] = 14
    state = parse_shadow(base, blid="X705000", observed_at=FIXED_OBSERVED)
    assert state.bin.present is False

    # explicit bin booleans win over flags, error 36 forces full true
    base = copy.deepcopy(FIXTURES[0]["shadow"])
    base["state"]["reported"]["bin"] = {"present": True, "full": False}
    base["state"]["reported"]["cleanMissionStatus"]["flags"] = 1
    base["state"]["reported"]["cleanMissionStatus"]["error"] = 36
    state = parse_shadow(base, blid="X705000", observed_at=FIXED_OBSERVED)
    assert state.bin.present is True
    assert state.bin.full is True
    assert state.error.name == "BIN_FULL"

    # Without full-detection capability and no supporting signal, full stays null.
    base = copy.deepcopy(FIXTURES[0]["shadow"])
    base["state"]["reported"]["cap"]["binFullDetect"] = 0
    base["state"]["reported"]["bin"] = {"present": True}
    base["state"]["reported"]["cleanMissionStatus"]["flags"] = 4
    state = parse_shadow(base, blid="X705000", observed_at=FIXED_OBSERVED)
    assert state.bin.present is True
    assert state.bin.full is None


def test_position_heading_normalisation_and_fallback():
    base = copy.deepcopy(FIXTURES[1]["shadow"])

    base["state"]["reported"]["cleanMissionStatus"]["pos"] = {
        "theta": -90,
        "point": {"x": 1, "y": 2},
    }
    state = parse_shadow(base, blid="X705000", observed_at=FIXED_OBSERVED)
    assert state.position is not None
    assert state.position.heading_deg == 270

    base["state"]["reported"]["cleanMissionStatus"]["pos"] = {
        "theta": 360,
        "point": {"x": 1, "y": 2},
    }
    state = parse_shadow(base, blid="X705000", observed_at=FIXED_OBSERVED)
    assert state.position is not None
    assert state.position.heading_deg == 0

    del base["state"]["reported"]["cleanMissionStatus"]["pos"]
    base["state"]["reported"]["pose"] = {"x": 10, "y": 20, "theta": 45}
    state = parse_shadow(base, blid="X705000", observed_at=FIXED_OBSERVED)
    assert state.position is not None
    assert (state.position.x_mm, state.position.y_mm) == (10, 20)
    assert state.position.heading_deg == 45

    del base["state"]["reported"]["pose"]
    state = parse_shadow(base, blid="X705000", observed_at=FIXED_OBSERVED)
    assert state.position is None


def test_shadow_version_merge_and_delta_semantics():
    client = CloudMQTT(
        SAMPLE_CREDS,
        clock=lambda: FIXED_OBSERVED,
        include_classic_shadow=False,
    )
    base = "$aws/things/X705000/shadow/name/ro-currentstate"
    idle = next(item for item in FIXTURES if item["name"] == "idle")["shadow"]
    client.handle_message(f"{base}/get/accepted", json.dumps(idle))
    assert client.state_for("X705000").battery.level_pct == 78

    # Lower version is discarded.
    lower = copy.deepcopy(idle)
    lower["version"] = 400
    lower["state"]["reported"]["cleanMissionStatus"]["batPct"] = 11
    client.handle_message(f"{base}/get/accepted", json.dumps(lower))
    assert client.state_for("X705000").battery.level_pct == 78

    # update/delta never mutates reported state.
    delta = {
        "state": {"delta": {"cleanMissionStatus": {"batPct": 5}}},
        "version": 402,
        "timestamp": FIXED_OBSERVED + 1,
    }
    client.handle_message(f"{base}/update/delta", json.dumps(delta))
    assert client.state_for("X705000").battery.level_pct == 78
    assert client.pending_deltas("X705000")["ro-currentstate"]

    # update/accepted key-level merges keys present and keeps the rest.
    update = {
        "state": {
            "reported": {
                "bin": {"present": False, "full": True},
            }
        },
        "metadata": {"reported": {"bin": {"timestamp": FIXED_OBSERVED}}},
        "version": 402,
        "timestamp": FIXED_OBSERVED + 1,
    }
    client.handle_message(f"{base}/update/accepted", json.dumps(update))
    state = client.state_for("X705000")
    assert state.available is True
    assert state.battery.level_pct == 78
    assert state.bin.present is False
    assert state.bin.full is True

    # Equal version is ignored.
    client.handle_message(f"{base}/update/accepted", json.dumps(update))
    assert client.state_for("X705000").bin.present is False


def test_handle_message_callbacks_and_no_secret_output(capsys, caplog):
    seen = []
    client = CloudMQTT(
        {**SAMPLE_CREDS, "iot_token": "secret-token-value"},
        on_state=seen.append,
        clock=lambda: FIXED_OBSERVED,
    )
    config_shadow = {
        "state": {
            "reported": {
                "sku": "X705000",
                "passwordHash": "super-secret-password-hash",
                "hardware": {"ui": "ok"},
            }
        },
        "version": 1,
        "timestamp": FIXED_OBSERVED,
    }
    topic = "$aws/things/X705000/shadow/name/ro-configinfo/get/accepted"
    state = client.handle_message(topic, json.dumps(config_shadow))
    assert state is not None
    assert state.available is False
    assert seen and seen[-1] is state

    rejected_topic = "$aws/things/X705000/shadow/name/ro-configinfo/get/rejected"
    client.handle_message(
        rejected_topic,
        json.dumps(
            {"code": 403, "message": "denied", "iot_token": "secret-token-value"}
        ),
    )
    captured = capsys.readouterr()
    combined = captured.out + captured.err + caplog.text
    assert "super-secret-password-hash" not in combined
    assert "secret-token-value" not in combined
    # No secrets in the sanitised state either.
    assert "secret" not in json.dumps(state.to_dict()).lower()


def test_topic_helpers_never_use_multilevel_wildcards():
    topics = shadow_subscription_topics("X705000", DEFAULT_SHADOW_NAMES)
    assert shadow_topic("X705000", "ro-currentstate", "get") == (
        "$aws/things/X705000/shadow/name/ro-currentstate/get"
    )
    for name in DEFAULT_SHADOW_NAMES:
        assert f"$aws/things/X705000/shadow/name/{name}/get/accepted" in topics
        assert f"$aws/things/X705000/shadow/name/{name}/update/accepted" in topics
        assert f"$aws/things/X705000/shadow/name/{name}/update/delta" in topics
    assert "$aws/things/X705000/shadow/get/accepted" in topics
    for topic in topics:
        assert "#" not in topic
        assert "+" not in topic


def test_cmd_topic_and_publish_command_cache():
    creds = {**SAMPLE_CREDS, "irbt_topics": "irbt-prod"}
    client = CloudMQTT(
        creds,
        robots=[{"blid": "X705000", "irbtTopics": "irbt-prod"}],
        clock=lambda: FIXED_OBSERVED,
    )
    published = []
    client.publish = lambda topic, payload=b"", qos=0: published.append(
        (topic, payload)
    )
    client.publish_command(
        "X705000",
        "start",
        {
            "pmap_id": "6f1c2a9e-3b7d-4c8e-9a10-2d5f7b8c9e01",
            "regions": [{"region_id": "5", "type": "rid"}],
            "operatingMode": 6,
            "padWetness": {"disposable": 2, "reusable": 2},
        },
        time_ts=FIXED_OBSERVED,
    )
    assert len(published) == 1
    topic, raw_payload = published[0]
    assert topic == "irbt-prod/things/X705000/cmd"
    payload = json.loads(raw_payload)
    assert payload["command"] == "start"
    assert payload["robot_id"] == "X705000"
    assert payload["regions"] == [{"region_id": "5", "type": "rid"}]
    assert payload["p2map_id"] == "6f1c2a9e-3b7d-4c8e-9a10-2d5f7b8c9e01"
    assert payload["initiator"] == "localApp"
    last = client.last_command_for("X705000")
    assert last["command"] == "start"
    assert last["params"]["padWetness"]["reusable"] == 2

    client.publish_command("X705000", "dock", time_ts=FIXED_OBSERVED)
    simple = json.loads(published[1][1])
    assert simple == {
        "command": "dock",
        "initiator": "localApp",
        "time": FIXED_OBSERVED,
    }


def test_loopback_mock_broker_named_shadows_and_reconnect():
    idle = next(item for item in FIXTURES if item["name"] == "idle")["shadow"]
    config_only = next(
        item for item in FIXTURES if item["name"] == "cloud_config_only"
    )["shadow"]
    broker = MockMQTTBroker().start()
    try:

        def on_publish(info, topic, payload):
            del payload
            if not topic.endswith("/get"):
                return
            if "/name/ro-currentstate/" in topic:
                response = idle
            else:
                response = config_only
            broker.send_publish(topic + "/accepted", json.dumps(response), info=info)

        broker.on_publish = on_publish
        callbacks = []
        creds = {
            **SAMPLE_CREDS,
            "mqtt_endpoint": "127.0.0.1",
            "mqtt_port": broker.port,
            "use_tls": False,
            "mqtt_transport": "tcp",
        }
        client = CloudMQTT(
            creds,
            robots=[{"blid": "X705000", "name": "Test Roomba"}],
            on_state=callbacks.append,
            clock=lambda: FIXED_OBSERVED,
            backoff_base=0.05,
            backoff_max=0.2,
        )
        client.connect()
        assert client.wait_connected(3.0)

        assert broker.wait_for(
            lambda: (
                client.state_for("X705000") is not None
                and client.state_for("X705000").available
            ),
            timeout=3.0,
        )

        # Subscriptions were installed in CONNECT handling, before requests.
        subscriptions = broker.subscribed_topics()
        for name in DEFAULT_SHADOW_NAMES:
            assert (
                f"$aws/things/X705000/shadow/name/{name}/get/accepted" in subscriptions
            )
        published = broker.published_topics()
        for name in DEFAULT_SHADOW_NAMES:
            assert f"$aws/things/X705000/shadow/name/{name}/get" in published
        assert callbacks

        state = client.state_for("X705000")
        assert state.activity == "idle"
        assert state.battery.level_pct == 78
        assert state.robot.name == "Test Roomba"

        # Broker drops the socket: paho reconnects with exponential backoff,
        # re-subscribes and re-requests shadows.
        first_connection_count = broker.connection_count
        broker.drop_connections()
        assert broker.wait_for(
            lambda: (
                broker.connection_count > first_connection_count
                and client.wait_connected(0.2)
            ),
            timeout=5.0,
        )
        assert broker.wait_for(
            lambda: (
                len([t for t in broker.subscribed_topics() if "ro-currentstate" in t])
                >= 2 * 5
            ),
            timeout=3.0,
        )

        client.disconnect()
        assert client._connected is False
    finally:
        broker.stop()


def test_cli_cloud_mqtt_uses_state_client(monkeypatch, capsys):
    from roomba_v4 import __main__ as cli

    calls = {}

    class FakeClient:
        def __init__(self, iot_creds, robots=None, on_state=None):
            calls["creds"] = iot_creds
            calls["robots"] = robots
            calls["on_state"] = on_state
            self.state_cb = on_state

        def connect(self, debug=False):
            calls["debug"] = debug
            if self.state_cb is not None:
                self.state_cb(
                    parse_shadow(
                        FIXTURES[0]["shadow"],
                        blid="X705000",
                        observed_at=FIXED_OBSERVED,
                    )
                )

        def disconnect(self):
            calls["disconnected"] = True

    robots = [{"blid": "X705000", "name": "Roomba"}]
    iot_creds = {"mqtt_endpoint": "mqtt.example.com"}
    monkeypatch.setattr(
        "roomba_v4.cloud.fetch_robot_credentials",
        lambda email, password: (robots, iot_creds),
    )
    monkeypatch.setattr("roomba_v4.cloud_mqtt.CloudMQTT", FakeClient)
    monkeypatch.setenv("IROBOT_EMAIL", "user@example.com")
    monkeypatch.setenv("IROBOT_PASSWORD", "pw")
    monkeypatch.setattr(cli.time, "sleep", lambda seconds: None)

    args = type(
        "Args",
        (),
        {"duration": 1, "debug": False},
    )()
    cli.cmd_cloud_mqtt(args)

    assert calls["robots"] == robots
    assert calls["debug"] is False
    assert calls["disconnected"] is True
    out = capsys.readouterr().out
    assert '"activity": "idle"' in out
    assert "token" not in out.lower()
