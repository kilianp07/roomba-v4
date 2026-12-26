"""Vacuum platform for Roomba v4."""

from __future__ import annotations

import unicodedata
from typing import Any

import voluptuous as vol
from homeassistant.components.vacuum import (
    StateVacuumEntity,
    VacuumActivity,
    VacuumEntityFeature,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform

from .coordinator import RoombaV4Coordinator
from .entity import RoombaV4Entity

SERVICE_CLEAN_ROOM = "clean_room"


async def async_setup_entry(hass: Any, entry: Any, async_add_entities: Any) -> None:
    del hass
    coordinator: RoombaV4Coordinator = entry.runtime_data
    async_add_entities([RoombaV4Vacuum(coordinator)])
    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_CLEAN_ROOM,
        {vol.Required("room"): cv.string},
        "async_clean_room",
    )


class RoombaV4Vacuum(RoombaV4Entity, StateVacuumEntity):
    """Single vacuum entity mirroring cloud shadow state."""

    _attr_name = None
    _attr_supported_features = (
        VacuumEntityFeature.START
        | VacuumEntityFeature.PAUSE
        | VacuumEntityFeature.STOP
        | VacuumEntityFeature.RETURN_HOME
        | VacuumEntityFeature.LOCATE
    )

    def __init__(self, coordinator: RoombaV4Coordinator) -> None:
        super().__init__(coordinator, "vacuum")

    @property
    def activity(self) -> VacuumActivity | None:
        data = self.coordinator.data
        if data is None or not data.activity:
            return None
        try:
            return VacuumActivity(data.activity)
        except ValueError:
            return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        if data is None:
            return {}
        return {
            "rooms": [room["name"] for room in self.coordinator.rooms],
            "last_state_at": self.coordinator.last_state_at,
        }

    async def async_start(self) -> None:
        await self.coordinator.async_start_cleaning()

    async def async_pause(self) -> None:
        await self.coordinator.async_pause()

    async def async_stop(self, **kwargs: Any) -> None:
        del kwargs
        await self.coordinator.async_stop()

    async def async_return_to_base(self, **kwargs: Any) -> None:
        del kwargs
        await self.coordinator.async_dock()

    async def async_locate(self, **kwargs: Any) -> None:
        del kwargs
        await self.coordinator.async_find()

    async def async_clean_room(self, room: str) -> None:
        wanted = room.strip()
        if not wanted:
            raise HomeAssistantError("Room name or id must not be empty")
        rooms = [
            item for item in self.coordinator.rooms if str(item.get("id") or "").strip()
        ]
        match = self._find_room(rooms, room, wanted)
        await self.coordinator.async_start_region(match["id"])

    @staticmethod
    def _find_room(
        rooms: list[dict[str, str]], raw: str, wanted: str
    ) -> dict[str, str]:
        id_matches = [item for item in rooms if item["id"] == wanted]
        if len(id_matches) == 1:
            return id_matches[0]
        if len(id_matches) > 1:
            ids = ", ".join(item["id"] for item in id_matches)
            raise HomeAssistantError(
                f"Ambiguous room id {raw!r}; matching room ids: {ids}"
            )
        normalized = _normalize_room_name(wanted)
        name_matches = [
            item for item in rooms if _normalize_room_name(item["name"]) == normalized
        ]
        if len(name_matches) == 1:
            return name_matches[0]
        if len(name_matches) > 1:
            labels = ", ".join(
                f"{item['name']} (id {item['id']})" for item in name_matches
            )
            raise HomeAssistantError(
                f"Ambiguous room {raw!r}; matching rooms: {labels}"
            )
        names = ", ".join(item["name"] for item in rooms)
        raise HomeAssistantError(
            f"Unknown room {raw!r}. Known rooms: {names or 'none'}"
        )


def _normalize_room_name(value: str) -> str:
    return unicodedata.normalize("NFC", value.strip()).casefold()
