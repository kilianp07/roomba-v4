"""Sensor platform for Roomba v4."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import PHASE_OPTIONS, PHASE_TO_STATE
from .coordinator import RoombaV4Coordinator
from .entity import RoombaV4Entity


def _mission_is_active(mission: Any) -> bool:
    """A mission is active when the robot reports a real cleaning cycle."""
    cycle = str(getattr(mission, "cycle", "") or "").strip().lower()
    return bool(cycle) and cycle not in {"none", "unknown"}


async def async_setup_entry(
    hass: Any, entry: Any, async_add_entities: AddEntitiesCallback
) -> None:
    del hass
    coordinator: RoombaV4Coordinator = entry.runtime_data
    async_add_entities(
        [
            RoombaV4BatterySensor(coordinator),
            RoombaV4PhaseSensor(coordinator),
            RoombaV4ErrorSensor(coordinator),
            RoombaV4MissionSensor(coordinator),
        ]
    )


class RoombaV4BatterySensor(RoombaV4Entity, SensorEntity):
    _attr_translation_key = "battery"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, coordinator: RoombaV4Coordinator) -> None:
        super().__init__(coordinator, "battery")

    @property
    def native_value(self) -> int | None:
        data = self.coordinator.data
        return None if data is None else data.battery.level_pct

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        if data is None:
            return {}
        return {
            "charging": data.battery.charging,
            "charge_minutes_remaining": data.battery.charge_minutes_remaining,
        }


class RoombaV4PhaseSensor(RoombaV4Entity, SensorEntity):
    _attr_translation_key = "phase"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = PHASE_OPTIONS

    def __init__(self, coordinator: RoombaV4Coordinator) -> None:
        super().__init__(coordinator, "phase")

    @property
    def native_value(self) -> str | None:
        data = self.coordinator.data
        if data is None or data.mission is None or not data.mission.phase:
            return None
        phase = data.mission.phase
        return PHASE_TO_STATE.get(phase, "unknown")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        if data is None or data.mission is None:
            return {}
        return {
            "cycle": data.mission.cycle,
            "raw_phase": data.mission.phase,
            "readiness": data.readiness.name,
            "not_ready": data.readiness.code,
        }


class RoombaV4ErrorSensor(RoombaV4Entity, SensorEntity):
    _attr_translation_key = "error"
    _attr_icon = "mdi:alert-circle-outline"

    def __init__(self, coordinator: RoombaV4Coordinator) -> None:
        super().__init__(coordinator, "error")

    @property
    def native_value(self) -> str | None:
        data = self.coordinator.data
        if data is None or data.error.code is None:
            return None
        return data.error.name or f"ERROR_{data.error.code}"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        if data is None:
            return {}
        return {
            "code": data.error.code,
            "category": data.error.category,
            "message": data.error.message,
            "active": data.error.active,
        }


class RoombaV4MissionSensor(RoombaV4Entity, SensorEntity):
    _attr_translation_key = "mission"
    _attr_icon = "mdi:map-marker-path"

    def __init__(self, coordinator: RoombaV4Coordinator) -> None:
        super().__init__(coordinator, "mission")

    @property
    def native_value(self) -> str | None:
        mission_number = self.coordinator.mission_number
        if mission_number is not None:
            return str(mission_number)
        data = self.coordinator.data
        if data is not None and data.mission is not None and data.mission.phase:
            return str(data.mission.phase)
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        if data is None or data.mission is None:
            return {"mission_number": self.coordinator.mission_number}
        mission = data.mission
        attributes: dict[str, Any] = {
            "mission_number": self.coordinator.mission_number,
            "phase": mission.phase,
            "cycle": mission.cycle,
            "elapsed_minutes": mission.elapsed_minutes,
        }
        if _mission_is_active(mission) and mission.area_cleaned_m2 is not None:
            attributes["area_cleaned_m2"] = mission.area_cleaned_m2
        return attributes
