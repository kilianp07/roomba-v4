"""Roomba v4 Home Assistant integration: cloud-only, one entry per robot."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .const import (
    CONF_BLID,
    CONF_EMAIL,
    CONF_PASSWORD,
    PLATFORMS,
    classify_cloud_error,
    find_robot,
)
from .coordinator import RoombaV4Coordinator
from .lib import cloud
from .lib.cloud_mqtt import CloudMQTT

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry[RoombaV4Coordinator]
) -> bool:
    """Log in, connect MQTT, seed state and forward platforms."""
    blid = str(entry.data.get(CONF_BLID) or entry.unique_id or "").upper()
    try:
        robots, iot_creds = await hass.async_add_executor_job(
            cloud.fetch_robot_credentials,
            entry.data[CONF_EMAIL],
            entry.data[CONF_PASSWORD],
        )
    except (cloud.CloudError, OSError) as exc:
        if classify_cloud_error(exc) == "invalid_auth":
            raise ConfigEntryAuthFailed(
                "iRobot rejected the stored account credentials"
            ) from exc
        raise ConfigEntryNotReady(
            f"Could not reach the iRobot cloud ({type(exc).__name__})"
        ) from exc

    robot = find_robot(robots, blid)
    if robot is None:
        raise ConfigEntryAuthFailed(
            "The configured robot is no longer present on this iRobot account"
        )

    # One entry controls exactly one robot: pass a single-robot list and the
    # single selected robot record to the MQTT client/coordinator.
    coordinator = RoombaV4Coordinator(hass, entry, robot=robot, iot_creds=iot_creds)
    client = CloudMQTT(iot_creds, robots=[robot])
    coordinator.attach_client(client)
    try:
        await coordinator.async_start()
        unsub_freshness = coordinator.start_freshness_timer()
        entry.runtime_data = coordinator
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        entry.runtime_data = None
        await coordinator.async_shutdown()
        raise
    entry.async_on_unload(unsub_freshness)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: ConfigEntry[RoombaV4Coordinator]
) -> bool:
    """Unload platforms and cleanly stop the paho thread."""
    coordinator = getattr(entry, "runtime_data", None)
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded and coordinator is not None:
        await coordinator.async_shutdown()
        entry.runtime_data = None
    return unloaded
