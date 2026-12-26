"""Diagnostics support with secret redaction."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import DIAGNOSTIC_REDACT_KEYS, DOMAIN, VERSION


def _iso_timestamp(value: float | None) -> str | None:
    if value is None:
        return None
    return dt_util.utc_from_timestamp(value).isoformat()


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    del hass
    entry_block = {
        "title": entry.title,
        "data": async_redact_data(dict(entry.data), DIAGNOSTIC_REDACT_KEYS),
        "options": async_redact_data(dict(entry.options), DIAGNOSTIC_REDACT_KEYS),
    }
    diagnostics: dict[str, Any] = {
        "integration": {"domain": DOMAIN, "version": VERSION},
        "homeassistant": {"version": HA_VERSION},
        "entry_id": entry.entry_id,
        "entry": entry_block,
    }
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None:
        return diagnostics
    state = coordinator.data
    state_dict = state.to_dict() if state is not None else None
    diagnostics["coordinator"] = {
        "blid": coordinator.blid,
        "cloud_connected": coordinator.cloud_connected,
        # Live staleness, recomputed at request time...
        "stale": coordinator.is_stale,
        "stale_after_seconds": coordinator.stale_after,
        "last_state_at": coordinator.last_state_at,
        "last_update": _iso_timestamp(coordinator.last_state_at),
        # ...versus the snapshot carried by the last received state.
        "state_stale": state.stale if state is not None else None,
        "state_observed_at": state.observed_at if state is not None else None,
        "last_update_success": coordinator.last_update_success,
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
    }
    return diagnostics
