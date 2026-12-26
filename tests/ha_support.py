"""Synthetic fixtures and fakes for Home Assistant component tests."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.roomba_v4 as component
from custom_components.roomba_v4.const import DOMAIN
from custom_components.roomba_v4.lib import cloud
from custom_components.roomba_v4.lib.cloud_mqtt import (
    NormalizedRobotState,
    parse_shadow,
)

# Entirely synthetic identifiers: never real BLIDs, IPs or e-mail addresses.
BLID_A = "00000000000000000000000000000001"
BLID_B = "00000000000000000000000000000002"
EMAIL = "test@example.invalid"
ACCOUNT_PASSWORD = "account-secret"

ROBOT_A = {
    "blid": BLID_A,
    "password": "robot-secret-a",
    "name": "Test Roomba",
    "sku": "X185040",
    "softwareVer": "p25-test",
    "svcDeplId": "v011",
    "http_base_auth": "https://auth.example.invalid",
}
ROBOT_B = {
    "blid": BLID_B,
    "password": "robot-secret-b",
    "name": "Second Roomba",
    "sku": "X705000",
    "softwareVer": "amethyst-test",
    "svcDeplId": "v011",
    "http_base_auth": "https://auth.example.invalid",
}
IOT_CREDS = {
    "mqtt_endpoint": "mqtt.example.invalid",
    "iot_clientid": "client-secret",
    "iot_token": "token-secret",
    "iot_signature": "sig-secret",
    "iot_authorizer_name": "authorizer-test",
    "token_expires_ts": None,
    "cognito_credentials": {
        "AccessKeyId": "AKIATEST",
        "SecretKey": "secret-key",
        "SecretSessionToken": "unused",
        "SessionToken": "session-token",
        "Expiration": "2030-01-01T00:00:00Z",
    },
}


def entry_data(robot: dict[str, Any] = ROBOT_A) -> dict[str, Any]:
    return {
        "email": EMAIL,
        "password": ACCOUNT_PASSWORD,
        "blid": robot["blid"],
        "name": robot["name"],
        "sku": robot["sku"],
        "firmware": robot["softwareVer"],
    }


def make_shadow(
    *,
    phase: str = "run",
    cycle: str = "clean",
    bat_pct: int = 64,
    error: int = 0,
    not_ready: int = 0,
    bin_full: bool | None = False,
    bin_present: bool = True,
    bin_full_detect: int = 2,
    flags: int = 4,
    nmssn: int = 42,
    p2map_id: str = "map-test-1",
    now: float | None = None,
) -> dict[str, Any]:
    now = time.time() if now is None else now
    reported: dict[str, Any] = {
        "sku": ROBOT_A["sku"],
        "softwareVer": ROBOT_A["softwareVer"],
        "name": ROBOT_A["name"],
        "nMssn": nmssn,
        "p2map_id": p2map_id,
        "p2maps": [{"p2map_id": p2map_id, "pmap_version": 3}],
        "cap": {
            "binFullDetect": bin_full_detect,
            "ppWetLvl": 3,
            "scrub": 3,
            "pose": 2,
            "p2maps": 3,
        },
        "bin": (
            {"present": bin_present}
            if bin_full is None
            else {"present": bin_present, "full": bin_full}
        ),
        "dock": {"state": 301},
        "cleanMissionStatus": {
            "cycle": cycle,
            "phase": phase,
            "batPct": bat_pct,
            "error": error,
            "mssnM": 7,
            "rechrgM": -1,
            "sqft": 120,
            "notReady": not_ready,
            "flags": flags,
        },
    }
    return {
        "state": {"reported": reported},
        "metadata": {
            "reported": {
                "cleanMissionStatus": {"timestamp": now},
                "bin": {"timestamp": now},
                "dock": {"timestamp": now},
            }
        },
        "version": 10,
        "timestamp": now,
    }


def make_state(
    *,
    robot: dict[str, Any] = ROBOT_A,
    shadow: dict[str, Any] | None = None,
    observed_at: float | None = None,
    **shadow_kwargs: Any,
) -> NormalizedRobotState:
    shadow = shadow if shadow is not None else make_shadow(**shadow_kwargs)
    if observed_at is None:
        observed_at = time.time()
    return parse_shadow(
        shadow,
        robot["blid"],
        observed_at=observed_at,
        robot_info=robot,
    )


class FakeCloudMQTT:
    """Deterministic stand-in for the vendored cloud MQTT client."""

    def __init__(
        self,
        iot_creds: dict[str, Any],
        robots: Any = None,
        on_state: Any = None,
        **kwargs: Any,
    ) -> None:
        del kwargs
        self.iot_creds = iot_creds
        self.robots = robots
        self.on_state = on_state
        self.calls: list[dict[str, Any]] = []
        self.connect_calls = 0
        self.disconnected = False
        self.removed_callback = False
        self.connect_fails = False
        self.raise_on_publish: Exception | None = None
        self._connected = False
        self._state: NormalizedRobotState | None = None
        self.reported: dict[str, Any] = {}

    def connect(self, debug: bool = False) -> None:
        del debug
        self.connect_calls += 1
        if not self.connect_fails:
            self._connected = True

    def wait_connected(self, timeout: float = 5.0) -> bool:
        del timeout
        return self._connected

    def disconnect(self) -> None:
        self.disconnected = True
        self._connected = False

    def state_for(self, blid: str) -> NormalizedRobotState | None:
        if self._state is not None and self._state.robot.blid == str(blid).upper():
            return self._state
        return None

    def shadow_documents(self, blid: str) -> dict[str, Any]:
        del blid
        return {"ro-currentstate": SimpleNamespace(reported=dict(self.reported))}

    def remove_state_callback(self, callback: Any) -> None:
        if self.on_state == callback:
            self.on_state = None
        self.removed_callback = True

    def add_state_callback(self, callback: Any) -> None:
        if self.on_state != callback:
            self.on_state = callback if self.on_state is None else self.on_state

    def publish_command(
        self,
        blid: str,
        command: str,
        params: dict[str, Any] | None = None,
        *,
        regions: list[dict[str, Any]] | None = None,
        p2map_id: str | None = None,
        **kwargs: Any,
    ) -> Any:
        if self.raise_on_publish is not None:
            raise self.raise_on_publish
        self.calls.append(
            {
                "blid": str(blid).upper(),
                "command": command,
                "params": params,
                "regions": regions,
                "p2map_id": p2map_id,
                "qos": kwargs.get("qos", 0),
            }
        )
        return SimpleNamespace(rc=0)

    def push(
        self,
        state: NormalizedRobotState | None = None,
        *,
        nmssn: int = 42,
        **kwargs: Any,
    ) -> None:
        if state is None:
            state = make_state(nmssn=nmssn, **kwargs)
        self._state = state
        self.reported = {"nMssn": nmssn}
        if self.on_state is not None:
            self.on_state(state)


class FakeRestClient:
    payload: Any = [
        {
            "p2map_id": "map-test-1",
            "name": "Test map",
            "state": "active",
            "visible": True,
            "rooms_metadata": [
                {"room_id": "13", "room_metadata": {"name": "Hall"}},
                {"room_id": "14", "room_metadata": {"name": "Kitchen"}},
            ],
        }
    ]
    error: Exception | None = None
    instances: list[FakeRestClient] = []

    def __init__(self, base_url: str, cognito_credentials: dict[str, Any]) -> None:
        self.base_url = base_url
        self.credentials = cognito_credentials
        self.paths: list[str] = []
        type(self).instances.append(self)

    def get(self, path: str) -> Any:
        self.paths.append(path)
        if self.error is not None:
            raise self.error
        return self.payload


async def setup_component(
    hass: Any,
    monkeypatch: Any,
    *,
    robot: dict[str, Any] = ROBOT_A,
    state: NormalizedRobotState | None = None,
    rest_fail: bool = False,
    account_robots: list[dict[str, Any]] | None = None,
) -> tuple[MockConfigEntry, FakeCloudMQTT]:
    """Set up the integration with fully synthetic fakes; no network I/O."""
    from custom_components.roomba_v4 import coordinator as coordinator_module

    state = state if state is not None else make_state(robot=robot)
    holder: dict[str, FakeCloudMQTT] = {}
    login_robots = [dict(r) for r in (account_robots or [robot])]

    def client_factory(
        iot_creds: dict[str, Any],
        robots: Any = None,
        on_state: Any = None,
        **kwargs: Any,
    ) -> FakeCloudMQTT:
        client = FakeCloudMQTT(iot_creds, robots=robots, on_state=on_state, **kwargs)
        client._state = state
        client.reported = {"nMssn": 42}
        holder["client"] = client
        return client

    def fake_login(email: str, password: str) -> tuple[list[dict], dict]:
        assert email == EMAIL
        assert password == ACCOUNT_PASSWORD
        return [dict(r) for r in login_robots], dict(IOT_CREDS)

    monkeypatch.setattr(component, "CloudMQTT", client_factory)
    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)
    FakeRestClient.instances = []
    if rest_fail:
        from custom_components.roomba_v4.lib.rest import RestError

        FakeRestClient.error = RestError(403, "Forbidden")
    else:
        FakeRestClient.error = None
    monkeypatch.setattr(coordinator_module, "RestClient", FakeRestClient)

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=robot["blid"],
        title=robot["name"],
        data=entry_data(robot),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, holder["client"]
