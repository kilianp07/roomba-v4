"""Common entity base for Roomba v4."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOCUMENTATION_URL, DOMAIN, MANUFACTURER, MODEL_FALLBACK
from .coordinator import RoombaV4Coordinator


class RoombaV4Entity(CoordinatorEntity[RoombaV4Coordinator]):
    """Base entity bound to the coordinator and one robot device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: RoombaV4Coordinator, key: str) -> None:
        super().__init__(coordinator)
        self._key = key
        self._attr_unique_id = f"{DOMAIN}_{coordinator.blid}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.blid)},
            manufacturer=MANUFACTURER,
            model=coordinator.sku or MODEL_FALLBACK,
            name=coordinator.name,
            sw_version=coordinator.firmware or None,
            configuration_url=DOCUMENTATION_URL,
        )

    @property
    def available(self) -> bool:
        return bool(
            super().available
            and self.coordinator.cloud_connected
            and self.coordinator.data is not None
            and self.coordinator.data.available
        )
