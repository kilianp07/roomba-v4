"""Vacuum platform for Roomba v4."""

from __future__ import annotations

from typing import Any

from homeassistant.components.vacuum import (
    StateVacuumEntity,
    VacuumActivity,
    VacuumEntityFeature,
)

from .coordinator import RoombaV4Coordinator
from .entity import RoombaV4Entity


async def async_setup_entry(hass: Any, entry: Any, async_add_entities: Any) -> None:
    del hass
    coordinator: RoombaV4Coordinator = entry.runtime_data
    async_add_entities([RoombaV4Vacuum(coordinator)])


class RoombaV4Vacuum(RoombaV4Entity, StateVacuumEntity):
    """Single vacuum entity mirroring cloud shadow state."""

    _attr_name = None
    _attr_supported_features = (
        VacuumEntityFeature.START
        | VacuumEntityFeature.PAUSE
        | VacuumEntityFeature.STOP
        | VacuumEntityFeature.RETURN_HOME
        | VacuumEntityFeature.BATTERY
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
    def battery_level(self) -> int | None:
        data = self.coordinator.data
        return None if data is None else data.battery.level_pct

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        if data is None:
            return {}
        mission = data.mission
        return {
            "phase": mission.phase if mission else None,
            "cycle": mission.cycle if mission else None,
            "error_code": data.error.code,
            "cloud_connected": self.coordinator.cloud_connected,
            "last_state_at": self.coordinator.last_state_at,
            "cleaning_mode": self.coordinator.cleaning_mode,
            "suction_level": self.coordinator.suction_level,
            "rooms": [room["name"] for room in self.coordinator.rooms],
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
