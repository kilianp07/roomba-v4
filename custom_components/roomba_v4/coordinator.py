"""Push coordinator for a single Roomba v4 robot."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CLEANING_MODE_TO_CODE,
    CONF_BLID,
    CONF_EMAIL,
    CONF_FIRMWARE,
    CONF_HTTP_BASE_AUTH,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_SKU,
    CONNECT_TIMEOUT,
    DEFAULT_OPERATING_MODE,
    DEFAULT_SUCTION_LEVEL,
    DOMAIN,
    FRESHNESS_RECHECK_INTERVAL,
    RELOGIN_RETRY_MAX_SECONDS,
    RELOGIN_RETRY_SECONDS,
    SEED_TIMEOUT,
    STALE_AFTER_SECONDS,
    SUCTION_LEVEL_VALUES,
    TOKEN_REFRESH_MARGIN,
    classify_cloud_error,
    find_robot,
)
from .lib import cloud
from .lib.cloud_mqtt import NormalizedRobotState, parse_shadow
from .lib.rest import RestClient

_LOGGER = logging.getLogger(__name__)


def _first_map(payload: Any) -> dict[str, Any] | None:
    if isinstance(payload, dict):
        for key in ("p2maps", "maps", "items"):
            nested = payload.get(key)
            if isinstance(nested, list):
                payload = nested
                break
        else:
            payload = [payload]
    if not isinstance(payload, list):
        return None
    maps = [item for item in payload if isinstance(item, dict)]
    for item in maps:
        if str(item.get("state") or "").lower() == "active":
            return item
    return maps[0] if maps else None


def _map_id(map_entry: dict[str, Any]) -> str | None:
    for key in ("p2map_id", "pmap_id", "id"):
        value = map_entry.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _first_non_empty_id(*candidates: Any) -> str | None:
    for value in candidates:
        if value is None or isinstance(value, bool):
            continue
        text = str(value).strip()
        if text:
            return text
    return None


def parse_p2maps(payload: Any) -> tuple[str | None, list[dict[str, str]]]:
    """Extract the active map id and tolerant room list from /v1/p2maps."""
    map_entry = _first_map(payload)
    if map_entry is None:
        return None, []
    map_id = _map_id(map_entry)
    raw_rooms = (
        map_entry.get("rooms_metadata")
        or map_entry.get("rooms")
        or map_entry.get("room_metadata")
        or []
    )
    rooms: list[dict[str, str]] = []
    if not isinstance(raw_rooms, list):
        return map_id, rooms
    for entry in raw_rooms:
        if not isinstance(entry, dict):
            continue
        metadata = entry.get("room_metadata")
        if not isinstance(metadata, dict):
            metadata = entry
        room_id = _first_non_empty_id(
            entry.get("room_id"),
            entry.get("id"),
            metadata.get("room_id"),
            metadata.get("id"),
        )
        if room_id is None:
            continue
        name = (
            metadata.get("name")
            or metadata.get("room_name")
            or metadata.get("roomName")
            or entry.get("name")
        )
        if not isinstance(name, str):
            continue
        name = name.strip()
        if not name:
            # Skip unnamed rooms instead of exposing synthetic placeholders
            # such as "Room 1795167764" in automation-facing attributes.
            continue
        rooms.append({"id": room_id, "name": name, "map_id": map_id or ""})
    return map_id, rooms


class RoombaV4Coordinator(DataUpdateCoordinator[NormalizedRobotState]):
    """Event-driven coordinator fed by CloudMQTT push callbacks."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        *,
        robot: dict[str, Any],
        iot_creds: dict[str, Any] | None = None,
    ) -> None:
        self.robot = dict(robot)
        self.entry = entry
        self.blid = str(robot.get("blid") or entry.data.get(CONF_BLID) or "").upper()
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{self.blid}",
            update_interval=None,
        )
        self.name = str(entry.data.get(CONF_NAME) or robot.get("name") or self.blid)
        self.sku = str(robot.get("sku") or entry.data.get(CONF_SKU) or "")
        self.firmware = str(
            robot.get("softwareVer") or entry.data.get(CONF_FIRMWARE) or ""
        )
        self._rest_base_url = str(
            robot.get("http_base_auth") or entry.data.get(CONF_HTTP_BASE_AUTH) or ""
        )
        self._cognito_credentials = dict(
            (iot_creds or {}).get("cognito_credentials") or {}
        )
        self._client: Any = None
        self._last_state_at: float | None = None
        self._last_state_wall_at: float | None = None
        self._stale_after = STALE_AFTER_SECONDS
        self._first_state = asyncio.Event()
        self._shutdown = False
        self._iot_creds = dict(iot_creds or {})
        self._token_expires_ts = self._parse_token_expiry(
            self._iot_creds.get("token_expires_ts")
        )
        self._renewal_lock = asyncio.Lock()
        self._startup_done = False
        self._unsub_freshness: Callable[[], None] | None = None
        self._unsub_token_refresh: Callable[[], None] | None = None
        self._unsub_recovery: Callable[[], None] | None = None
        self._recovery_attempts = 0
        self.rooms: list[dict[str, str]] = []
        self.p2map_id: str | None = None
        self.cleaning_mode = "vacuum"
        self.suction_level = DEFAULT_SUCTION_LEVEL
        self.last_error: str | None = None

    @staticmethod
    def _parse_token_expiry(value: Any) -> float | None:
        if value is None or isinstance(value, bool):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    # -- wiring -------------------------------------------------------------

    def attach_client(self, client: Any) -> None:
        self._client = client
        add_callback = getattr(client, "add_state_callback", None)
        if callable(add_callback):
            add_callback(self.on_state_from_client)
        add_connection = getattr(client, "add_connection_callback", None)
        if callable(add_connection):
            add_connection(self.on_connection_from_client)

    def on_state_from_client(
        self, state: NormalizedRobotState, from_push: bool = True
    ) -> None:
        """Called from the paho network thread; hop back to the HA loop."""
        if self._shutdown:
            return
        try:
            self.hass.loop.call_soon_threadsafe(self._handle_state, state, from_push)
        except RuntimeError:  # event loop already closed during shutdown
            return

    def on_connection_from_client(self, connected: bool) -> None:
        """Called from the paho network thread on CONNACK/disconnect."""
        if self._shutdown:
            return
        try:
            self.hass.loop.call_soon_threadsafe(
                self._handle_connection_change, bool(connected)
            )
        except RuntimeError:  # event loop already closed during shutdown
            return

    def _handle_connection_change(self, connected: bool) -> None:
        if self._shutdown:
            return
        if connected:
            self._cancel_recovery()
        elif self._startup_done:
            # A failed initial CONNACK is handled by async_start/ConfigEntryNotReady;
            # only schedule session recovery once setup has completed.
            self._schedule_session_recovery()
        self.async_update_listeners()

    def _handle_state(
        self, state: NormalizedRobotState | None, from_push: bool = True
    ) -> None:
        if self._shutdown or state is None:
            return
        state_blid = str(getattr(state.robot, "blid", "") or "").upper()
        if state_blid and state_blid != self.blid:
            return
        if from_push:
            self._last_state_at = time.monotonic()
            self._last_state_wall_at = time.time()
            self._first_state.set()
        if state.mission is not None:
            cycle = str(state.mission.cycle or "").strip().lower()
            if cycle in {"", "none", "unknown"}:
                state.mission.area_cleaned_m2 = None
        self.async_set_updated_data(state)

    async def _async_update_data(self) -> NormalizedRobotState:
        """Refresh hook used by homeassistant.update_entity and retries."""
        if self.data is not None:
            return self.data
        client = self._client
        if client is not None:
            try:
                state = client.state_for(self.blid)
            except Exception:
                state = None
            if state is not None:
                return state
        raise UpdateFailed("No cloud state received yet")

    # -- lifecycle ----------------------------------------------------------

    async def _async_disconnect_client(self) -> None:
        client = self._client
        if client is None:
            return
        disconnect = getattr(client, "disconnect", None)
        if not callable(disconnect):
            return
        try:
            await self.hass.async_add_executor_job(disconnect)
        except Exception as exc:  # pragma: no cover - defensive cleanup
            _LOGGER.debug(
                "Cloud MQTT cleanup disconnect failed: %s", type(exc).__name__
            )

    async def async_start(self) -> None:
        """Connect MQTT, seed initial state (bounded) and fetch room names."""
        if self._client is None:
            raise ConfigEntryNotReady("Cloud MQTT client is not attached")
        try:
            await self.hass.async_add_executor_job(self._client.connect)
            connected = await self.hass.async_add_executor_job(
                self._client.wait_connected, CONNECT_TIMEOUT
            )
            if not connected:
                raise ConfigEntryNotReady("Timed out connecting to iRobot cloud MQTT")
        except Exception as exc:
            await self._async_disconnect_client()
            if isinstance(exc, ConfigEntryNotReady):
                raise
            raise ConfigEntryNotReady(
                f"Could not connect to iRobot cloud MQTT ({type(exc).__name__})"
            ) from exc

        try:
            initial = self._client.state_for(self.blid)
        except Exception:
            initial = None
        if initial is not None:
            self._handle_state(initial)

        if self.data is None:
            try:
                await asyncio.wait_for(self._first_state.wait(), SEED_TIMEOUT)
            except (TimeoutError, asyncio.TimeoutError):
                _LOGGER.warning(
                    "No initial shadow state for %s within %.1fs",
                    self.blid,
                    SEED_TIMEOUT,
                )

        if self.data is None:
            placeholder = parse_shadow(
                {},
                self.blid,
                observed_at=time.time(),
                robot_info=self.robot,
            )
            self._handle_state(placeholder, from_push=False)

        await self._async_fetch_rooms()
        self._startup_done = True
        self._schedule_token_refresh()

    async def async_shutdown(self) -> None:
        """Remove callbacks and disconnect the paho network thread cleanly."""
        if self._shutdown:
            return
        self._shutdown = True
        self._startup_done = False
        self._cancel_freshness_timer()
        self._cancel_token_refresh()
        self._cancel_recovery()
        client = self._client
        if client is not None:
            remove_callback = getattr(client, "remove_state_callback", None)
            if callable(remove_callback):
                try:
                    remove_callback(self.on_state_from_client)
                except Exception as exc:  # pragma: no cover - defensive
                    _LOGGER.debug("Callback removal failed: %s", type(exc).__name__)
            remove_connection = getattr(client, "remove_connection_callback", None)
            if callable(remove_connection):
                try:
                    remove_connection(self.on_connection_from_client)
                except Exception as exc:  # pragma: no cover - defensive
                    _LOGGER.debug(
                        "Connection callback removal failed: %s", type(exc).__name__
                    )
            try:
                await self.hass.async_add_executor_job(client.disconnect)
            except Exception as exc:  # pragma: no cover - defensive
                _LOGGER.warning("Cloud MQTT disconnect failed: %s", type(exc).__name__)
        await super().async_shutdown()

    # -- freshness monitor / session renewal --------------------------------

    def start_freshness_timer(self) -> Callable[[], None]:
        """Start periodic staleness re-evaluation; returns the unsubscribe."""
        if self._unsub_freshness is None:
            self._unsub_freshness = async_track_time_interval(
                self.hass,
                self._async_recheck_freshness,
                timedelta(seconds=FRESHNESS_RECHECK_INTERVAL),
            )
        return self._unsub_freshness

    def _cancel_freshness_timer(self) -> None:
        unsub = self._unsub_freshness
        self._unsub_freshness = None
        if unsub is not None:
            unsub()

    @callback
    def _async_recheck_freshness(self, now: datetime | None = None) -> None:
        del now
        if self._shutdown:
            return
        self.async_update_listeners()

    def _cancel_token_refresh(self) -> None:
        unsub = self._unsub_token_refresh
        self._unsub_token_refresh = None
        if unsub is not None:
            unsub()

    def _schedule_token_refresh(self) -> None:
        """Reload the entry shortly before the IoT token expires."""
        self._cancel_token_refresh()
        if self._token_expires_ts is None or self._shutdown:
            return
        delay = max(0.0, self._token_expires_ts - time.time() - TOKEN_REFRESH_MARGIN)
        if delay <= 0:
            _LOGGER.info(
                "Cloud token for %s is expired or near expiry; renewing session",
                self.blid,
            )
            self._schedule_session_recovery(immediate=True)
            return
        self._unsub_token_refresh = async_call_later(
            self.hass, delay, self._handle_token_expiry
        )

    @callback
    def _handle_token_expiry(self, now: datetime) -> None:
        del now
        self._unsub_token_refresh = None
        if self._shutdown:
            return
        self._async_request_reload()

    def _cancel_recovery(self) -> None:
        unsub = self._unsub_recovery
        self._unsub_recovery = None
        self._recovery_attempts = 0
        if unsub is not None:
            unsub()

    def _schedule_session_recovery(self, *, immediate: bool = False) -> None:
        if self._shutdown or self._unsub_recovery is not None:
            return
        if immediate:
            delay = 0.0
        else:
            delay = min(
                RELOGIN_RETRY_SECONDS * (2**self._recovery_attempts),
                RELOGIN_RETRY_MAX_SECONDS,
            )
            self._recovery_attempts += 1
        self._unsub_recovery = async_call_later(
            self.hass, delay, self._handle_recovery_timer
        )

    @callback
    def _handle_recovery_timer(self, now: datetime) -> None:
        del now
        self._unsub_recovery = None
        if self._shutdown:
            return
        self.hass.async_create_task(
            self.async_renew_session(),
            f"roomba_v4 renew session {self.blid}",
        )

    def _async_request_reload(self) -> None:
        if self._shutdown:
            return
        _LOGGER.info("Reloading Roomba v4 entry to renew cloud session")
        self.hass.config_entries.async_schedule_reload(self.entry.entry_id)

    async def async_renew_session(self) -> None:
        """Re-login after an auth failure; start reauth or reload on success."""
        async with self._renewal_lock:
            if self._shutdown:
                return
            email = str(self.entry.data.get(CONF_EMAIL) or "")
            password = str(self.entry.data.get(CONF_PASSWORD) or "")
            try:
                robots, _iot_creds = await self.hass.async_add_executor_job(
                    cloud.fetch_robot_credentials, email, password
                )
            except (cloud.CloudError, OSError) as exc:
                if classify_cloud_error(exc) == "invalid_auth":
                    _LOGGER.warning(
                        "iRobot credentials rejected while renewing session for %s; "
                        "starting reauthentication",
                        self.blid,
                    )
                    self.entry.async_start_reauth(self.hass)
                    return
                _LOGGER.warning(
                    "Cloud session renewal failed for %s (%s); retrying",
                    self.blid,
                    type(exc).__name__,
                )
                self._schedule_session_recovery()
                return
            if find_robot(robots, self.blid) is None:
                _LOGGER.warning(
                    "Robot %s is missing from the account during session renewal; "
                    "starting reauthentication",
                    self.blid,
                )
                self.entry.async_start_reauth(self.hass)
                return
            self._async_request_reload()

    # -- REST map/room metadata (tolerant) ---------------------------------

    async def _async_fetch_rooms(self) -> None:
        if not self._rest_base_url or not self._cognito_credentials:
            return
        if "AccessKeyId" not in self._cognito_credentials:
            return
        try:
            payload = await self.hass.async_add_executor_job(self._fetch_p2maps_sync)
        except Exception as exc:
            _LOGGER.warning("Could not fetch p2maps: %s", type(exc).__name__)
            return
        map_id, rooms = parse_p2maps(payload)
        if map_id is not None:
            self.p2map_id = map_id
        self.rooms = rooms

    def _fetch_p2maps_sync(self) -> Any:
        client = RestClient(self._rest_base_url, self._cognito_credentials)
        return client.get(f"/v1/p2maps?robotId={self.blid}&visible=true")

    # -- state properties ---------------------------------------------------

    @property
    def cloud_connected(self) -> bool:
        client = self._client
        if client is None:
            return False
        connected = getattr(client, "connected", None)
        if isinstance(connected, bool):
            return connected
        return bool(getattr(client, "_connected", False))

    @property
    def last_state_at(self) -> float | None:
        """Wall-clock timestamp of the last real cloud push (for diagnostics)."""
        return self._last_state_wall_at

    @property
    def stale_after(self) -> float:
        return self._stale_after

    @property
    def is_stale(self) -> bool:
        if self.data is None or self.data.stale:
            return True
        if self._last_state_at is None:
            return True
        return (time.monotonic() - self._last_state_at) > self._stale_after

    @property
    def mission_number(self) -> int | None:
        client = self._client
        if client is None:
            return None
        try:
            docs = client.shadow_documents(self.blid)
        except Exception:
            return None
        if not isinstance(docs, dict):
            return None
        order = ["ro-currentstate", "ro-stats", "classic", *docs.keys()]
        seen: set[Any] = set()
        for key in order:
            if key in seen:
                continue
            seen.add(key)
            doc = docs.get(key)
            reported = getattr(doc, "reported", None)
            if not isinstance(reported, dict):
                continue
            cms = reported.get("cleanMissionStatus")
            sources = (cms, reported) if isinstance(cms, dict) else (reported,)
            for source in sources:
                value = source.get("nMssn")
                if isinstance(value, int) and not isinstance(value, bool):
                    return value
        return None

    def _command_p2map_id(self) -> str | None:
        if self.data is not None and self.data.map.pmap_id:
            return self.data.map.pmap_id
        return self.p2map_id

    # -- selections (stored until the next start) ---------------------------

    def set_cleaning_mode(self, option: str) -> None:
        if option not in CLEANING_MODE_TO_CODE:
            raise ValueError(f"Unknown cleaning mode: {option}")
        self.cleaning_mode = option
        self.async_update_listeners()

    def set_suction_level(self, option: str | int) -> None:
        try:
            level = int(option)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Unknown suction level: {option}") from exc
        if level not in SUCTION_LEVEL_VALUES:
            raise ValueError(f"Unknown suction level: {option}")
        self.suction_level = level
        self.async_update_listeners()

    @property
    def operating_mode_code(self) -> int:
        return CLEANING_MODE_TO_CODE.get(self.cleaning_mode, DEFAULT_OPERATING_MODE)

    # -- commands (validated RoutineCommand payloads) -----------------------

    async def _async_publish(self, command: str, **kwargs: Any) -> None:
        if self._client is None:
            raise HomeAssistantError("Cloud MQTT client is not attached")
        try:
            await self.hass.async_add_executor_job(
                partial(self._client.publish_command, self.blid, command, **kwargs)
            )
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            raise HomeAssistantError(
                f"Failed to send {command} command to Roomba: {exc}"
            ) from exc
        self.last_error = None

    def _is_paused(self) -> bool:
        data = self.data
        if data is None:
            return False
        activity = str(data.activity or "").strip().lower()
        if activity:
            return activity == "paused"
        mission = data.mission
        if mission is None:
            return False
        phase = str(mission.phase or "").strip().lower()
        cycle = str(mission.cycle or "").strip().lower()
        if phase in {"pause", "paused"}:
            return True
        return phase == "stop" and cycle in {"clean", "spot", "quick"}

    async def async_start_cleaning(self) -> None:
        if self._is_paused():
            await self._async_publish("resume", qos=1)
            return
        params = {
            "operatingMode": self.operating_mode_code,
            "suctionLevel": self.suction_level,
        }
        await self._async_publish(
            "start",
            params=params,
            p2map_id=self._command_p2map_id(),
            qos=1,
        )

    async def async_start_region(
        self, region_id: str, operating_mode: int | None = None
    ) -> None:
        mode = (
            self.operating_mode_code if operating_mode is None else int(operating_mode)
        )
        params = {"operatingMode": mode, "suctionLevel": self.suction_level}
        regions = [
            {
                "region_id": str(region_id),
                "type": "rid",
                "params": {"operatingMode": mode},
            }
        ]
        await self._async_publish(
            "start",
            params=params,
            regions=regions,
            p2map_id=self._command_p2map_id(),
            qos=1,
        )

    async def async_pause(self) -> None:
        await self._async_publish("pause", qos=1)

    async def async_stop(self) -> None:
        await self._async_publish("stop", qos=1)

    async def async_dock(self) -> None:
        await self._async_publish("dock", qos=1)

    async def async_find(self) -> None:
        await self._async_publish("find", qos=1)
