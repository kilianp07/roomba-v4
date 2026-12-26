"""Diagnostics support with secret redaction."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DIAGNOSTIC_REDACT_KEYS


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    del hass
    entry_block = {
        "title": entry.title,
        "data": async_redact_data(dict(entry.data), DIAGNOSTIC_REDACT_KEYS),
        "options": async_redact_data(dict(entry.options), DIAGNOSTIC_REDACT_KEYS),
    }
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None:
        return {"entry": entry_block}
    state = coordinator.data
    state_dict = state.to_dict() if state is not None else None
    return {
        "entry": entry_block,
        "coordinator": {
            "blid": coordinator.blid,
            "cloud_connected": coordinator.cloud_connected,
            "stale": coordinator.is_stale,
            "last_state_at": coordinator.last_state_at,
            "cleaning_mode": coordinator.cleaning_mode,
            "suction_level": coordinator.suction_level,
            "p2map_id": coordinator.p2map_id,
            "rooms": coordinator.rooms,
            "last_error": coordinator.last_error,
            "state": (
                async_redact_data(state_dict, DIAGNOSTIC_REDACT_KEYS)
                if state_dict is not None
                else None
            ),
        },
    }
