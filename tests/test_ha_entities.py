"""Entity tests: vacuum, sensors, binary sensors and selects on synthetic state."""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")
pytest.importorskip("homeassistant")

from homeassistant.components.vacuum import VacuumEntityFeature
from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.roomba_v4.const import FRESHNESS_RECHECK_INTERVAL

from . import ha_support
from .ha_support import (
    BLID_A,
    BLID_B,
    ROBOT_A,
    ROBOT_B,
    FakeCloudMQTT,
    make_shadow,
    make_state,
    setup_component,
)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


_ENTITY_SLUGS = {
    "phase": "cleaning_phase",
    "mission": "current_mission",
    "cloud_connected": "cloud_connection",
    "stale": "state_outdated",
    "bin_present": "dust_bin_present",
    "bin_full": "dust_bin_full",
}


def _id(platform: str, key: str) -> str:
    return f"{platform}.test_roomba_{_ENTITY_SLUGS.get(key, key)}"


async def test_initial_entity_states(hass, monkeypatch):
    _entry, _client = await setup_component(hass, monkeypatch)

    vacuum = hass.states.get("vacuum.test_roomba")
    assert vacuum is not None
    assert vacuum.state == "cleaning"
    assert "battery_level" not in vacuum.attributes
    # Raw snake_case duplicates of the dedicated entities are gone.
    for duplicate in (
        "phase",
        "cycle",
        "error_code",
        "cloud_connected",
        "cleaning_mode",
        "suction_level",
    ):
        assert duplicate not in vacuum.attributes
    assert vacuum.attributes["rooms"] == ["Hall", "Kitchen"]
    assert "last_state_at" in vacuum.attributes
    features = vacuum.attributes["supported_features"]
    for feature in (
        VacuumEntityFeature.START,
        VacuumEntityFeature.PAUSE,
        VacuumEntityFeature.STOP,
        VacuumEntityFeature.RETURN_HOME,
        VacuumEntityFeature.LOCATE,
    ):
        assert features & feature

    battery = hass.states.get(_id("sensor", "battery"))
    assert battery.state == "64"
    assert battery.attributes["unit_of_measurement"] == "%"
    assert battery.attributes["device_class"] == "battery"

    phase = hass.states.get(_id("sensor", "phase"))
    assert phase.state == "run"
    assert phase.attributes["device_class"] == "enum"

    error = hass.states.get(_id("sensor", "error"))
    assert error.state == "NO_ERROR"
    assert error.attributes["code"] == 0
    assert error.attributes["icon"] == "mdi:alert-circle-outline"

    mission = hass.states.get(_id("sensor", "mission"))
    assert mission.state == "42"
    assert mission.attributes["phase"] == "run"
    assert mission.attributes["cycle"] == "clean"
    assert mission.attributes["elapsed_minutes"] == 7
    assert mission.attributes["mission_number"] == 42
    assert mission.attributes["area_cleaned_m2"] == 11.1
    assert mission.attributes["icon"] == "mdi:map-marker-path"
    sensor_entity = hass.data["entity_components"]["sensor"].get_entity(
        _id("sensor", "mission")
    )
    assert isinstance(sensor_entity.native_value, str)

    connected = hass.states.get(_id("binary_sensor", "cloud_connected"))
    assert connected.state == "on"
    assert connected.attributes["device_class"] == "connectivity"

    stale = hass.states.get(_id("binary_sensor", "stale"))
    assert stale.state == "off"

    bin_full = hass.states.get(_id("binary_sensor", "bin_full"))
    assert bin_full.state == "off"
    assert bin_full.attributes["device_class"] == "problem"
    assert bin_full.attributes["icon"] == "mdi:delete-alert-outline"

    bin_present = hass.states.get(_id("binary_sensor", "bin_present"))
    assert bin_present.state == "on"
    assert bin_present.attributes["icon"] == "mdi:delete-outline"

    cleaning_mode = hass.states.get(_id("select", "cleaning_mode"))
    assert cleaning_mode.state == "vacuum"
    assert cleaning_mode.attributes["options"] == ["vacuum", "mop", "vac_then_mop"]
    assert cleaning_mode.attributes["assumed_state"] is True
    assert cleaning_mode.attributes["icon"] == "mdi:robot-vacuum"

    suction = hass.states.get(_id("select", "suction_level"))
    assert suction.state == "1"
    assert suction.attributes["options"] == ["1", "2", "3", "4"]
    assert suction.attributes["assumed_state"] is True
    assert suction.attributes["icon"] == "mdi:fan"

    registry = er.async_get(hass)
    assert (
        registry.async_get(_id("binary_sensor", "cloud_connected")).entity_category
        is EntityCategory.DIAGNOSTIC
    )
    assert (
        registry.async_get(_id("binary_sensor", "bin_present")).entity_category
        is EntityCategory.DIAGNOSTIC
    )
    assert registry.async_get(_id("binary_sensor", "stale")).entity_category is None
    assert registry.async_get(_id("sensor", "error")).entity_category is None


async def test_push_updates_entities(hass, monkeypatch):
    _entry, client = await setup_component(hass, monkeypatch)

    pushed = make_state(
        phase="charge",
        cycle=None,
        bat_pct=80,
        error=1,
        bin_full=True,
        flags=0,
        nmssn=43,
    )
    client.push(pushed, nmssn=43)
    await hass.async_block_till_done()

    # Active error takes precedence over phase in the normalised activity.
    assert hass.states.get("vacuum.test_roomba").state == "error"
    assert hass.states.get(_id("sensor", "battery")).state == "80"
    assert hass.states.get(_id("sensor", "phase")).state == "charge"
    assert hass.states.get(_id("sensor", "error")).state == "ROBOT_STUCK"
    assert hass.states.get(_id("sensor", "mission")).state == "43"
    assert hass.states.get(_id("binary_sensor", "bin_full")).state == "on"


async def test_mission_area_only_exposed_during_active_mission(hass, monkeypatch):
    entry, client = await setup_component(hass, monkeypatch)
    coordinator = entry.runtime_data

    mission = hass.states.get(_id("sensor", "mission"))
    assert mission.state == "42"
    assert mission.attributes["mission_number"] == 42
    assert mission.attributes["area_cleaned_m2"] == 11.1

    # Docked / no active cycle: residual sqft must not leak as a surface.
    client.push(make_state(phase="charge", cycle=None, nmssn=43), nmssn=43)
    await hass.async_block_till_done()
    mission = hass.states.get(_id("sensor", "mission"))
    assert mission.state == "43"
    assert mission.attributes["mission_number"] == 43
    assert "area_cleaned_m2" not in mission.attributes

    client.push(make_state(phase="charge", cycle="none", nmssn=44), nmssn=44)
    await hass.async_block_till_done()
    assert "area_cleaned_m2" not in hass.states.get(_id("sensor", "mission")).attributes

    # Without a mission number the state falls back to a string phase.
    client.reported = {}
    coordinator._handle_state(make_state(phase="run", cycle="clean"), from_push=True)
    await hass.async_block_till_done()
    mission = hass.states.get(_id("sensor", "mission"))
    assert mission.state == "run"
    assert mission.attributes["mission_number"] is None
    assert mission.attributes["area_cleaned_m2"] == 11.1


async def test_placeholder_rooms_are_not_exposed(hass, monkeypatch):
    monkeypatch.setattr(
        ha_support.FakeRestClient,
        "payload",
        [
            {
                "p2map_id": "map-test-1",
                "name": "Test map",
                "state": "active",
                "visible": True,
                "rooms_metadata": [
                    {"room_id": "13", "room_metadata": {"name": "Hall"}},
                    {"room_id": "160"},
                    {"room_id": "1795167764", "room_metadata": {}},
                ],
            }
        ],
    )
    entry, _client = await setup_component(hass, monkeypatch)

    assert entry.runtime_data.rooms == [
        {"id": "13", "name": "Hall", "map_id": "map-test-1"}
    ]
    assert hass.states.get("vacuum.test_roomba").attributes["rooms"] == ["Hall"]


async def test_select_change_failure_is_reported(hass, monkeypatch):
    entry, client = await setup_component(hass, monkeypatch)
    coordinator = entry.runtime_data
    selects = hass.data["entity_components"]["select"]

    # Cloud link lost: the user must get an error, and state must not pretend
    # the option was accepted.
    client._connected = False
    cleaning = selects.get_entity(_id("select", "cleaning_mode"))
    with pytest.raises(
        HomeAssistantError,
        match="Could not update the cleaning mode. Check the iRobot cloud connection",
    ):
        await cleaning.async_select_option("mop")
    assert coordinator.cleaning_mode == "vacuum"

    suction = selects.get_entity(_id("select", "suction_level"))
    with pytest.raises(
        HomeAssistantError,
        match="Could not update the suction level. Check the iRobot cloud connection",
    ):
        await suction.async_select_option("3")
    assert coordinator.suction_level == 1

    # Validation failure from the coordinator is also surfaced as an HA error.
    client._connected = True

    def fail(_option: str) -> None:
        raise ValueError("bogus option")

    monkeypatch.setattr(coordinator, "set_cleaning_mode", fail)
    with pytest.raises(
        HomeAssistantError,
        match="Could not update the cleaning mode. Check the iRobot cloud connection",
    ):
        await cleaning.async_select_option("mop")
    assert coordinator.cleaning_mode == "vacuum"


async def test_bin_full_only_exposed_when_detector_available(hass, monkeypatch):
    state = make_state(bin_full_detect=0, bin_full=None)
    await setup_component(hass, monkeypatch, state=state)

    # A robot that reports no bin-full detector gets no bin_full entity.
    assert hass.states.get(_id("binary_sensor", "bin_full")) is None
    assert hass.states.get(_id("binary_sensor", "bin_present")).state == "on"


async def test_bin_full_created_provisionally_when_state_unknown(hass, monkeypatch):
    shadow = make_shadow(bin_full_detect=2, bin_full=None)
    for key in ("cleanMissionStatus", "bin", "dock"):
        del shadow["state"]["reported"][key]
    state = make_state(shadow=shadow)
    assert state.available is False
    _, client = await setup_component(hass, monkeypatch, state=state)

    # Unknown capability at setup: nothing decided yet, no dead entity.
    assert hass.states.get(_id("binary_sensor", "bin_full")) is None
    client.push(make_state(bin_full_detect=2, bin_full=True))
    await hass.async_block_till_done()
    assert hass.states.get(_id("binary_sensor", "bin_full")).state == "on"


async def test_cloud_disconnected_and_stale_availability(hass, monkeypatch):
    entry, client = await setup_component(hass, monkeypatch)
    coordinator = entry.runtime_data

    client._connected = False
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()

    assert hass.states.get(_id("binary_sensor", "cloud_connected")).state == "off"
    assert hass.states.get(_id("sensor", "battery")).state == "unavailable"
    assert hass.states.get("vacuum.test_roomba").state == "unavailable"

    client._connected = True
    coordinator._last_state_at = time.monotonic() - coordinator.stale_after - 10
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()

    assert hass.states.get(_id("binary_sensor", "cloud_connected")).state == "on"
    assert hass.states.get(_id("binary_sensor", "stale")).state == "on"
    assert hass.states.get(_id("sensor", "battery")).state == "64"


async def test_freshness_timer_flips_stale_without_any_push(hass, monkeypatch):
    entry, _client = await setup_component(hass, monkeypatch)
    coordinator = entry.runtime_data
    assert hass.states.get(_id("binary_sensor", "stale")).state == "off"

    # Simulate time passing since the last real push, then let the periodic
    # timer fire without sending any MQTT message.
    coordinator._last_state_at = time.monotonic() - coordinator.stale_after - 1
    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=FRESHNESS_RECHECK_INTERVAL + 1),
    )
    await hass.async_block_till_done()

    assert hass.states.get(_id("binary_sensor", "stale")).state == "on"
    # Staleness is a warning only: entities stay available while the cloud is up.
    assert hass.states.get(_id("binary_sensor", "cloud_connected")).state == "on"
    assert hass.states.get(_id("sensor", "battery")).state == "64"


async def test_connection_callbacks_mark_entities_unavailable_and_recover(
    hass, monkeypatch
):
    class ConnectionAwareFakeCloudMQTT(FakeCloudMQTT):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.connection_callbacks = []

        @property
        def connected(self) -> bool:
            return self._connected

        def add_connection_callback(self, callback) -> None:
            self.connection_callbacks.append(callback)

        def remove_connection_callback(self, callback) -> None:
            if callback in self.connection_callbacks:
                self.connection_callbacks.remove(callback)

        def set_connected(self, connected: bool) -> None:
            self._connected = connected
            for callback in list(self.connection_callbacks):
                callback(connected)

    monkeypatch.setattr(ha_support, "FakeCloudMQTT", ConnectionAwareFakeCloudMQTT)
    _entry, client = await setup_component(hass, monkeypatch)
    assert hass.states.get(_id("binary_sensor", "cloud_connected")).state == "on"
    assert hass.states.get(_id("sensor", "battery")).state == "64"

    client.set_connected(False)
    await hass.async_block_till_done()
    assert hass.states.get(_id("binary_sensor", "cloud_connected")).state == "off"
    assert hass.states.get(_id("sensor", "battery")).state == "unavailable"

    client.set_connected(True)
    await hass.async_block_till_done()
    assert hass.states.get(_id("binary_sensor", "cloud_connected")).state == "on"
    assert hass.states.get(_id("sensor", "battery")).state == "64"


async def test_update_entity_service_refreshes_without_error(hass, monkeypatch):
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, "homeassistant", {})
    entry, _client = await setup_component(hass, monkeypatch)
    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        {"entity_id": _id("sensor", "battery")},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert hass.states.get(_id("sensor", "battery")).state == "64"
    assert entry.runtime_data.last_update_success is True


async def test_selects_only_store_next_command_parameters(hass, monkeypatch):
    entry, client = await setup_component(hass, monkeypatch)
    coordinator = entry.runtime_data

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": _id("select", "cleaning_mode"), "option": "mop"},
        blocking=True,
    )
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": _id("select", "suction_level"), "option": "3"},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert hass.states.get(_id("select", "cleaning_mode")).state == "mop"
    assert hass.states.get(_id("select", "suction_level")).state == "3"
    assert coordinator.cleaning_mode == "mop"
    assert coordinator.suction_level == 3
    assert client.calls == []

    await hass.services.async_call(
        "vacuum",
        "start",
        {"entity_id": "vacuum.test_roomba"},
        blocking=True,
    )
    assert client.calls[-1] == {
        "blid": BLID_A,
        "command": "start",
        "params": {"operatingMode": 4, "suctionLevel": 3},
        "regions": None,
        "p2map_id": "map-test-1",
        "qos": 1,
    }


async def test_vacuum_services_map_to_confirmed_commands(hass, monkeypatch):
    _entry, client = await setup_component(hass, monkeypatch)

    await hass.services.async_call(
        "vacuum", "start", {"entity_id": "vacuum.test_roomba"}, blocking=True
    )
    await hass.services.async_call(
        "vacuum", "pause", {"entity_id": "vacuum.test_roomba"}, blocking=True
    )
    await hass.services.async_call(
        "vacuum", "stop", {"entity_id": "vacuum.test_roomba"}, blocking=True
    )
    await hass.services.async_call(
        "vacuum", "return_to_base", {"entity_id": "vacuum.test_roomba"}, blocking=True
    )
    await hass.services.async_call(
        "vacuum", "locate", {"entity_id": "vacuum.test_roomba"}, blocking=True
    )

    assert [call["command"] for call in client.calls] == [
        "start",
        "pause",
        "stop",
        "dock",
        "find",
    ]
    for call in client.calls:
        assert call["qos"] == 1
        assert call["blid"] == BLID_A


async def test_unload_disconnects_client(hass, monkeypatch):
    entry, client = await setup_component(hass, monkeypatch)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert client.disconnected is True
    assert client.removed_callback is True


async def test_only_configured_robot_is_controlled(hass, monkeypatch):
    # Even when the account has two robots, setup hands only the configured one
    # to CloudMQTT; commands can never fan out to the other robot.
    entry, client = await setup_component(
        hass,
        monkeypatch,
        robot=ROBOT_A,
        account_robots=[ROBOT_A, ROBOT_B],
    )
    coordinator = entry.runtime_data
    assert coordinator.blid == ROBOT_A["blid"] == BLID_A
    assert coordinator.robot["blid"] == ROBOT_A["blid"]
    assert client.robots == [ROBOT_A]
    assert all(r["blid"] != BLID_B for r in client.robots)


async def test_clean_room_service_targets_region_and_rejects_unknown(hass, monkeypatch):
    _entry, client = await setup_component(hass, monkeypatch)

    await hass.services.async_call(
        "roomba_v4",
        "clean_room",
        {"entity_id": "vacuum.test_roomba", "room": "hall"},
        blocking=True,
    )
    call = client.calls[-1]
    assert call["command"] == "start"
    assert call["params"] == {"operatingMode": 2, "suctionLevel": 1}
    assert call["regions"] == [
        {"region_id": "13", "type": "rid", "params": {"operatingMode": 2}}
    ]
    assert call["qos"] == 1

    await hass.services.async_call(
        "roomba_v4",
        "clean_room",
        {"entity_id": "vacuum.test_roomba", "room": "14"},
        blocking=True,
    )
    assert client.calls[-1]["regions"][0]["region_id"] == "14"

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "roomba_v4",
            "clean_room",
            {"entity_id": "vacuum.test_roomba", "room": "Garage"},
            blocking=True,
        )


async def test_bin_full_created_when_classic_shadow_arrives_after_currentstate(
    hass, monkeypatch
):
    shadow = make_shadow(bin_full_detect=2, bin_full=None)
    for key in ("cleanMissionStatus", "bin", "dock"):
        del shadow["state"]["reported"][key]
    initial = make_state(shadow=shadow)
    assert initial.available is False
    _entry, client = await setup_component(hass, monkeypatch, state=initial)

    # Unknown capability at setup: nothing decided yet, no entity.
    assert hass.states.get(_id("binary_sensor", "bin_full")) is None

    # ro-currentstate arrives first: available runtime state, but no classic
    # shadow yet (no cap.binFullDetect and no bin.full).
    current_shadow = make_shadow(bin_full=None)
    del current_shadow["state"]["reported"]["cap"]
    current = make_state(shadow=current_shadow)
    assert current.available is True
    assert current.robot.capabilities.bin_full_detect is False
    assert current.bin.full is None
    client.push(current)
    await hass.async_block_till_done()
    assert hass.states.get(_id("binary_sensor", "bin_full")) is None

    # The classic shadow then reports the detector: the pending listener must
    # still be subscribed and create the entity.
    client.push(make_state(bin_full_detect=2, bin_full=True))
    await hass.async_block_till_done()
    bin_full = hass.states.get(_id("binary_sensor", "bin_full"))
    assert bin_full is not None
    assert bin_full.state == "on"


async def test_selects_restore_last_option_after_reload(hass, monkeypatch):
    entry, client = await setup_component(hass, monkeypatch)

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": _id("select", "cleaning_mode"), "option": "mop"},
        blocking=True,
    )
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": _id("select", "suction_level"), "option": "3"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert client.calls == []

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = entry.runtime_data
    assert hass.states.get(_id("select", "cleaning_mode")).state == "mop"
    assert hass.states.get(_id("select", "suction_level")).state == "3"
    assert coordinator.cleaning_mode == "mop"
    assert coordinator.suction_level == 3
    # Restoring preferences must not publish any command on setup.
    assert coordinator._client.calls == []


async def test_clean_room_prefers_exact_id_over_room_name(hass, monkeypatch):
    monkeypatch.setattr(
        ha_support.FakeRestClient,
        "payload",
        [
            {
                "p2map_id": "map-test-1",
                "name": "Test map",
                "state": "active",
                "visible": True,
                "rooms_metadata": [
                    {"room_id": "14", "room_metadata": {"name": "13"}},
                    {"room_id": "13", "room_metadata": {"name": "Hall"}},
                ],
            }
        ],
    )
    _entry, client = await setup_component(hass, monkeypatch)

    await hass.services.async_call(
        "roomba_v4",
        "clean_room",
        {"entity_id": "vacuum.test_roomba", "room": "13"},
        blocking=True,
    )
    assert client.calls[-1]["regions"][0]["region_id"] == "13"

    await hass.services.async_call(
        "roomba_v4",
        "clean_room",
        {"entity_id": "vacuum.test_roomba", "room": "Hall"},
        blocking=True,
    )
    assert client.calls[-1]["regions"][0]["region_id"] == "13"


async def test_clean_room_normalizes_names_and_rejects_ambiguity(hass, monkeypatch):
    monkeypatch.setattr(
        ha_support.FakeRestClient,
        "payload",
        [
            {
                "p2map_id": "map-test-1",
                "name": "Test map",
                "state": "active",
                "visible": True,
                "rooms_metadata": [
                    {"room_id": "21", "room_metadata": {"name": "Cafe\u0301"}},
                    {"room_id": "22", "room_metadata": {"name": "Caf\u00e9"}},
                    {"room_id": "23", "room_metadata": {"name": "E\u0301tage"}},
                ],
            }
        ],
    )
    _entry, client = await setup_component(hass, monkeypatch)

    # NFC query matches an NFD name (and case-insensitively).
    await hass.services.async_call(
        "roomba_v4",
        "clean_room",
        {"entity_id": "vacuum.test_roomba", "room": "  \u00c9TAGE "},
        blocking=True,
    )
    assert client.calls[-1]["regions"][0]["region_id"] == "23"

    # Two rooms share the same normalized name: refuse instead of guessing.
    with pytest.raises(HomeAssistantError, match="Ambiguous room"):
        await hass.services.async_call(
            "roomba_v4",
            "clean_room",
            {"entity_id": "vacuum.test_roomba", "room": "caf\u00e9"},
            blocking=True,
        )


async def test_clean_room_rejects_empty_room_and_empty_ids(hass, monkeypatch):
    monkeypatch.setattr(
        ha_support.FakeRestClient,
        "payload",
        [
            {
                "p2map_id": "map-test-1",
                "name": "Test map",
                "state": "active",
                "visible": True,
                "rooms_metadata": [
                    {"room_id": "", "room_metadata": {"name": "EmptyId"}},
                    {"room_id": "13", "room_metadata": {"name": "Hall"}},
                ],
            }
        ],
    )
    _entry, client = await setup_component(hass, monkeypatch)

    for empty in ("", "   "):
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                "roomba_v4",
                "clean_room",
                {"entity_id": "vacuum.test_roomba", "room": empty},
                blocking=True,
            )

    # Rooms with an empty region id are never selectable by name.
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "roomba_v4",
            "clean_room",
            {"entity_id": "vacuum.test_roomba", "room": "EmptyId"},
            blocking=True,
        )

    await hass.services.async_call(
        "roomba_v4",
        "clean_room",
        {"entity_id": "vacuum.test_roomba", "room": "Hall"},
        blocking=True,
    )
    assert client.calls[-1]["regions"][0]["region_id"] == "13"
