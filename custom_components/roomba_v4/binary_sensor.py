"""Binary sensor platform for Roomba v4."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import RoombaV4Coordinator
from .entity import RoombaV4Entity


async def async_setup_entry(
    hass: Any, entry: Any, async_add_entities: AddEntitiesCallback
) -> None:
    del hass
    coordinator: RoombaV4Coordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = [
        RoombaV4CloudConnectedBinarySensor(coordinator),
        RoombaV4StaleBinarySensor(coordinator),
        RoombaV4BinPresentBinarySensor(coordinator),
    ]
    # The bin-full detector is optional per robot. Only create the entity when
    # the robot reports it, or when its state is still unknown at setup (seed
    # timeout) so a later push can expose it. This avoids a permanently
    # unavailable entity on robots that never report ``bin.full``.
    if _bin_full_supported(coordinator):
        entities.append(RoombaV4BinFullBinarySensor(coordinator))
    async_add_entities(entities)


def _bin_full_supported(coordinator: RoombaV4Coordinator) -> bool:
    data = coordinator.data
    if data is None or not data.available:
        return True
    return bool(data.robot.capabilities.bin_full_detect) or data.bin.full is not None


class RoombaV4CloudConnectedBinarySensor(RoombaV4Entity, BinarySensorEntity):
    _attr_translation_key = "cloud_connected"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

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
