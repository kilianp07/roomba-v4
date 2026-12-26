"""Tests for roomba_v4.cloud_mqtt."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from roomba_v4.cloud_mqtt import CloudMQTT

SAMPLE_CREDS = {
    "mqtt_endpoint": "a1234.iot.us-east-1.amazonaws.com",
    "iot_clientid": "client-abc",
    "iot_token": "token-xyz",
    "iot_authorizer_name": "my-authorizer",
    "iot_signature": "sig-123",
}


class TestCloudMQTTInit:
    def test_extracts_fields(self):
        c = CloudMQTT(SAMPLE_CREDS)
        assert c.endpoint == "a1234.iot.us-east-1.amazonaws.com"
        assert c.client_id == "client-abc"
        assert c.token == "token-xyz"
        assert c.authorizer_name == "my-authorizer"
        assert c.signature == "sig-123"

    def test_missing_key_raises(self):
        incomplete = {k: v for k, v in SAMPLE_CREDS.items() if k != "mqtt_endpoint"}
        try:
            CloudMQTT(incomplete)
            assert False, "Expected KeyError"
        except KeyError:
            pass

    @patch("roomba_v4.cloud_mqtt.mqtt.Client")
    def test_uses_websocket_transport(self, mock_client_cls):
        CloudMQTT(SAMPLE_CREDS)
        mock_client_cls.assert_called_once()
        call_kwargs = mock_client_cls.call_args
        assert call_kwargs.kwargs.get("transport") == "websockets"


class TestWsHeaders:
    def test_contains_all_headers(self):
        c = CloudMQTT(SAMPLE_CREDS)
        headers = c.ws_headers
        assert headers["X-Amz-CustomAuthorizer-Name"] == "my-authorizer"
        assert headers["X-Amz-CustomAuthorizer-Signature"] == "sig-123"
        assert headers["x-irobot-auth"] == "token-xyz"
        assert headers["User-Agent"] == "?SDK=Android&Version=2.17.1"

    def test_header_values_match_creds(self):
        creds = {**SAMPLE_CREDS, "iot_signature": "abc+/=", "iot_token": "tok=="}
        c = CloudMQTT(creds)
        headers = c.ws_headers
        assert headers["X-Amz-CustomAuthorizer-Signature"] == "abc+/="
        assert headers["x-irobot-auth"] == "tok=="


class TestConnect:
    @patch("roomba_v4.cloud_mqtt.ssl.create_default_context")
    @patch("roomba_v4.cloud_mqtt.mqtt.Client")
    def test_connect_calls_broker(self, mock_client_cls, mock_ssl):
        mock_instance = MagicMock()
        mock_client_cls.return_value = mock_instance
        mock_ctx = MagicMock()
        mock_ssl.return_value = mock_ctx

        c = CloudMQTT(SAMPLE_CREDS)
        c.connect()

        mock_instance.ws_set_options.assert_called_once_with(
            path="/mqtt", headers=c.ws_headers
        )
        mock_instance.tls_set_context.assert_called_once_with(mock_ctx)
        mock_instance.connect.assert_called_once_with(
            "a1234.iot.us-east-1.amazonaws.com", port=443, keepalive=20
        )
        mock_instance.loop_start.assert_called_once()


class TestPublishCommand:
    def _client(self):
        return CloudMQTT(
            SAMPLE_CREDS,
            robots=[{"blid": "X705000", "irbtTopics": "v005-irbthbu"}],
        )

    def test_publish_failure_rc_raises_before_recording_command(self):
        c = self._client()
        published = []

        def fake_publish(topic, payload=b"", qos=0):
            published.append(topic)
            return SimpleNamespace(rc=4, mid=1)

        c.publish = fake_publish
        with pytest.raises(RuntimeError, match="rc=4"):
            c.publish_command("X705000", "start", params={"operatingMode": 2}, qos=1)
        assert published == ["v005-irbthbu/things/X705000/cmd"]
        assert c.last_command_for("X705000") is None
        assert c.state_for("X705000") is None

    def test_publish_success_rc_zero_records_command(self):
        c = self._client()
        c.publish = lambda topic, payload=b"", qos=0: SimpleNamespace(rc=0, mid=1)
        c.publish_command("X705000", "dock", time_ts=123)
        last = c.last_command_for("X705000")
        assert last["command"] == "dock"
        assert last["time"] == 123


class TestIrbtTopicsPerRobot:
    def test_cmd_topic_uses_each_robot_prefix(self):
        creds = {**SAMPLE_CREDS, "irbtTopics": "v005-irbthbu"}
        c = CloudMQTT(
            creds,
            robots=[
                {"blid": "ROBOT_A", "irbtTopics": "v005-irbthbu"},
                {"blid": "ROBOT_B", "irbtTopics": "v011-irbthbu"},
            ],
        )
        assert c.cmd_topic("ROBOT_A") == "v005-irbthbu/things/ROBOT_A/cmd"
        assert c.cmd_topic("ROBOT_B") == "v011-irbthbu/things/ROBOT_B/cmd"

    def test_robot_without_prefix_never_borrows_another(self):
        creds = {**SAMPLE_CREDS, "irbtTopics": "v005-irbthbu"}
        c = CloudMQTT(
            creds,
            robots=[
                {"blid": "ROBOT_A", "irbtTopics": "v005-irbthbu"},
                {"blid": "ROBOT_C", "irbtTopics": ""},
            ],
        )
        with pytest.raises(ValueError, match="irbtTopics"):
            c.cmd_topic("ROBOT_C")
        c.publish = MagicMock(return_value=SimpleNamespace(rc=0, mid=1))
        with pytest.raises(ValueError, match="irbtTopics"):
            c.publish_command("ROBOT_C", "dock")
        c.publish.assert_not_called()
        assert c.last_command_for("ROBOT_C") is None

    def test_publish_command_routes_to_own_prefix(self):
        c = CloudMQTT(
            SAMPLE_CREDS,
            robots=[
                {"blid": "ROBOT_A", "irbtTopics": "v005-irbthbu"},
                {"blid": "ROBOT_B", "irbtTopics": "v011-irbthbu"},
            ],
        )
        topics = []
        c.publish = lambda topic, payload=b"", qos=0: (
            topics.append(topic) or SimpleNamespace(rc=0, mid=1)
        )
        c.publish_command("ROBOT_B", "dock")
        assert topics == ["v011-irbthbu/things/ROBOT_B/cmd"]


class TestShadowVersioning:
    def test_get_accepted_complete_same_version_as_partial_update(self):
        c = CloudMQTT(
            SAMPLE_CREDS,
            robots=[{"blid": "X705000"}],
            include_classic_shadow=False,
            clock=lambda: 1000.0,
        )
        base = "$aws/things/X705000/shadow/name/ro-currentstate"
        partial = {
            "state": {
                "reported": {"cleanMissionStatus": {"phase": "charge", "cycle": "none"}}
            },
            "version": 7,
            "timestamp": 1000,
        }
        c.handle_message(f"{base}/update/accepted", json.dumps(partial))
        assert c.state_for("X705000").available is True
        assert c.state_for("X705000").battery.level_pct is None

        full = {
            "state": {
                "reported": {
                    "cleanMissionStatus": {
                        "phase": "run",
                        "cycle": "clean",
                        "batPct": 55,
                    },
                    "bin": {"present": True, "full": False},
                }
            },
            "version": 7,
            "timestamp": 1000,
        }
        c.handle_message(f"{base}/get/accepted", json.dumps(full))
        state = c.state_for("X705000")
        assert state.battery.level_pct == 55
        assert state.bin.present is True
        assert state.bin.full is False

    def test_update_accepted_equal_version_still_discarded(self):
        c = CloudMQTT(
            SAMPLE_CREDS,
            robots=[{"blid": "X705000"}],
            include_classic_shadow=False,
            clock=lambda: 1000.0,
        )
        base = "$aws/things/X705000/shadow/name/ro-currentstate"
        first = {
            "state": {"reported": {"bin": {"present": False, "full": False}}},
            "version": 7,
            "timestamp": 1000,
        }
        c.handle_message(f"{base}/update/accepted", json.dumps(first))
        duplicate = {
            "state": {"reported": {"bin": {"present": True, "full": True}}},
            "version": 7,
            "timestamp": 1001,
        }
        c.handle_message(f"{base}/update/accepted", json.dumps(duplicate))
        assert c.state_for("X705000").bin.present is False


class TestCallbacks:
    def test_modern_varargs_callback_receives_state_not_blid(self):
        seen = []

        def callback(state, *args):
            seen.append((state, args))

        c = CloudMQTT(SAMPLE_CREDS, robots=[{"blid": "X705000"}])
        c.add_state_callback(callback)
        payload = {
            "state": {"reported": {"bin": {"present": True, "full": False}}},
            "version": 1,
        }
        c.handle_message(
            "$aws/things/X705000/shadow/name/ro-currentstate/get/accepted",
            json.dumps(payload),
        )
        assert len(seen) == 1
        state, args = seen[0]
        assert state.robot.blid == "X705000"
        assert args == ()


class TestSubscribe:
    def test_subscribe_stores_topics(self):
        c = CloudMQTT(SAMPLE_CREDS)
        c.subscribe(["#", "$aws/things/AABB/#"])
        assert c._topics == ["#", "$aws/things/AABB/#"]


class TestDisconnect:
    @patch("roomba_v4.cloud_mqtt.mqtt.Client")
    def test_disconnect(self, mock_client_cls):
        mock_instance = MagicMock()
        mock_client_cls.return_value = mock_instance

        c = CloudMQTT(SAMPLE_CREDS)
        c.disconnect()

        mock_instance.loop_stop.assert_called_once()
        mock_instance.disconnect.assert_called_once()
