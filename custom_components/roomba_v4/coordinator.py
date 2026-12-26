"""Push coordinator for a single Roomba v4 robot."""

from __future__ import annotations

import asyncio
import logging
import time
from functools import partial
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    CLEANING_MODE_TO_CODE,
    CONF_BLID,
    CONF_FIRMWARE,
    CONF_HTTP_BASE_AUTH,
    CONF_NAME,
    CONF_SKU,
    CONNECT_TIMEOUT,
    DEFAULT_OPERATING_MODE,
    DEFAULT_SUCTION_LEVEL,
    DOMAIN,
    SEED_TIMEOUT,
    STALE_AFTER_SECONDS,
    SUCTION_LEVEL_VALUES,
)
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
        room_id = entry.get("room_id", entry.get("id", metadata.get("room_id")))
        if room_id is None:
            continue
        name = (
            metadata.get("name")
            or metadata.get("room_name")
            or metadata.get("roomName")
            or entry.get("name")
            or f"Room {room_id}"
        )
        rooms.append({"id": str(room_id), "name": str(name), "map_id": map_id or ""})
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
        self._stale_after = STALE_AFTER_SECONDS
        self._first_state = asyncio.Event()
        self._shutdown = False
        self.rooms: list[dict[str, str]] = []
        self.p2map_id: str | None = None
        self.cleaning_mode = "vacuum"
        self.suction_level = DEFAULT_SUCTION_LEVEL
        self.last_error: str | None = None

    # -- wiring -------------------------------------------------------------

    def attach_client(self, client: Any) -> None:
        self._client = client
        add_callback = getattr(client, "add_state_callback", None)
        if callable(add_callback):
            add_callback(self.on_state_from_client)

    def on_state_from_client(self, state: NormalizedRobotState) -> None:
        """Called from the paho network thread; hop back to the HA loop."""
        if self._shutdown:
            return
        try:
            self.hass.loop.call_soon_threadsafe(self._handle_state, state)
        except RuntimeError:  # event loop already closed during shutdown
            return

    def _handle_state(self, state: NormalizedRobotState | None) -> None:
        if self._shutdown or state is None:
            return
        state_blid = str(getattr(state.robot, "blid", "") or "").upper()
        if state_blid and state_blid != self.blid:
            return
        self._last_state_at = time.time()
        self._first_state.set()
        self.async_set_updated_data(state)

    # -- lifecycle ----------------------------------------------------------

    async def async_start(self) -> None:
        """Connect MQTT, seed initial state (bounded) and fetch room names."""
        if self._client is None:
            raise ConfigEntryNotReady("Cloud MQTT client is not attached")
        try:
            await self.hass.async_add_executor_job(self._client.connect)
            connected = await self.hass.async_add_executor_job(
                self._client.wait_connected, CONNECT_TIMEOUT
            )
        except Exception as exc:
            raise ConfigEntryNotReady(
                f"Could not connect to iRobot cloud MQTT ({type(exc).__name__})"
            ) from exc
        if not connected:
            raise ConfigEntryNotReady("Timed out connecting to iRobot cloud MQTT")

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
            self._handle_state(placeholder)

        await self._async_fetch_rooms()

    async def async_shutdown(self) -> None:
        """Remove callbacks and disconnect the paho network thread cleanly."""
        if self._shutdown:
            return
        self._shutdown = True
        client = self._client
        if client is not None:
            remove_callback = getattr(client, "remove_state_callback", None)
            if callable(remove_callback):
                try:
                    remove_callback(self.on_state_from_client)
                except Exception as exc:  # pragma: no cover - defensive
                    _LOGGER.debug("Callback removal failed: %s", type(exc).__name__)
            try:
                await self.hass.async_add_executor_job(client.disconnect)
            except Exception as exc:  # pragma: no cover - defensive
                _LOGGER.warning("Cloud MQTT disconnect failed: %s", type(exc).__name__)
        await super().async_shutdown()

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
        return bool(
            self._client is not None and getattr(self._client, "_connected", False)
        )

    @property
    def last_state_at(self) -> float | None:
        return self._last_state_at

    @property
    def stale_after(self) -> float:
        return self._stale_after

    @property
    def is_stale(self) -> bool:
        if self.data is None or self.data.stale:
            return True
        if self._last_state_at is None:
            return True
        return (time.time() - self._last_state_at) > self._stale_after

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
            value = reported.get("nMssn")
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

    async def async_start_cleaning(self) -> None:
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
