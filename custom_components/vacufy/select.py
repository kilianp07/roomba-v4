"""Select platform for Roomba v4 (next-command parameters)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import CLEANING_MODE_OPTIONS, SUCTION_LEVEL_OPTIONS
from .coordinator import RoombaV4Coordinator
from .entity import RoombaV4Entity

_CLEANING_MODE_ERROR = (
    "Could not update the cleaning mode. "
    "Check the iRobot cloud connection and try again."
)
_SUCTION_LEVEL_ERROR = (
    "Could not update the suction level. "
    "Check the iRobot cloud connection and try again."
)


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


class RoombaV4CleaningModeSelect(RoombaV4Entity, SelectEntity, RestoreEntity):
    _attr_translation_key = "cleaning_mode"
    _attr_options = CLEANING_MODE_OPTIONS
    _attr_assumed_state = True
    _attr_icon = "mdi:robot-vacuum"

    def __init__(self, coordinator: RoombaV4Coordinator) -> None:
        super().__init__(coordinator, "cleaning_mode")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state in CLEANING_MODE_OPTIONS:
            self.coordinator.cleaning_mode = last_state.state
            self.async_write_ha_state()

    @property
    def current_option(self) -> str | None:
        return self.coordinator.cleaning_mode

    async def async_select_option(self, option: str) -> None:
        if not self.coordinator.cloud_connected:
            raise HomeAssistantError(_CLEANING_MODE_ERROR)
        try:
            self.coordinator.set_cleaning_mode(option)
        except Exception as exc:
            raise HomeAssistantError(_CLEANING_MODE_ERROR) from exc
        self.async_write_ha_state()


class RoombaV4SuctionLevelSelect(RoombaV4Entity, SelectEntity, RestoreEntity):
    _attr_translation_key = "suction_level"
    _attr_options = SUCTION_LEVEL_OPTIONS
    _attr_assumed_state = True
    _attr_icon = "mdi:fan"

    def __init__(self, coordinator: RoombaV4Coordinator) -> None:
        super().__init__(coordinator, "suction_level")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state in SUCTION_LEVEL_OPTIONS:
            self.coordinator.suction_level = int(last_state.state)
            self.async_write_ha_state()

    @property
    def current_option(self) -> str | None:
        return str(self.coordinator.suction_level)

    async def async_select_option(self, option: str) -> None:
        if not self.coordinator.cloud_connected:
            raise HomeAssistantError(_SUCTION_LEVEL_ERROR)
        try:
            self.coordinator.set_suction_level(option)
        except Exception as exc:
            raise HomeAssistantError(_SUCTION_LEVEL_ERROR) from exc
        self.async_write_ha_state()
