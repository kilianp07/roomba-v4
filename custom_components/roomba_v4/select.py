"""Select platform for Roomba v4 (next-command parameters)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CLEANING_MODE_OPTIONS, SUCTION_LEVEL_OPTIONS
from .coordinator import RoombaV4Coordinator
from .entity import RoombaV4Entity


async def async_setup_entry(
    hass: Any, entry: Any, async_add_entities: AddEntitiesCallback
) -> None:
    del hass
    coordinator: RoombaV4Coordinator = entry.runtime_data
    async_add_entities(
        [
            RoombaV4CleaningModeSelect(coordinator),
            RoombaV4SuctionLevelSelect(coordinator),
        ]
    )


class RoombaV4CleaningModeSelect(RoombaV4Entity, SelectEntity):
    _attr_translation_key = "cleaning_mode"
    _attr_options = CLEANING_MODE_OPTIONS
    _attr_assumed_state = True

    def __init__(self, coordinator: RoombaV4Coordinator) -> None:
        super().__init__(coordinator, "cleaning_mode")

    @property
    def current_option(self) -> str | None:
        return self.coordinator.cleaning_mode

    async def async_select_option(self, option: str) -> None:
        self.coordinator.set_cleaning_mode(option)


class RoombaV4SuctionLevelSelect(RoombaV4Entity, SelectEntity):
    _attr_translation_key = "suction_level"
    _attr_options = SUCTION_LEVEL_OPTIONS
    _attr_assumed_state = True

    def __init__(self, coordinator: RoombaV4Coordinator) -> None:
        super().__init__(coordinator, "suction_level")

    @property
    def current_option(self) -> str | None:
        return str(self.coordinator.suction_level)

    async def async_select_option(self, option: str) -> None:
        self.coordinator.set_suction_level(option)
