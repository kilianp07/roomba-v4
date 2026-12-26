"""Regression tests for command payloads (resume) and pause phase exposure."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")
pytest.importorskip("homeassistant")

from custom_components.roomba_v4.lib.cloud_mqtt import CloudMQTT

from .ha_support import BLID_A, make_state, setup_component


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


async def test_start_cleaning_publishes_resume_when_paused(hass, monkeypatch):
    state = make_state(phase="stop", cycle="clean")
    entry, client = await setup_component(hass, monkeypatch, state=state)
    coordinator = entry.runtime_data

    assert coordinator.data.activity == "paused"
    assert hass.states.get("vacuum.test_roomba").state == "paused"

    await coordinator.async_start_cleaning()

    assert client.calls[-1] == {
        "blid": BLID_A,
        "command": "resume",
        "params": None,
        "regions": None,
        "p2map_id": None,
        "qos": 1,
    }


async def test_start_cleaning_still_publishes_start_when_not_paused(
    hass, monkeypatch
):
    state = make_state(phase="stop", cycle="none")
    entry, client = await setup_component(hass, monkeypatch, state=state)
    coordinator = entry.runtime_data

    assert coordinator.data.activity == "idle"

    await coordinator.async_start_cleaning()

    assert client.calls[-1]["command"] == "start"
    assert client.calls[-1]["params"] == {"operatingMode": 2, "suctionLevel": 1}
    assert client.calls[-1]["p2map_id"] == "map-test-1"


async def test_phase_sensor_exposes_pause_when_vacuum_is_paused(hass, monkeypatch):
    state = make_state(phase="stop", cycle="clean")
    await setup_component(hass, monkeypatch, state=state)

    vacuum = hass.states.get("vacuum.test_roomba")
    phase = hass.states.get("sensor.test_roomba_cleaning_phase")

    assert vacuum.state == "paused"
    assert phase.state == "pause"
    assert phase.attributes["raw_phase"] == "stop"


async def test_phase_sensor_keeps_stop_when_idle(hass, monkeypatch):
    state = make_state(phase="stop", cycle="none")
    await setup_component(hass, monkeypatch, state=state)

    assert hass.states.get("vacuum.test_roomba").state == "idle"
    assert hass.states.get("sensor.test_roomba_cleaning_phase").state == "stop"


def test_vendored_publish_command_resume_payload_is_base_only():
    creds = {
        "mqtt_endpoint": "mqtt.example.invalid",
        "iot_clientid": "client-test",
        "iot_token": "token-test",
        "iot_authorizer_name": "authorizer-test",
        "iot_signature": "sig-test",
    }
    client = CloudMQTT(creds)
    with patch.object(
        client, "publish", return_value=SimpleNamespace(rc=0)
    ) as publish:
        client.publish_command(
            BLID_A, "resume", qos=1, irbt_topics="synthetic/prefix"
        )

    assert publish.call_count == 1
    args, kwargs = publish.call_args
    payload = json.loads(args[1].decode("utf-8"))
    assert args[0] == f"synthetic/prefix/things/{BLID_A}/cmd"
    assert kwargs == {"qos": 1}
    assert payload["command"] == "resume"
    assert payload["initiator"] == "localApp"
    assert set(payload) == {"command", "initiator", "time"}
