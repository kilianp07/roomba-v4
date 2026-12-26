"""Coordinator tests: push updates, bounded seed, REST rooms, commands."""

from __future__ import annotations

import time
from datetime import datetime

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")
pytest.importorskip("homeassistant")

import custom_components.roomba_v4 as component
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.roomba_v4 import coordinator as coordinator_module
from custom_components.roomba_v4.const import (
    DOMAIN,
    RELOGIN_RETRY_SECONDS,
)
from custom_components.roomba_v4.coordinator import RoombaV4Coordinator, parse_p2maps
from custom_components.roomba_v4.lib import cloud
from custom_components.roomba_v4.lib.cloud import CloudError

from .ha_support import (
    BLID_A,
    EMAIL,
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


class ConnectionAwareFakeCloudMQTT(FakeCloudMQTT):
    """FakeCloudMQTT that exposes connection callbacks and a public state."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.connection_callbacks: list = []

    @property
    def connected(self) -> bool:
        return self._connected

    def add_connection_callback(self, callback) -> None:
        if callback not in self.connection_callbacks:
            self.connection_callbacks.append(callback)

    def remove_connection_callback(self, callback) -> None:
        if callback in self.connection_callbacks:
            self.connection_callbacks.remove(callback)

    def set_connected(self, connected: bool) -> None:
        self._connected = connected
        for callback in list(self.connection_callbacks):
            callback(connected)


def _make_coordinator(
    hass,
    monkeypatch,
    *,
    initial_state=None,
    rest_fail=False,
    client_cls=FakeCloudMQTT,
    iot_creds=None,
):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_A,
        title="Test Roomba",
        data=entry_data(ROBOT_A),
    )
    credentials = dict(IOT_CREDS if iot_creds is None else iot_creds)
    coordinator = RoombaV4Coordinator(
        hass, entry, robot=dict(ROBOT_A), iot_creds=credentials
    )
    client = client_cls(credentials, robots=[ROBOT_A])
    client._state = initial_state
    client.reported = {"cleanMissionStatus": {"nMssn": 42}}
    coordinator.attach_client(client)
    FakeRestClient.instances = []
    FakeRestClient.error = None
    if rest_fail:
        from custom_components.roomba_v4.lib.rest import RestError

        FakeRestClient.error = RestError(500, "boom")
    monkeypatch.setattr(coordinator_module, "RestClient", FakeRestClient)
    return entry, coordinator, client


def test_parse_p2maps_filters_placeholder_rooms():
    payload = [
        {
            "p2map_id": "map-test-1",
            "state": "active",
            "rooms_metadata": [
                {"room_id": "13", "room_metadata": {"name": "Hall"}},
                {"room_id": "14", "room_metadata": {"name": "Room 14"}},
                {"room_id": "160"},
                {"room_id": "1795167764", "room_metadata": {}},
                {"room_id": "15", "room_metadata": {"room_name": "Kitchen"}},
            ],
        }
    ]

    map_id, rooms = parse_p2maps(payload)

    assert map_id == "map-test-1"
    assert rooms == [
        {"id": "13", "name": "Hall", "map_id": "map-test-1"},
        # A real room name that happens to look like the fallback is kept.
        {"id": "14", "name": "Room 14", "map_id": "map-test-1"},
        {"id": "15", "name": "Kitchen", "map_id": "map-test-1"},
    ]


def test_parse_p2maps_falls_back_when_room_id_is_null_or_empty():
    payload = [
        {
            "p2map_id": "map-test-1",
            "state": "active",
            "rooms_metadata": [
                {"room_id": None, "id": "13", "room_metadata": {"name": "Hall"}},
                {"room_id": "", "id": "14", "room_metadata": {"name": "Kitchen"}},
                {"room_id": "  ", "room_metadata": {"name": "Blank"}},
                {"room_id": None, "id": None, "room_metadata": {"name": "No id"}},
                {"room_id": None, "id": "", "room_metadata": {"name": "Empty id"}},
                {"room_id": None, "id": 15, "room_metadata": {"name": "Study"}},
            ],
        }
    ]

    map_id, rooms = parse_p2maps(payload)

    assert map_id == "map-test-1"
    assert rooms == [
        {"id": "13", "name": "Hall", "map_id": "map-test-1"},
        {"id": "14", "name": "Kitchen", "map_id": "map-test-1"},
        {"id": "15", "name": "Study", "map_id": "map-test-1"},
    ]


async def test_mission_number_reads_clean_mission_status_first(hass, monkeypatch):
    state = make_state()
    _entry, coordinator, client = _make_coordinator(
        hass, monkeypatch, initial_state=state
    )
    client.reported = {"cleanMissionStatus": {"nMssn": 7}, "nMssn": 99}

    assert coordinator.mission_number == 7

    client.reported = {"nMssn": 88}
    assert coordinator.mission_number == 88


async def test_start_seeds_initial_state_and_rooms(hass, monkeypatch):
    state = make_state()
    entry, coordinator, client = _make_coordinator(
        hass, monkeypatch, initial_state=state
    )

    await coordinator.async_start()

    assert coordinator.data is state
    assert coordinator.config_entry is entry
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
    assert client.disconnected is True


async def test_start_wait_timeout_disconnects_client(hass, monkeypatch):
    _entry, coordinator, client = _make_coordinator(hass, monkeypatch)
    monkeypatch.setattr(client, "wait_connected", lambda timeout=5.0: False)

    with pytest.raises(ConfigEntryNotReady):
        await coordinator.async_start()
    assert client.connect_calls == 1
    assert client.disconnected is True


async def test_start_connect_exception_disconnects_client(hass, monkeypatch):
    _entry, coordinator, client = _make_coordinator(hass, monkeypatch)

    def broken_connect(debug=False):
        raise OSError("socket down")

    monkeypatch.setattr(client, "connect", broken_connect)

    with pytest.raises(ConfigEntryNotReady):
        await coordinator.async_start()
    assert client.disconnected is True


async def test_setup_forward_failure_shuts_down_client(hass, monkeypatch):
    state = make_state()
    holder: dict[str, FakeCloudMQTT] = {}

    def client_factory(iot_creds, robots=None, on_state=None, **kwargs):
        client = FakeCloudMQTT(iot_creds, robots=robots, on_state=on_state, **kwargs)
        client._state = state
        holder["client"] = client
        return client

    def fake_login(email, password):
        assert email == EMAIL
        return [dict(ROBOT_A)], dict(IOT_CREDS)

    async def failing_forward(entry, platforms):
        raise RuntimeError("platform setup failed")

    monkeypatch.setattr(component, "CloudMQTT", client_factory)
    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)
    monkeypatch.setattr(FakeRestClient, "error", None)
    monkeypatch.setattr(coordinator_module, "RestClient", FakeRestClient)
    monkeypatch.setattr(
        hass.config_entries, "async_forward_entry_setups", failing_forward
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_A,
        title="Test Roomba",
        data=entry_data(ROBOT_A),
    )
    entry.add_to_hass(hass)

    with pytest.raises(RuntimeError):
        await component.async_setup_entry(hass, entry)
    assert entry.runtime_data is None
    assert holder["client"].disconnected is True
    assert holder["client"].removed_callback is True


async def test_setup_invalid_cloud_json_retries(hass, monkeypatch):
    def fake_login(email, password):
        raise CloudError(
            "Failed to fetch discovery endpoints: Invalid JSON response",
            auth_failed=False,
        )

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_A,
        title="Test Roomba",
        data=entry_data(ROBOT_A),
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id) is False
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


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


async def test_area_cleaned_resets_when_cycle_returns_to_none(hass, monkeypatch):
    state = make_state(cycle="clean", phase="run")
    _entry, coordinator, client = _make_coordinator(
        hass, monkeypatch, initial_state=state
    )
    await coordinator.async_start()
    assert coordinator.data.mission.area_cleaned_m2 == 11.1

    client.push(make_state(cycle="none", phase="charge", bat_pct=80))
    await hass.async_block_till_done()

    assert coordinator.data.mission.cycle == "none"
    assert coordinator.data.mission.area_cleaned_m2 is None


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

    coordinator._last_state_at = time.monotonic() - coordinator.stale_after - 5
    assert coordinator.is_stale is True

    coordinator._last_state_at = time.monotonic()
    assert coordinator.is_stale is False


async def test_update_data_returns_current_or_raises_when_empty(hass, monkeypatch):
    _entry, coordinator, client = _make_coordinator(
        hass, monkeypatch, initial_state=make_state()
    )
    await coordinator.async_start()

    assert await coordinator._async_update_data() is coordinator.data

    coordinator.data = None
    client._state = None
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()

    client._state = make_state(bat_pct=33)
    state = await coordinator._async_update_data()
    assert state.battery.level_pct == 33


async def test_synthetic_command_state_does_not_refresh_freshness(hass, monkeypatch):
    _entry, coordinator, _client = _make_coordinator(
        hass, monkeypatch, initial_state=make_state()
    )
    await coordinator.async_start()
    baseline = time.monotonic() - coordinator.stale_after - 10
    coordinator._last_state_at = baseline

    synthetic = make_state(bat_pct=55)
    coordinator.on_state_from_client(synthetic, from_push=False)
    await hass.async_block_till_done()

    assert coordinator.data is synthetic
    assert coordinator._last_state_at == baseline

    pushed = make_state(bat_pct=66)
    coordinator.on_state_from_client(pushed, from_push=True)
    await hass.async_block_till_done()

    assert coordinator.data is pushed
    assert coordinator._last_state_at > baseline


async def test_connection_loss_notifies_listeners_and_schedules_recovery(
    hass, monkeypatch
):
    scheduled = []

    def fake_call_later(hass_obj, delay, action):
        scheduled.append((delay, action))
        return lambda: None

    monkeypatch.setattr(coordinator_module, "async_call_later", fake_call_later)
    _entry, coordinator, client = _make_coordinator(
        hass,
        monkeypatch,
        initial_state=make_state(),
        client_cls=ConnectionAwareFakeCloudMQTT,
    )
    await coordinator.async_start()
    listened = []
    coordinator.async_add_listener(lambda: listened.append(coordinator.cloud_connected))

    client.set_connected(False)
    await hass.async_block_till_done()

    assert listened and listened[-1] is False
    assert scheduled
    assert scheduled[-1][0] == RELOGIN_RETRY_SECONDS

    client.set_connected(True)
    await hass.async_block_till_done()
    assert listened[-1] is True
    await coordinator.async_shutdown()


async def test_connection_loss_during_startup_does_not_schedule_recovery(
    hass, monkeypatch
):
    scheduled = []

    def fake_call_later(hass_obj, delay, action):
        scheduled.append((delay, action))
        return lambda: None

    monkeypatch.setattr(coordinator_module, "async_call_later", fake_call_later)
    _entry, coordinator, client = _make_coordinator(
        hass,
        monkeypatch,
        initial_state=make_state(),
        client_cls=ConnectionAwareFakeCloudMQTT,
    )
    client.connect_fails = True
    client.set_connected(False)

    with pytest.raises(ConfigEntryNotReady):
        await coordinator.async_start()
    await hass.async_block_till_done()
    assert scheduled == []


async def test_token_expiry_schedules_preventive_reload(hass, monkeypatch):
    scheduled = []

    def fake_call_later(hass_obj, delay, action):
        scheduled.append((delay, action))
        return lambda: None

    monkeypatch.setattr(coordinator_module, "async_call_later", fake_call_later)
    iot_creds = {**IOT_CREDS, "token_expires_ts": time.time() + 1000}
    entry, coordinator, _client = _make_coordinator(
        hass,
        monkeypatch,
        initial_state=make_state(),
        iot_creds=iot_creds,
    )
    await coordinator.async_start()

    assert len(scheduled) == 1
    delay, action = scheduled[0]
    assert 0 < delay <= 700.5

    reloads = []
    monkeypatch.setattr(
        hass.config_entries,
        "async_schedule_reload",
        lambda entry_id: reloads.append(entry_id),
    )
    action(datetime.now())
    assert reloads == [entry.entry_id]


async def test_renew_session_starts_reauth_on_invalid_credentials(hass, monkeypatch):
    entry, coordinator, _client = _make_coordinator(
        hass, monkeypatch, initial_state=make_state()
    )
    entry.add_to_hass(hass)

    def fake_login(email, password):
        raise CloudError("Gigya login failed: bad credentials", auth_failed=True)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    await coordinator.async_renew_session()
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert any(
        flow["context"].get("source") == "reauth"
        and flow["context"].get("entry_id") == entry.entry_id
        for flow in flows
    )


async def test_renew_session_reloads_on_success_and_reauth_when_robot_gone(
    hass, monkeypatch
):
    entry, coordinator, _client = _make_coordinator(
        hass, monkeypatch, initial_state=make_state()
    )
    entry.add_to_hass(hass)
    reloads = []
    monkeypatch.setattr(
        hass.config_entries,
        "async_schedule_reload",
        lambda entry_id: reloads.append(entry_id),
    )
    monkeypatch.setattr(
        cloud,
        "fetch_robot_credentials",
        lambda email, password: ([dict(ROBOT_A)], dict(IOT_CREDS)),
    )

    await coordinator.async_renew_session()
    assert reloads == [entry.entry_id]

    monkeypatch.setattr(
        cloud,
        "fetch_robot_credentials",
        lambda email, password: ([], dict(IOT_CREDS)),
    )
    await coordinator.async_renew_session()
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert any(
        flow["context"].get("source") == "reauth"
        and flow["context"].get("entry_id") == entry.entry_id
        for flow in flows
    )


async def test_renew_session_reschedules_on_transient_failure(hass, monkeypatch):
    scheduled = []
    monkeypatch.setattr(
        coordinator_module,
        "async_call_later",
        lambda hass_obj, delay, action: (
            scheduled.append((delay, action)) or (lambda: None)
        ),
    )
    _entry, coordinator, _client = _make_coordinator(
        hass, monkeypatch, initial_state=make_state()
    )

    def fake_login(email, password):
        raise CloudError("Network error contacting discovery", auth_failed=False)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)
    await coordinator.async_renew_session()

    assert scheduled
    assert scheduled[-1][0] == RELOGIN_RETRY_SECONDS


async def test_session_recovery_backs_off_and_resets_on_clean_schedule(
    hass, monkeypatch
):
    scheduled = []
    monkeypatch.setattr(
        coordinator_module,
        "async_call_later",
        lambda hass_obj, delay, action: scheduled.append(delay) or (lambda: None),
    )
    _entry, coordinator, _client = _make_coordinator(
        hass, monkeypatch, initial_state=make_state()
    )

    for _ in range(4):
        coordinator._unsub_recovery = None
        coordinator._schedule_session_recovery()

    assert scheduled == [
        RELOGIN_RETRY_SECONDS,
        RELOGIN_RETRY_SECONDS * 2,
        RELOGIN_RETRY_SECONDS * 4,
        RELOGIN_RETRY_SECONDS * 8,
    ]

    coordinator._cancel_recovery()
    coordinator._schedule_session_recovery()
    assert scheduled[-1] == RELOGIN_RETRY_SECONDS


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
