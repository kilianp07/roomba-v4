"""Coordinator tests: push updates, bounded seed, REST rooms, commands."""

from __future__ import annotations

import time

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")
pytest.importorskip("homeassistant")

from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.roomba_v4 import coordinator as coordinator_module
from custom_components.roomba_v4.const import DOMAIN
from custom_components.roomba_v4.coordinator import RoombaV4Coordinator

from .ha_support import (
    BLID_A,
    IOT_CREDS,
    ROBOT_A,
    FakeCloudMQTT,
    FakeRestClient,
    entry_data,
    make_state,
)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


def _make_coordinator(hass, monkeypatch, *, initial_state=None, rest_fail=False):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_A,
        title="Test Roomba",
        data=entry_data(ROBOT_A),
    )
    coordinator = RoombaV4Coordinator(
        hass, entry, robot=dict(ROBOT_A), iot_creds=dict(IOT_CREDS)
    )
    client = FakeCloudMQTT(dict(IOT_CREDS), robots=[ROBOT_A])
    client._state = initial_state
    client.reported = {"nMssn": 42}
    coordinator.attach_client(client)
    FakeRestClient.instances = []
    FakeRestClient.error = None
    if rest_fail:
        from custom_components.roomba_v4.lib.rest import RestError

        FakeRestClient.error = RestError(500, "boom")
    monkeypatch.setattr(coordinator_module, "RestClient", FakeRestClient)
    return entry, coordinator, client


async def test_start_seeds_initial_state_and_rooms(hass, monkeypatch):
    state = make_state()
    entry, coordinator, client = _make_coordinator(
        hass, monkeypatch, initial_state=state
    )

    await coordinator.async_start()

    assert coordinator.data is state
    assert coordinator.cloud_connected is True
    assert coordinator.blid == BLID_A
    assert coordinator.last_state_at is not None
    assert coordinator.mission_number == 42
    assert coordinator.p2map_id == "map-test-1"
    assert coordinator.rooms == [
        {"id": "13", "name": "Hall", "map_id": "map-test-1"},
        {"id": "14", "name": "Kitchen", "map_id": "map-test-1"},
    ]
    assert FakeRestClient.instances[0].paths == [
        f"/v1/p2maps?robotId={BLID_A}&visible=true"
    ]
    assert FakeRestClient.instances[0].credentials["AccessKeyId"] == "AKIATEST"
    assert client.connect_calls == 1


async def test_start_connect_timeout_raises_not_ready(hass, monkeypatch):
    _entry, coordinator, client = _make_coordinator(hass, monkeypatch)
    client.connect_fails = True

    with pytest.raises(ConfigEntryNotReady):
        await coordinator.async_start()


async def test_start_seed_timeout_sets_unavailable_placeholder(hass, monkeypatch):
    _entry, coordinator, _client = _make_coordinator(hass, monkeypatch)
    monkeypatch.setattr(coordinator_module, "SEED_TIMEOUT", 0.05)

    await coordinator.async_start()

    assert coordinator.data is not None
    assert coordinator.data.robot.blid == BLID_A
    assert coordinator.data.available is False
    assert coordinator.data.stale is True
    assert coordinator.cloud_connected is True


async def test_seed_accepts_push_before_timeout(hass, monkeypatch):
    _entry, coordinator, client = _make_coordinator(hass, monkeypatch)
    monkeypatch.setattr(coordinator_module, "SEED_TIMEOUT", 1.0)
    pushed = make_state(bat_pct=77)
    hass.loop.call_later(0.01, client.push, pushed)

    await coordinator.async_start()

    assert coordinator.data is pushed
    assert coordinator.data.battery.level_pct == 77


async def test_push_callback_updates_data_and_filters_other_robot(hass, monkeypatch):
    state = make_state()
    _entry, coordinator, client = _make_coordinator(
        hass, monkeypatch, initial_state=state
    )
    await coordinator.async_start()
    listened = []
    coordinator.async_add_listener(lambda: listened.append(coordinator.data))

    pushed = make_state(bat_pct=88, phase="stop", cycle=None)
    client.push(pushed)
    await hass.async_block_till_done()

    assert coordinator.data is pushed
    assert coordinator.data.battery.level_pct == 88
    assert listened and listened[-1] is pushed

    other = make_state(robot=ROBOT_A, bat_pct=12)
    other.robot.blid = "00000000000000000000000000000002"
    client.push(other)
    await hass.async_block_till_done()
    assert coordinator.data is pushed


async def test_rest_fetch_failure_is_tolerated(hass, monkeypatch):
    _entry, coordinator, _client = _make_coordinator(
        hass, monkeypatch, initial_state=make_state(), rest_fail=True
    )

    await coordinator.async_start()

    assert coordinator.rooms == []
    assert coordinator.p2map_id is None
    assert coordinator.data is not None
    assert coordinator.cloud_connected is True


async def test_commands_use_validated_routine_payloads(hass, monkeypatch):
    _entry, coordinator, client = _make_coordinator(
        hass, monkeypatch, initial_state=make_state()
    )
    await coordinator.async_start()

    await coordinator.async_start_cleaning()
    await coordinator.async_pause()
    await coordinator.async_stop()
    await coordinator.async_dock()
    await coordinator.async_find()
    await coordinator.async_start_region("13")

    assert client.calls[0] == {
        "blid": BLID_A,
        "command": "start",
        "params": {"operatingMode": 2, "suctionLevel": 1},
        "regions": None,
        "p2map_id": "map-test-1",
        "qos": 1,
    }
    assert [c["command"] for c in client.calls[1:5]] == [
        "pause",
        "stop",
        "dock",
        "find",
    ]
    for call in client.calls[1:5]:
        assert call["params"] is None
        assert call["regions"] is None
        assert call["qos"] == 1
    assert client.calls[5] == {
        "blid": BLID_A,
        "command": "start",
        "params": {"operatingMode": 2, "suctionLevel": 1},
        "regions": [{"region_id": "13", "type": "rid", "params": {"operatingMode": 2}}],
        "p2map_id": "map-test-1",
        "qos": 1,
    }


async def test_selected_mode_and_suction_feed_next_start(hass, monkeypatch):
    _entry, coordinator, client = _make_coordinator(
        hass, monkeypatch, initial_state=make_state()
    )
    await coordinator.async_start()

    coordinator.set_cleaning_mode("mop")
    coordinator.set_suction_level("3")
    await coordinator.async_start_cleaning()

    call = client.calls[-1]
    assert call["params"] == {"operatingMode": 4, "suctionLevel": 3}
    assert call["command"] == "start"
    assert call["qos"] == 1

    coordinator.set_cleaning_mode("vac_then_mop")
    coordinator.set_suction_level(4)
    await coordinator.async_start_cleaning()
    assert client.calls[-1]["params"] == {"operatingMode": 512, "suctionLevel": 4}

    with pytest.raises(ValueError):
        coordinator.set_cleaning_mode("bogus")
    with pytest.raises(ValueError):
        coordinator.set_suction_level("9")


async def test_publish_failure_raises_home_assistant_error(hass, monkeypatch):
    _entry, coordinator, client = _make_coordinator(
        hass, monkeypatch, initial_state=make_state()
    )
    await coordinator.async_start()
    client.raise_on_publish = OSError("broker gone")

    with pytest.raises(HomeAssistantError):
        await coordinator.async_pause()
    assert coordinator.last_error is not None
    assert "broker gone" in coordinator.last_error


async def test_stale_flag_uses_receive_time(hass, monkeypatch):
    _entry, coordinator, _client = _make_coordinator(
        hass, monkeypatch, initial_state=make_state()
    )
    await coordinator.async_start()
    assert coordinator.is_stale is False

    coordinator._last_state_at = time.time() - coordinator.stale_after - 5
    assert coordinator.is_stale is True

    coordinator._last_state_at = time.time()
    assert coordinator.is_stale is False


async def test_shutdown_disconnects_and_ignores_late_callbacks(hass, monkeypatch):
    state = make_state()
    _entry, coordinator, client = _make_coordinator(
        hass, monkeypatch, initial_state=state
    )
    await coordinator.async_start()

    await coordinator.async_shutdown()

    assert client.disconnected is True
    assert client.removed_callback is True
    assert coordinator.cloud_connected is False
    coordinator.on_state_from_client(make_state(bat_pct=5))
    await hass.async_block_till_done()
    assert coordinator.data is state
    await coordinator.async_shutdown()  # idempotent
