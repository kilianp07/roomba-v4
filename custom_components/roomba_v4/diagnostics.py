"""Diagnostics support with secret redaction."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import DIAGNOSTIC_REDACT_KEYS, DOMAIN, VERSION

# Identifiers tied to the robot identity / maps must not leak in diagnostics
# either, including composite ids that embed the BLID as a prefix.
_IDENTIFIER_REDACT_KEYS = frozenset(
    {*DIAGNOSTIC_REDACT_KEYS, "blid", "p2map_id", "map_id", "pmap_id"}
)
_REDACTED = "**REDACTED**"


def _iso_timestamp(value: float | None) -> str | None:
    if value is None:
        return None
    return dt_util.utc_from_timestamp(value).isoformat()


def _scrub_blid(value: Any, pattern: re.Pattern[str] | None) -> Any:
    if pattern is None:
        return value
    if isinstance(value, str):
        return pattern.sub(_REDACTED, value)
    if isinstance(value, dict):
        return {
            _scrub_blid(key, pattern): _scrub_blid(item, pattern)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_scrub_blid(item, pattern) for item in value]
    return value


def _sanitize(value: Any, blid: str) -> Any:
    redacted = async_redact_data(value, _IDENTIFIER_REDACT_KEYS)
    pattern = re.compile(re.escape(blid), re.IGNORECASE) if blid else None
    return _scrub_blid(redacted, pattern)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    del hass
    coordinator = getattr(entry, "runtime_data", None)
    raw_blid = str(
        getattr(coordinator, "blid", None)
        or entry.data.get("blid")
        or getattr(entry, "unique_id", None)
        or ""
    )
    entry_block = {
        "title": _sanitize(entry.title, raw_blid),
        "data": _sanitize(dict(entry.data), raw_blid),
        "options": _sanitize(dict(entry.options), raw_blid),
    }
    diagnostics: dict[str, Any] = {
        "integration": {"domain": DOMAIN, "version": VERSION},
        "homeassistant": {"version": HA_VERSION},
        "entry_id": entry.entry_id,
        "entry": entry_block,
    }
    if coordinator is None:
        return diagnostics
    state = coordinator.data
    state_dict = state.to_dict() if state is not None else None
    diagnostics["coordinator"] = _sanitize(
        {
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
            "state": state_dict,
        },
        raw_blid,
    )
    return diagnostics
