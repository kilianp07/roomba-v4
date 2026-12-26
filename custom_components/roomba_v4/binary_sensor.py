"""Binary sensor platform for Roomba v4."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import RoombaV4Coordinator
from .entity import RoombaV4Entity


async def async_setup_entry(
    hass: Any, entry: Any, async_add_entities: AddEntitiesCallback
) -> None:
    del hass
    coordinator: RoombaV4Coordinator = entry.runtime_data
    async_add_entities(
        [
            RoombaV4CloudConnectedBinarySensor(coordinator),
            RoombaV4StaleBinarySensor(coordinator),
            RoombaV4BinPresentBinarySensor(coordinator),
        ]
    )
    # The bin-full detector is optional per robot. Only create the entity when
    # the robot reports one, so robots that never report ``bin.full`` do not
    # get a permanently unavailable entity. When the state is not known yet at
    # setup, wait for the first usable state before deciding.
    data = coordinator.data
    if data is not None and data.available:
        if _bin_full_supported(coordinator):
            async_add_entities([RoombaV4BinFullBinarySensor(coordinator)])
        return

    listener_unsub: list[Any] = []

    @callback
    def _decide_once_state_known() -> None:
        current = coordinator.data
        if current is None or not current.available:
            return
        if _bin_full_supported(coordinator):
            async_add_entities([RoombaV4BinFullBinarySensor(coordinator)])
        if listener_unsub:
            listener_unsub.pop()()

    listener_unsub.append(coordinator.async_add_listener(_decide_once_state_known))
    entry.async_on_unload(listener_unsub[0])


def _bin_full_supported(coordinator: RoombaV4Coordinator) -> bool:
    data = coordinator.data
    if data is None or not data.available:
        return False
    return bool(data.robot.capabilities.bin_full_detect) or data.bin.full is not None


class RoombaV4CloudConnectedBinarySensor(RoombaV4Entity, BinarySensorEntity):
    _attr_translation_key = "cloud_connected"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: RoombaV4Coordinator) -> None:
        super().__init__(coordinator, "cloud_connected")

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self.coordinator.cloud_connected


class RoombaV4StaleBinarySensor(RoombaV4Entity, BinarySensorEntity):
    _attr_translation_key = "stale"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: RoombaV4Coordinator) -> None:
        super().__init__(coordinator, "stale")

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self.coordinator.is_stale


class RoombaV4BinFullBinarySensor(RoombaV4Entity, BinarySensorEntity):
    _attr_translation_key = "bin_full"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_icon = "mdi:delete-alert-outline"

    def __init__(self, coordinator: RoombaV4Coordinator) -> None:
        super().__init__(coordinator, "bin_full")

    @property
    def available(self) -> bool:
        data = self.coordinator.data
        return bool(
            super().available and data is not None and data.bin.full is not None
        )

    @property
    def is_on(self) -> bool | None:
        data = self.coordinator.data
        return None if data is None else data.bin.full


class RoombaV4BinPresentBinarySensor(RoombaV4Entity, BinarySensorEntity):
    _attr_translation_key = "bin_present"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:delete-outline"

    def __init__(self, coordinator: RoombaV4Coordinator) -> None:
        super().__init__(coordinator, "bin_present")

    @property
    def available(self) -> bool:
        data = self.coordinator.data
        return bool(
            super().available and data is not None and data.bin.present is not None
        )

    @property
    def is_on(self) -> bool | None:
        data = self.coordinator.data
        return None if data is None else data.bin.present
