"""Robust typed cloud MQTT state client for iRobot / AWS IoT Core shadows.

The client connects to the iRobot cloud MQTT broker over WSS (paho's
``websockets`` transport) using the custom authorizer credentials returned by
:func:`roomba_v4.cloud.get_iot_credentials`, subscribes to the named device
shadows at CONNECT time (and on every reconnect), and normalises shadow
documents into typed :class:`NormalizedRobotState` objects.

Named shadows used on Prime / Combo Max hardware:

* ``ro-currentstate`` – battery, mission status, bin, dock, maps (runtime)
* ``ro-stats`` – blackbox lifetime counters
* ``ro-configinfo`` – hardware / battery info
* ``ro-services`` – service / feature flags

The classic unnamed shadow is also watched for capability/config keys.

Shadow semantics implemented per the protocol/state-model reports:

* ``get/accepted`` replaces the cached ``state.reported`` for that shadow.
* ``update/accepted`` key-level merges ``state.reported`` into the cache.
* ``update/delta`` is recorded as pending desired state and never mutates
  ``state.reported``.
* Documents older than the last applied version for that shadow are
  discarded; a ``get/accepted`` with the same version is still applied so a
  complete snapshot can replace a partial ``update/accepted``.
* Runtime availability is true only when at least one runtime key is present;
  a config-only shadow never produces an invented ``idle`` state.

Secret values (tokens, signatures, passwords, etc.) are never printed.
"""

from __future__ import annotations

import inspect
import json
import logging
import re
import ssl
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime, timezone
from types import TracebackType
from typing import Any
from urllib.parse import urlsplit

import paho.mqtt.client as mqtt

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1

#: Named shadows that carry robot state on Prime / v4 hardware.
DEFAULT_SHADOW_NAMES: tuple[str, ...] = (
    "ro-currentstate",
    "ro-stats",
    "ro-configinfo",
    "ro-services",
)
NAMED_SHADOWS = DEFAULT_SHADOW_NAMES

# Runtime keys whose presence makes runtime state available.
RUNTIME_KEYS: tuple[str, ...] = ("cleanMissionStatus", "bin", "dock", "pose")

DEFAULT_STALE_AFTER = 300.0
DEFAULT_KEEPALIVE = 20
DEFAULT_BACKOFF_BASE = 1.0
DEFAULT_BACKOFF_MAX = 120.0

# ---------------------------------------------------------------------------
# Shadow topic helpers
# ---------------------------------------------------------------------------

_SHADOW_TOPIC_RE = re.compile(
    r"^\$aws/things/(?P<blid>[^/]+)/shadow(?:/name/(?P<name>[^/]+))?/"
    r"(?P<kind>get|update)/(?P<result>accepted|rejected|delta)$"
)


def shadow_topic(blid: str, shadow_name: str | None = None, suffix: str = "get") -> str:
    """Build a device-shadow topic for *blid*.

    ``shadow_name=None`` selects the classic unnamed shadow.  *suffix* is the
    part after the shadow base, e.g. ``"get"``, ``"get/accepted"``,
    ``"update/accepted"`` or ``"update/delta"``.
    """

    base = f"$aws/things/{str(blid).upper()}/shadow"
    if shadow_name:
        base += f"/name/{shadow_name}"
    return f"{base}/{suffix.lstrip('/')}"


def shadow_subscription_topics(
    blid: str,
    shadow_names: Sequence[str] = DEFAULT_SHADOW_NAMES,
    include_classic: bool = True,
) -> list[str]:
    """Return the subscription topics used by the state client for *blid*.

    Only specific single-level shadow topics are used — no multi-level ``#``
    wildcards (the IoT policy rejects those by dropping the connection).
    """

    shadows: list[str | None] = []
    if include_classic:
        shadows.append(None)
    shadows.extend(shadow_names)

    topics: list[str] = []
    seen: set[str] = set()
    for name in shadows:
        for suffix in (
            "get/accepted",
            "get/rejected",
            "update/accepted",
            "update/rejected",
            "update/delta",
        ):
            topic = shadow_topic(blid, name, suffix)
            if topic not in seen:
                seen.add(topic)
                topics.append(topic)
    return topics


def cmd_topic(blid: str, irbt_topics: str) -> str:
    """Build the command topic ``{irbtTopics}/things/{BLID}/cmd``."""

    if not irbt_topics:
        raise ValueError("irbtTopics prefix is required to build a command topic")
    return f"{irbt_topics.rstrip('/')}/things/{str(blid).upper()}/cmd"


# ---------------------------------------------------------------------------
# Sanitisation helpers (never print secret values)
# ---------------------------------------------------------------------------

_SECRET_KEY_RE = re.compile(
    r"(token|password|passwd|secret|signature|authoriz|credential|auth|"
    r"cookie|session|accesskey|private|hash)",
    re.IGNORECASE,
)


def _redact_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: (
                "<redacted>" if _SECRET_KEY_RE.search(str(key)) else _redact_value(val)
            )
            for key, val in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact_value(item) for item in value]
    return value


def _scrub_text(text: str, secrets: Iterable[str] = ()) -> str:
    for secret in secrets:
        if secret and isinstance(secret, str):
            text = text.replace(secret, "<redacted>")
    return text


# ---------------------------------------------------------------------------
# Typed normalized state model
# ---------------------------------------------------------------------------


def _plain(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: _plain(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, dict):
        return {key: _plain(val) for key, val in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


class _Serializable:
    def to_dict(self) -> dict[str, Any]:
        """Return a plain JSON-serialisable dictionary."""

        return _plain(self)

    as_dict = to_dict

    def to_json(self, **kwargs: Any) -> str:
        return json.dumps(self.to_dict(), **kwargs)


@dataclass
class Capabilities(_Serializable):
    bin_full_detect: bool = False
    mopping: bool = False
    wetness_levels: int = 0
    persistent_maps: bool = False
    pose: bool = False
    perspective_3d_map: bool = False
    timeline: bool = False


@dataclass
class RobotIdentity(_Serializable):
    blid: str
    name: str | None = None
    sku: str | None = None
    software_version: str | None = None
    capabilities: Capabilities = field(default_factory=Capabilities)


@dataclass
class MissionState(_Serializable):
    cycle: str | None = None
    phase: str | None = None
    elapsed_minutes: int | None = None
    recharge_minutes: int | None = None
    expires_in_minutes: int | None = None
    area_cleaned_sqft: int | None = None
    area_cleaned_m2: float | None = None


@dataclass
class BatteryState(_Serializable):
    level_pct: int | None = None
    charging: bool | None = None
    charge_minutes_remaining: int | None = None


@dataclass
class BinState(_Serializable):
    present: bool | None = None
    full: bool | None = None


@dataclass
class TankState(_Serializable):
    status: str = "unknown"
    level_pct: int | None = None


@dataclass
class MopState(_Serializable):
    supported: bool = False
    wetness_level: int | None = None
    wetness_name: str | None = None
    pad_status: str = "unknown"
    clean_tank: TankState = field(default_factory=TankState)
    waste_tank: TankState = field(default_factory=TankState)


@dataclass
class ErrorState(_Serializable):
    code: int | None = None
    name: str | None = None
    active: bool | None = None
    category: str | None = None
    message: str | None = None


@dataclass
class ReadinessState(_Serializable):
    code: int | None = None
    name: str | None = None
    ready: bool | None = None


@dataclass
class PositionState(_Serializable):
    x_mm: float | int
    y_mm: float | int
    heading_deg: float | int | None = None
    frame: str = "map"


@dataclass
class MapState(_Serializable):
    pmap_id: str | None = None
    pmap_version: int | None = None
    current_room: dict[str, Any] | None = None
    target_region_ids: list[str] | None = None


@dataclass
class NormalizedRobotState(_Serializable):
    schema_version: int
    observed_at: str
    source: str
    available: bool
    stale: bool
    robot: RobotIdentity
    activity: str | None
    mission: MissionState | None
    battery: BatteryState
    bin: BinState
    mop: MopState
    error: ErrorState
    readiness: ReadinessState
    position: PositionState | None
    map: MapState


@dataclass
class ShadowDocument(_Serializable):
    """Cached state for one named (or classic) shadow document."""

    name: str | None
    reported: dict[str, Any] = field(default_factory=dict)
    desired: dict[str, Any] = field(default_factory=dict)
    metadata_reported: dict[str, Any] = field(default_factory=dict)
    version: int | None = None
    timestamp: float | int | None = None


# ---------------------------------------------------------------------------
# Error and readiness catalogues (per the state-model report)
# ---------------------------------------------------------------------------

# code -> (name, category, message)
ERROR_CATALOG: dict[int, tuple[str, str, str]] = {
    0: ("NO_ERROR", "none", "No error"),
    1: ("ROBOT_STUCK", "motion", "Robot is stuck"),
    2: ("CLEAR_DEBRIS_EXTRACTOR", "hardware", "Debris in extractor"),
    3: ("ROBOT_STUCK", "motion", "Robot stuck (variant)"),
    4: ("LEFT_WHEEL_STUCK", "wheels", "Left wheel stuck"),
    5: ("RIGHT_WHEEL_STUCK", "wheels", "Right wheel stuck"),
    6: ("ROBOT_ON_CLIFF", "sensors", "Cliff detected"),
    7: ("LEFT_WHEEL_ERROR", "wheels", "Left wheel error"),
    8: ("BIN_ERROR", "bin", "Bin error"),
    9: ("BUMPER_TROUBLE", "sensors", "Bumper issue"),
    10: ("RIGHT_WHEEL_TROUBLE", "wheels", "Right wheel issue"),
    14: ("BIN_MISSING", "bin", "Bin not installed"),
    15: ("MISC_ERROR", "misc", "Miscellaneous error"),
    16: ("MOTION_CALIBRATION", "navigation", "Motion calibration needed"),
    17: ("COULD_NOT_FINISH", "mission", "Could not finish cleaning"),
    18: ("DOCKING_TROUBLE", "dock", "Docking trouble"),
    19: ("UNDOCKING_FAILED", "dock", "Undocking failed"),
    29: ("SOFTWARE_UPDATE_NEEDED", "software", "Software update required"),
    31: ("BUMPER_COMMS", "sensors", "Bumper comms issue"),
    32: ("SMART_MAP_PROBLEM", "map", "Smart map problem"),
    35: ("UNRECOGNIZED_PAD", "mop", "Unrecognized cleaning pad"),
    36: ("BIN_FULL", "bin", "Bin full"),
    37: ("TANK_REFILL", "mop", "Tank needs refilling"),
    40: ("NAVIGATION_PROBLEM", "navigation", "Navigation problem"),
    41: ("TIMED_OUT", "mission", "Mission timed out"),
    44: ("PUMP_ISSUE", "mop", "Pump issue"),
    45: ("LID_OPEN", "mop", "Lid open"),
    46: ("LOW_BATTERY", "battery", "Low battery"),
    65: ("HARDWARE_PROBLEM", "hardware", "Hardware problem"),
    68: ("CAMERA_FAILURE", "hardware", "Camera hardware failure"),
    73: ("PAD_TYPE_ERROR", "mop", "Pad type error"),
    74: ("MAX_SQFT_REACHED", "mission", "Max area reached"),
}

READINESS_CATALOG: dict[int, str] = {
    0: "Ready",
    1: "Cliff",
    2: "WheelDropBoth",
    3: "WheelDropLeft",
    4: "WheelDropRight",
    6: "BrushStall",
    7: "NoBin",
    12: "InsufficientCharge",
    13: "BinFull",
    16: "ChargingSleep",
    17: "InvalidPad",
}

WETNESS_NAMES: dict[int, str] = {1: "eco", 2: "normal", 3: "max"}

# Dock state codes -> (field, value)
_DOCK_TANK_CODES: dict[int, tuple[str, str]] = {
    401: ("clean_tank", "ok"),
    404: ("clean_tank", "ok"),
    405: ("clean_tank", "low"),
    450: ("clean_tank", "missing"),
    650: ("clean_tank", "missing"),
    451: ("clean_tank", "low"),
    651: ("clean_tank", "low"),
    454: ("clean_tank", "clogged"),
    455: ("clean_tank", "pump_fault"),
    653: ("waste_tank", "missing"),
    654: ("waste_tank", "full"),
}

_PAD_OK_CODES = frozenset({601, 602, 603, 701, 702, 703})

_ERROR_TANK_FALLBACKS: dict[int, tuple[str, str]] = {
    37: ("clean_tank", "low"),
    44: ("clean_tank", "pump_fault"),
}

_ERROR_PAD_FALLBACKS: dict[int, str] = {
    35: "unrecognized",
    73: "invalid_type",
}


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def _as_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _as_number(value: Any) -> int | float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    return None


def _as_str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _as_nonneg_int(value: Any) -> int | None:
    parsed = _as_int(value)
    if parsed is None or parsed < 0:
        return None
    return parsed


def _gt_zero(value: Any) -> bool:
    number = _as_number(value)
    return number is not None and number > 0


def _non_empty(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, (dict, list, tuple, str, bytes)):
        return len(value) > 0
    return bool(value)


def _resolve_datetime(value: Any) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, timezone.utc)
    if isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            return _resolve_datetime(datetime.fromisoformat(text))
        except ValueError:
            try:
                return _resolve_datetime(float(text))
            except ValueError:
                return datetime.now(timezone.utc)
    return datetime.now(timezone.utc)


def _collect_map_entries(reported: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect usable map entries from the ``pmaps`` / ``p2maps`` shadows."""
    entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for key in ("pmaps", "p2maps"):
        raw = reported.get(key)
        if not isinstance(raw, list):
            continue
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            entry_id = _as_str(entry.get("pmap_id")) or _as_str(entry.get("p2map_id"))
            if entry_id is None or entry_id in seen_ids:
                continue
            seen_ids.add(entry_id)
            entries.append(entry)
    return entries


def _extract_pmap_id(
    reported: dict[str, Any],
    command_name: str | None,
    params: dict[str, Any],
    map_entries: list[dict[str, Any]],
) -> str | None:
    """Resolve the active map id from the shadow or the last start command."""
    pmap_id = _as_str(reported.get("pmap_id")) or _as_str(reported.get("p2map_id"))
    if pmap_id is None and command_name == "start":
        cmd_pmap = _as_str(params.get("pmap_id")) or _as_str(params.get("p2map_id"))
        if cmd_pmap:
            pmap_id = cmd_pmap
    if pmap_id is None and len(map_entries) == 1:
        entry = map_entries[0]
        pmap_id = _as_str(entry.get("pmap_id")) or _as_str(entry.get("p2map_id"))
    return pmap_id


def _extract_shadow_parts(shadow: Any) -> tuple[dict[str, Any], dict[str, Any], Any]:
    """Return ``(reported, metadata_reported, timestamp)`` from a payload."""

    doc = shadow
    if isinstance(doc, (bytes, bytearray)):
        try:
            doc = json.loads(bytes(doc).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            doc = {}
    elif isinstance(doc, str):
        try:
            doc = json.loads(doc)
        except json.JSONDecodeError:
            doc = {}
    if isinstance(doc, str):
        try:
            doc = json.loads(doc)
        except json.JSONDecodeError:
            doc = {}
    if not isinstance(doc, dict):
        return {}, {}, None

    state = doc.get("state")
    if isinstance(state, dict):
        reported_raw = state.get("reported")
        reported = dict(reported_raw) if isinstance(reported_raw, dict) else {}
    elif isinstance(doc.get("reported"), dict):
        reported = dict(doc["reported"])
    elif any(
        key in doc
        for key in (
            "cleanMissionStatus",
            "cap",
            "digiCap",
            "bin",
            "dock",
            "pose",
            "pmaps",
            "sku",
        )
    ):
        # Tolerate a bare reported-state object.
        reported = dict(doc)
    else:
        reported = {}

    metadata = doc.get("metadata")
    meta_reported: dict[str, Any] = {}
    if isinstance(metadata, dict) and isinstance(metadata.get("reported"), dict):
        meta_reported = {
            key: dict(val) if isinstance(val, dict) else val
            for key, val in metadata["reported"].items()
        }
    timestamp = doc.get("timestamp")
    return reported, meta_reported, timestamp


def _source_timestamp(
    reported: dict[str, Any],
    meta_reported: dict[str, Any],
    shadow_timestamp: Any,
    observed_dt: datetime,
) -> float:
    timestamps: list[float] = []
    for key in RUNTIME_KEYS:
        if key not in reported:
            continue
        entry = meta_reported.get(key)
        if isinstance(entry, dict):
            ts = _as_number(entry.get("timestamp"))
            if ts is not None:
                timestamps.append(float(ts))
    if timestamps:
        return max(timestamps)
    ts = _as_number(shadow_timestamp)
    if ts is not None:
        return float(ts)
    return observed_dt.timestamp()


def parse_shadow(
    shadow: Any,
    blid: str = "",
    last_command: dict[str, Any] | None = None,
    *,
    observed_at: Any = None,
    clock: Callable[[], Any] | None = None,
    stale_after: float = DEFAULT_STALE_AFTER,
    source: str = "cloud_shadow",
    shadow_name: str | None = None,
    robot_info: dict[str, Any] | None = None,
    robot_name: str | None = None,
) -> NormalizedRobotState:
    """Normalise an AWS IoT shadow document into a typed robot state.

    *last_command* is the adapter's cached last outbound command (or the
    shadow's ``lastCommand`` fallback).  All per-field precedence follows the
    state-model report.
    """

    del shadow_name  # Accepted for API symmetry; state is derived from content.
    observed_value = observed_at
    if observed_value is None and clock is not None:
        observed_value = clock()
    observed_dt = _resolve_datetime(observed_value)
    observed_epoch = observed_dt.timestamp()

    reported, meta_reported, shadow_timestamp = _extract_shadow_parts(shadow)
    info = robot_info if isinstance(robot_info, dict) else {}

    blid_value = str(blid or info.get("blid") or "").upper()
    if last_command is None and isinstance(reported.get("lastCommand"), dict):
        last_command = reported["lastCommand"]
    command = last_command if isinstance(last_command, dict) else None
    command_name = _as_str(command.get("command")) if command else None
    if command_name is not None:
        command_name = command_name.lower()
    params = (
        command.get("params")
        if command and isinstance(command.get("params"), dict)
        else {}
    )

    cap = reported.get("cap") if isinstance(reported.get("cap"), dict) else {}
    digi_cap = (
        reported.get("digiCap") if isinstance(reported.get("digiCap"), dict) else {}
    )

    map_entries = _collect_map_entries(reported)
    pmap_id = _extract_pmap_id(reported, command_name, params, map_entries)

    # -- identity and capabilities -----------------------------------------
    name = (
        _as_str(reported.get("name"))
        or _as_str(robot_name)
        or _as_str(info.get("name"))
    )
    sku = (
        _as_str(reported.get("sku"))
        or _as_str(info.get("sku"))
        or _as_str(reported.get("soldAsSku"))
    )
    software_version = (
        _as_str(reported.get("softwareVer"))
        or _as_str(reported.get("software_version"))
        or _as_str(info.get("softwareVer"))
        or _as_str(info.get("software_version"))
    )

    raw_wetness_levels = _as_int(cap.get("ppWetLvl"))
    if raw_wetness_levels is None:
        wetness_levels = 0
    else:
        wetness_levels = max(0, min(3, raw_wetness_levels))

    mopping = _gt_zero(cap.get("scrub")) or _gt_zero(cap.get("ppWetLvl"))
    # V4/Prime map capability comes from p2map presence, not the legacy
    # cap.pmaps flag (which stays unset/zero on these firmware builds).
    persistent_maps = bool(pmap_id) or bool(map_entries) or _gt_zero(cap.get("p2maps"))
    capabilities = Capabilities(
        bin_full_detect=_gt_zero(cap.get("binFullDetect")),
        mopping=mopping,
        wetness_levels=wetness_levels,
        persistent_maps=persistent_maps,
        pose=_gt_zero(cap.get("pose")),
        perspective_3d_map=_gt_zero(digi_cap.get("perspective3DMap")),
        timeline=_gt_zero(digi_cap.get("timeline")),
    )
    robot = RobotIdentity(
        blid=blid_value,
        name=name,
        sku=sku,
        software_version=software_version,
        capabilities=capabilities,
    )

    # -- availability and staleness ----------------------------------------
    available = any(
        key in reported and _non_empty(reported.get(key)) for key in RUNTIME_KEYS
    )
    source_ts = _source_timestamp(
        reported, meta_reported, shadow_timestamp, observed_dt
    )
    stale = (not available) or ((observed_epoch - source_ts) > stale_after)

    cms_raw = reported.get("cleanMissionStatus")
    cms = cms_raw if isinstance(cms_raw, dict) and available else {}

    error_code = _as_nonneg_int(cms.get("error")) if available else None
    readiness_code = _as_nonneg_int(cms.get("notReady")) if available else None
    phase = _as_str(cms.get("phase"))
    cycle = _as_str(cms.get("cycle"))

    # -- battery / charging ------------------------------------------------
    level_pct: int | None = None
    if available:
        for candidate in (cms.get("batPct"), reported.get("batPct")):
            candidate_int = _as_int(candidate)
            if candidate_int is not None and 0 <= candidate_int <= 100:
                level_pct = candidate_int
                break

    recharge_minutes = _as_nonneg_int(cms.get("rechrgM")) if available else None
    if available:
        raw_rechrg = _as_int(cms.get("rechrgM"))
        if raw_rechrg is not None:
            charging: bool | None = raw_rechrg >= 0
        elif (phase or "").lower() == "charge" and level_pct is not None:
            charging = level_pct < 100
        else:
            charging = None
    else:
        charging = None
    battery = BatteryState(
        level_pct=level_pct,
        charging=charging,
        charge_minutes_remaining=recharge_minutes,
    )

    # -- mission -----------------------------------------------------------
    mission: MissionState | None = None
    if available:
        sqft = _as_nonneg_int(cms.get("sqft"))
        mission = MissionState(
            cycle=cycle,
            phase=phase,
            elapsed_minutes=_as_nonneg_int(cms.get("mssnM")),
            recharge_minutes=recharge_minutes,
            expires_in_minutes=_as_nonneg_int(cms.get("expireM")),
            area_cleaned_sqft=sqft,
            area_cleaned_m2=(round(sqft * 0.09290304, 1) if sqft is not None else None),
        )

    # -- activity ----------------------------------------------------------
    activity: str | None = None
    if available:
        phase_l = (phase or "").lower()
        cycle_l = (cycle or "").lower()
        if (error_code is not None and error_code != 0) or phase_l in {
            "stuck",
            "chgerr",
        }:
            activity = "error"
        elif phase_l in {"hmpostmsn", "hmmidmsn", "hmusrdock", "hmusrchrg"}:
            activity = "returning"
        elif (
            phase_l
            in {
                "evacuation",
                "evac",
                "refilling",
                "refill",
                "padwashing",
                "padwash",
            }
            or (cycle_l == "evac" and phase_l in {"run", "stop"})
            or phase_l == "charge"
        ):
            activity = "docked"
        elif phase_l == "run":
            activity = "cleaning"
        elif phase_l == "stop" and cycle_l in {"clean", "spot", "quick"}:
            activity = "paused"
        elif phase_l == "stop":
            activity = "idle"
        else:
            if phase is not None:
                logger.warning("Unknown mission phase %r; activity unresolved", phase)
            activity = None

    # -- bin ---------------------------------------------------------------
    bin_state = BinState()
    if available:
        bin_source = (
            reported.get("bin") if isinstance(reported.get("bin"), dict) else {}
        )
        explicit_present = (
            bin_source.get("present")
            if isinstance(bin_source.get("present"), bool)
            else None
        )
        explicit_full = (
            bin_source.get("full") if isinstance(bin_source.get("full"), bool) else None
        )
        flags = _as_int(cms.get("flags"))
        present = explicit_present
        full_bin = explicit_full
        if flags is not None:
            if present is None:
                present = not bool(flags & 0x02)
            if full_bin is None:
                full_bin = bool(flags & 0x01)

        if error_code == 14 or readiness_code == 7:
            present = False
        if error_code == 36 or readiness_code == 13:
            full_bin = True

        cap_bin_full = _as_int(cap.get("binFullDetect")) or 0
        flags_bit0 = bool(flags & 0x01) if flags is not None else False
        if (
            cap_bin_full == 0
            and explicit_full is None
            and not flags_bit0
            and error_code != 36
            and readiness_code != 13
        ):
            full_bin = None

        bin_state = BinState(present=present, full=full_bin)

    # -- error / readiness -------------------------------------------------
    if error_code is None:
        error_state = ErrorState()
    else:
        entry = ERROR_CATALOG.get(error_code)
        if entry is None:
            error_state = ErrorState(
                code=error_code,
                name="UNKNOWN_ERROR",
                active=error_code != 0,
                category="unknown",
                message=f"Unknown error {error_code}",
            )
        else:
            err_name, category, message = entry
            error_state = ErrorState(
                code=error_code,
                name=err_name,
                active=error_code != 0,
                category=category,
                message=message,
            )

    if readiness_code is None:
        readiness_state = ReadinessState()
    else:
        ready_name = READINESS_CATALOG.get(readiness_code, f"UNKNOWN_{readiness_code}")
        readiness_state = ReadinessState(
            code=readiness_code,
            name=ready_name,
            ready=readiness_code == 0,
        )

    # -- mop: wetness, pad, tanks -----------------------------------------
    levels = wetness_levels if 1 <= wetness_levels <= 3 else 3
    candidate: Any = None
    if available:
        cms_wetness = cms.get("padWetness")
        if isinstance(cms_wetness, dict):
            if _as_int(cms_wetness.get("reusable")) is not None:
                candidate = cms_wetness.get("reusable")
            elif _as_int(cms_wetness.get("disposable")) is not None:
                candidate = cms_wetness.get("disposable")
    if candidate is None and command_name == "start" and mopping:
        cmd_wetness = params.get("padWetness")
        if isinstance(cmd_wetness, dict):
            if _as_int(cmd_wetness.get("reusable")) is not None:
                candidate = cmd_wetness.get("reusable")
            elif _as_int(cmd_wetness.get("disposable")) is not None:
                candidate = cmd_wetness.get("disposable")

    wetness_level: int | None = None
    if mopping:
        cand_int = _as_int(candidate)
        if cand_int is not None and 1 <= cand_int <= levels:
            wetness_level = cand_int
    wetness_name = (
        WETNESS_NAMES.get(wetness_level) if wetness_level is not None else None
    )

    pad_status = "unknown"
    clean_tank_status = "unknown"
    waste_tank_status = "unknown"
    if available:
        dock_raw = reported.get("dock")
        dock_code: int | None = None
        if isinstance(dock_raw, int) and not isinstance(dock_raw, bool):
            dock_code = dock_raw
        elif isinstance(dock_raw, dict):
            dock_code = _as_int(dock_raw.get("state"))
        if dock_code is not None:
            tank_mapping = _DOCK_TANK_CODES.get(dock_code)
            if tank_mapping is not None:
                field_name, tank_status = tank_mapping
                if field_name == "clean_tank":
                    clean_tank_status = tank_status
                else:
                    waste_tank_status = tank_status
            if dock_code == 756:
                pad_status = "missing"
            elif dock_code in _PAD_OK_CODES:
                pad_status = "ok"

        # Error fallbacks only when the dock code did not set the field.
        if error_code is not None:
            tank_fallback = _ERROR_TANK_FALLBACKS.get(error_code)
            if tank_fallback is not None:
                field_name, tank_status = tank_fallback
                if field_name == "clean_tank" and clean_tank_status == "unknown":
                    clean_tank_status = tank_status
            pad_fallback = _ERROR_PAD_FALLBACKS.get(error_code)
            if pad_fallback is not None and pad_status == "unknown":
                pad_status = pad_fallback

    mop_state = MopState(
        supported=mopping,
        wetness_level=wetness_level,
        wetness_name=wetness_name,
        pad_status=pad_status,
        clean_tank=TankState(status=clean_tank_status, level_pct=None),
        waste_tank=TankState(status=waste_tank_status, level_pct=None),
    )

    # -- position ----------------------------------------------------------
    position: PositionState | None = None
    if available:
        heading_raw: int | float | None = None
        x_val: int | float | None = None
        y_val: int | float | None = None

        pos = cms.get("pos")
        if isinstance(pos, dict) and isinstance(pos.get("point"), dict):
            point = pos["point"]
            x_candidate = _as_number(point.get("x"))
            y_candidate = _as_number(point.get("y"))
            if x_candidate is not None and y_candidate is not None:
                x_val = x_candidate
                y_val = y_candidate
                heading_raw = _as_number(pos.get("theta"))
        if x_val is None or y_val is None:
            pose = reported.get("pose")
            if isinstance(pose, dict):
                point = (
                    pose.get("point") if isinstance(pose.get("point"), dict) else pose
                )
                x_candidate = _as_number(point.get("x"))
                y_candidate = _as_number(point.get("y"))
                if x_candidate is not None and y_candidate is not None:
                    x_val = x_candidate
                    y_val = y_candidate
                    heading_raw = _as_number(pose.get("theta", point.get("theta")))
        if x_val is not None and y_val is not None:
            heading = None
            if heading_raw is not None:
                heading = heading_raw % 360
            position = PositionState(
                x_mm=x_val,
                y_mm=y_val,
                heading_deg=heading,
                frame="map",
            )

    # -- map / rooms -------------------------------------------------------
    pmap_version: int | None = None
    if pmap_id is not None:
        for entry in map_entries:
            entry_id = _as_str(entry.get("pmap_id")) or _as_str(entry.get("p2map_id"))
            if entry_id == pmap_id:
                pmap_version = _as_int(entry.get("pmap_version"))
                break

    target_region_ids: list[str] | None = None
    if command_name == "start":
        regions = params.get("regions")
        if isinstance(regions, list) and regions:
            collected: list[str] = []
            valid = True
            for region in regions:
                if not isinstance(region, dict):
                    valid = False
                    break
                region_id = _as_str(region.get("region_id"))
                if not region_id:
                    valid = False
                    break
                if region_id not in collected:
                    collected.append(region_id)
            if valid and collected:
                target_region_ids = collected

    map_state = MapState(
        pmap_id=pmap_id,
        pmap_version=pmap_version,
        current_room=None,
        target_region_ids=target_region_ids,
    )

    return NormalizedRobotState(
        schema_version=SCHEMA_VERSION,
        observed_at=observed_dt.isoformat().replace("+00:00", "Z"),
        source=source,
        available=available,
        stale=stale,
        robot=robot,
        activity=activity,
        mission=mission,
        battery=battery,
        bin=bin_state,
        mop=mop_state,
        error=error_state,
        readiness=readiness_state,
        position=position,
        map=map_state,
    )


# Friendly aliases for callers/tests.
normalize_state = parse_shadow
state_from_shadow = parse_shadow
normalize_shadow = parse_shadow
normalize_robot_state = parse_shadow
parse_normalized_state = parse_shadow


# ---------------------------------------------------------------------------
# Cloud MQTT state client
# ---------------------------------------------------------------------------


class CloudMQTT:
    """Typed cloud MQTT client with named-shadow state tracking."""

    def __init__(
        self,
        iot_creds: dict[str, Any],
        robots: Sequence[dict[str, Any]] | dict[str, Any] | None = None,
        shadows: Sequence[str] = DEFAULT_SHADOW_NAMES,
        *,
        on_state: Callable[..., Any] | None = None,
        clock: Callable[[], Any] | None = None,
        stale_after: float = DEFAULT_STALE_AFTER,
        keepalive: int = DEFAULT_KEEPALIVE,
        backoff_base: float = DEFAULT_BACKOFF_BASE,
        backoff_max: float = DEFAULT_BACKOFF_MAX,
        port: int | None = None,
        use_tls: bool | None = None,
        transport: str | None = None,
        path: str = "/mqtt",
        include_classic_shadow: bool = True,
        auto_request: bool = True,
    ):
        """Initialise from credentials returned by ``get_iot_credentials()``.

        Expected credential keys: ``mqtt_endpoint``, ``iot_clientid`` (or
        ``client_id``), ``iot_token``, ``iot_authorizer_name``,
        ``iot_signature``.
        """

        raw_endpoint = iot_creds["mqtt_endpoint"]
        self.raw_endpoint = raw_endpoint

        parsed_host = raw_endpoint
        parsed_port = iot_creds.get("mqtt_port") or iot_creds.get("port")
        parsed_scheme: str | None = None
        parsed_path = path
        if isinstance(raw_endpoint, str) and "://" in raw_endpoint:
            split = urlsplit(raw_endpoint)
            parsed_host = split.hostname or raw_endpoint
            parsed_scheme = split.scheme.lower()
            if split.port is not None:
                parsed_port = split.port
            if split.path and split.path not in ("", "/"):
                parsed_path = split.path
        elif isinstance(raw_endpoint, str) and raw_endpoint.count(":") == 1:
            host_part, port_part = raw_endpoint.rsplit(":", 1)
            if host_part and port_part.isdigit():
                parsed_host = host_part
                if parsed_port is None:
                    parsed_port = int(port_part)

        self.endpoint = parsed_host
        self.ws_path = parsed_path
        self.port = int(port if port is not None else parsed_port or 443)
        if transport is None:
            transport = iot_creds.get("mqtt_transport")
        if transport is None and parsed_scheme in ("ws", "wss"):
            transport = "websockets"
        self.transport = transport or "websockets"
        if use_tls is None:
            if parsed_scheme in ("ws", "mqtt", "tcp"):
                use_tls = False
            elif parsed_scheme in ("wss", "mqtts", "ssl", "tls"):
                use_tls = True
            elif "use_tls" in iot_creds:
                use_tls = bool(iot_creds["use_tls"])
            else:
                use_tls = True
        self.use_tls = bool(use_tls)

        self.client_id = (
            iot_creds.get("iot_clientid") or iot_creds.get("client_id") or ""
        )
        self.token = iot_creds.get("iot_token", "")
        self.authorizer_name = iot_creds.get("iot_authorizer_name", "")
        self.signature = iot_creds.get("iot_signature", "")
        self.irbt_topics = (
            iot_creds.get("irbtTopics") or iot_creds.get("irbt_topics") or ""
        )

        self.shadows: tuple[str, ...] = tuple(shadows or DEFAULT_SHADOW_NAMES)
        self.include_classic_shadow = include_classic_shadow
        self.auto_request = auto_request
        self.stale_after = float(stale_after)
        self.keepalive = int(keepalive)
        self.backoff_base = float(backoff_base)
        self.backoff_max = float(backoff_max)
        self._clock = clock

        self._topics: list[str] = []
        self._auto_topics: list[str] = []
        self._subscribed_topics: set[str] = set()
        self._robot_info: dict[str, dict[str, Any]] = {}
        self._shadow_docs: dict[str, dict[str, ShadowDocument]] = {}
        self._pending_deltas: dict[str, dict[str, dict[str, Any]]] = {}
        self._states: dict[str, NormalizedRobotState] = {}
        self._last_commands: dict[str, dict[str, Any]] = {}
        self._callbacks: list[Callable[..., Any]] = []
        if on_state is not None:
            self._callbacks.append(on_state)
        self._connection_callbacks: list[Callable[[bool], Any]] = []

        self._lock = threading.RLock()
        self._connected = False
        self._closed = False
        self._stopping = threading.Event()
        self._connected_event = threading.Event()
        self._last_state: NormalizedRobotState | None = None

        self._client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=self.client_id,
            protocol=mqtt.MQTTv311,
            transport=self.transport,
        )
        self._client.on_connect = self._on_connect
        self._client.on_message = self._on_message
        self._client.on_disconnect = self._on_disconnect
        try:
            self._client.reconnect_delay_set(
                min_delay=self.backoff_base, max_delay=self.backoff_max
            )
        except (AttributeError, TypeError):  # pragma: no cover - mock clients
            logger.debug("Unable to configure reconnect delay on MQTT client")

        if robots:
            if isinstance(robots, dict) and (
                "blid" in robots or "robot_id" in robots or "robotId" in robots
            ):
                robots = [robots]
            items = robots.items() if isinstance(robots, dict) else enumerate(robots)
            if isinstance(robots, dict):
                for blid, info in items:
                    self.register_robot(blid, info if isinstance(info, dict) else {})
            else:
                for _idx, robot in items:
                    if isinstance(robot, str):
                        self.register_robot(robot, {})
                    elif isinstance(robot, dict):
                        blid = (
                            robot.get("blid")
                            or robot.get("robot_id")
                            or robot.get("robotId")
                        )
                        if blid:
                            self.register_robot(blid, robot)
        elif iot_creds.get("blid") or iot_creds.get("robot_id"):
            blid = iot_creds.get("blid") or iot_creds.get("robot_id")
            self.register_robot(
                blid,
                {
                    "name": iot_creds.get("name"),
                    "sku": iot_creds.get("sku"),
                    "softwareVer": iot_creds.get("softwareVer"),
                },
            )

    # -- properties --------------------------------------------------------

    @property
    def ws_headers(self) -> dict[str, str]:
        """HTTP headers for the WebSocket upgrade (custom authorizer creds)."""

        return {
            "X-Amz-CustomAuthorizer-Name": self.authorizer_name,
            "X-Amz-CustomAuthorizer-Signature": self.signature,
            "x-irobot-auth": self.token,
            "User-Agent": "?SDK=Android&Version=2.17.1",
        }

    @property
    def states(self) -> dict[str, NormalizedRobotState]:
        with self._lock:
            return dict(self._states)

    @property
    def state(self) -> NormalizedRobotState | None:
        with self._lock:
            return self._last_state

    @property
    def connected(self) -> bool:
        """Whether the MQTT network connection is currently up."""
        with self._lock:
            return self._connected

    @property
    def subscribed_topics(self) -> list[str]:
        with self._lock:
            return list(self._topics) + list(self._auto_topics)

    # -- robot / shadow registration --------------------------------------

    def register_robot(
        self,
        blid: str,
        info: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Register a robot for automatic named-shadow subscriptions."""

        normalized = str(blid).upper()
        robot_info = dict(info) if isinstance(info, dict) else {}
        robot_info.update({key: val for key, val in kwargs.items() if val is not None})
        with self._lock:
            self._robot_info[normalized] = robot_info
            self._refresh_auto_topics_locked()
            new_topics = [
                topic
                for topic in self._auto_topics
                if topic not in self._subscribed_topics
            ]
            was_connected = self._connected
        if was_connected and new_topics:
            for topic in new_topics:
                self._subscribe_topic(topic)
            if self.auto_request:
                self._request_robot_shadows(normalized)

    add_robot = register_robot

    def _refresh_auto_topics_locked(self) -> None:
        topics: list[str] = []
        seen: set[str] = set()
        for blid in sorted(self._robot_info):
            for topic in shadow_subscription_topics(
                blid,
                self.shadows,
                include_classic=self.include_classic_shadow,
            ):
                if topic not in seen:
                    seen.add(topic)
                    topics.append(topic)
        self._auto_topics = topics

    # -- connection lifecycle ---------------------------------------------

    def connect(self, debug: bool = False) -> None:
        """Connect to the cloud MQTT broker over WSS on port 443 by default."""

        if debug:
            self._client.on_log = self._on_log

        if self.transport == "websockets":
            self._client.ws_set_options(path=self.ws_path, headers=self.ws_headers)

        if self.use_tls:
            ctx = ssl.create_default_context()
            self._client.tls_set_context(ctx)

        self._closed = False
        self._stopping.clear()
        self._connected_event.clear()

        self._client.connect(self.endpoint, port=self.port, keepalive=self.keepalive)
        self._client.loop_start()

    def wait_connected(self, timeout: float = 5.0) -> bool:
        """Block until CONNACK completes; returns False on timeout."""

        return self._connected_event.wait(timeout)

    def disconnect(self) -> None:
        """Gracefully disconnect and stop the network loop."""

        with self._lock:
            self._stopping.set()
            self._connected = False
            self._connected_event.clear()
            if self._closed:
                return
            self._closed = True
        try:
            self._client.disconnect()
        finally:
            self._client.loop_stop()

    close = disconnect

    def __enter__(self):
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.disconnect()

    # -- subscription / publishing ----------------------------------------

    def subscribe(self, topics: Iterable[str]) -> None:
        """Register topics; subscribes immediately if already connected."""

        new_list = list(topics)
        with self._lock:
            self._topics = new_list
            extra = [
                topic for topic in new_list if topic not in self._subscribed_topics
            ]
        if self._connected:
            for topic in extra:
                self._subscribe_topic(topic)

    def _subscribe_topic(self, topic: str) -> None:
        try:
            self._client.subscribe(topic)
            with self._lock:
                self._subscribed_topics.add(topic)
        except (OSError, ValueError) as exc:  # pragma: no cover - network errors
            logger.warning("Failed to subscribe to %s: %s", topic, exc)

    def publish(self, topic: str, payload: Any = b"", qos: int = 0) -> Any:
        """Publish *topic* with an optional dict/str payload."""

        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload).encode("utf-8")
        elif isinstance(payload, str):
            payload = payload.encode("utf-8")
        return self._client.publish(topic, payload, qos=qos)

    def request_shadow(self, blid: str, shadow_name: str | None = None) -> None:
        """Publish an empty get request for one shadow."""

        topic = shadow_topic(blid, shadow_name, "get")
        self.publish(topic, b"")

    def request_all_shadows(self, blid: str | None = None) -> None:
        """Publish get requests for every watched shadow."""

        blids = [str(blid).upper()] if blid is not None else sorted(self._robot_info)
        for robot_blid in blids:
            self._request_robot_shadows(robot_blid)

    def _request_robot_shadows(self, blid: str) -> None:
        targets: list[str | None] = []
        if self.include_classic_shadow:
            targets.append(None)
        targets.extend(self.shadows)
        for shadow_name in targets:
            self.request_shadow(blid, shadow_name)

    def cmd_topic(self, blid: str, irbt_topics: str | None = None) -> str:
        """Return the command topic for *blid*."""

        robot_info = self._robot_info.get(str(blid).upper(), {})
        prefix = (
            irbt_topics or robot_info.get("irbtTopics") or robot_info.get("irbt_topics")
        )
        return cmd_topic(blid, prefix or "")

    def publish_command(
        self,
        blid: str,
        command: str,
        params: dict[str, Any] | None = None,
        *,
        regions: list[dict[str, Any]] | None = None,
        p2map_id: str | None = None,
        user_p2mapv_id: str | None = None,
        ordered: int = 0,
        select_all: bool = False,
        initiator: str = "localApp",
        time_ts: int | None = None,
        irbt_topics: str | None = None,
        qos: int = 0,
        record: bool = True,
    ) -> Any:
        """Publish a command to ``{irbtTopics}/things/{BLID}/cmd``.

        Simple commands send ``{command, initiator, time}``; commands carrying
        routine/region parameters use the full RoutineCommand shape.
        """

        normalized = str(blid).upper()
        timestamp = int(time.time()) if time_ts is None else int(time_ts)
        params_dict = dict(params) if isinstance(params, dict) else {}

        wire_params = dict(params_dict)
        embedded_regions = wire_params.pop("regions", None)
        embedded_map = wire_params.pop("p2map_id", None) or wire_params.pop(
            "pmap_id", None
        )
        effective_regions = (
            regions
            if regions is not None
            else embedded_regions
            if isinstance(embedded_regions, list)
            else None
        )
        effective_map_id = p2map_id or embedded_map

        routine = (
            params is not None
            or effective_regions is not None
            or effective_map_id is not None
            or user_p2mapv_id is not None
        )
        if not routine:
            payload: dict[str, Any] = {
                "command": command,
                "initiator": initiator,
                "time": timestamp,
            }
        else:
            payload = {
                "command": command,
                "robot_id": normalized,
                "ordered": ordered,
                "select_all": bool(select_all),
                "params": wire_params,
                "initiator": initiator,
                "time": timestamp,
            }
            if effective_regions:
                payload["regions"] = effective_regions
            if effective_map_id:
                payload["p2map_id"] = effective_map_id
            if user_p2mapv_id:
                payload["user_p2mapv_id"] = user_p2mapv_id

        topic = self.cmd_topic(normalized, irbt_topics)
        encoded = json.dumps(payload).encode("utf-8")
        result = self.publish(topic, encoded, qos=qos)
        rc = getattr(result, "rc", None)
        if isinstance(rc, int) and rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(
                f"Failed to publish {command!r} command for {normalized}: "
                f"MQTT publish returned rc={rc}"
            )
        if record:
            cached_params = dict(params_dict)
            if p2map_id is not None and "pmap_id" not in cached_params:
                cached_params["pmap_id"] = p2map_id
            if regions is not None and "regions" not in cached_params:
                cached_params["regions"] = regions
            self.set_last_command(
                normalized,
                {
                    "command": command,
                    "params": cached_params,
                    "time": timestamp,
                    "initiator": initiator,
                },
            )
        return result

    def set_last_command(self, blid: str, command: dict[str, Any] | None) -> None:
        """Record the adapter command cache and recompute affected state."""

        normalized = str(blid).upper()
        with self._lock:
            if command is None:
                self._last_commands.pop(normalized, None)
            else:
                self._last_commands[normalized] = command
            has_shadow = bool(self._shadow_docs.get(normalized))
        if has_shadow:
            self._recompute(normalized)
        elif command is not None:
            # Allow local wetness/map hints even before a shadow arrives.
            with self._lock:
                robot_info = self._robot_info.get(normalized)
            state = parse_shadow(
                {"state": {"reported": {}}},
                normalized,
                command,
                observed_at=self._clock() if self._clock else None,
                stale_after=self.stale_after,
                robot_info=robot_info,
            )
            with self._lock:
                self._states[normalized] = state
                self._last_state = state

    record_command = set_last_command

    def last_command_for(self, blid: str) -> dict[str, Any] | None:
        with self._lock:
            return self._last_commands.get(str(blid).upper())

    # -- state access ------------------------------------------------------

    parse_shadow = staticmethod(parse_shadow)

    @property
    def last_state(self) -> NormalizedRobotState | None:
        with self._lock:
            return self._last_state

    def state_for(self, blid: str) -> NormalizedRobotState | None:
        with self._lock:
            return self._states.get(str(blid).upper())

    get_state = state_for

    def shadow_document(
        self, blid: str, shadow_name: str | None = None
    ) -> ShadowDocument | None:
        key = "" if shadow_name is None else shadow_name
        with self._lock:
            return self._shadow_docs.get(str(blid).upper(), {}).get(key)

    def shadow_documents(self, blid: str) -> dict[str, ShadowDocument]:
        with self._lock:
            docs = dict(self._shadow_docs.get(str(blid).upper(), {}))
        return {("classic" if not key else key): val for key, val in docs.items()}

    def pending_deltas(self, blid: str) -> dict[str, dict[str, Any]]:
        with self._lock:
            return dict(self._pending_deltas.get(str(blid).upper(), {}))

    def add_state_callback(self, callback: Callable[..., Any]) -> None:
        with self._lock:
            if callback not in self._callbacks:
                self._callbacks.append(callback)

    on_state = add_state_callback

    def remove_state_callback(self, callback: Callable[..., Any]) -> None:
        with self._lock:
            if callback in self._callbacks:
                self._callbacks.remove(callback)

    def add_connection_callback(self, callback: Callable[[bool], Any]) -> None:
        """Register a listener called with the MQTT connection state."""
        with self._lock:
            if callback not in self._connection_callbacks:
                self._connection_callbacks.append(callback)

    def remove_connection_callback(self, callback: Callable[[bool], Any]) -> None:
        with self._lock:
            if callback in self._connection_callbacks:
                self._connection_callbacks.remove(callback)

    # -- paho callbacks ----------------------------------------------------

    @staticmethod
    def _reason_failure(reason_code: Any) -> bool:
        if reason_code is None:
            return False
        is_failure = getattr(reason_code, "is_failure", None)
        if is_failure is not None:
            return bool(is_failure)
        if isinstance(reason_code, int):
            return reason_code != 0
        value = getattr(reason_code, "value", 0)
        return bool(value)

    def _on_connect(
        self,
        client: Any,
        userdata: Any,
        flags: Any,
        reason_code: Any,
        properties: Any,
    ) -> None:
        del userdata, flags, properties
        if self._reason_failure(reason_code):
            logger.warning("Cloud MQTT connection failed: %s", reason_code)
            with self._lock:
                self._connected = False
            self._connected_event.clear()
            self._notify_connection(False)
            return

        logger.info("Cloud MQTT connected: %s", reason_code)
        with self._lock:
            self._connected = True
            self._subscribed_topics.clear()
            topics = list(self._topics) + list(self._auto_topics)
        seen: set[str] = set()
        for topic in topics:
            if topic in seen:
                continue
            seen.add(topic)
            self._subscribe_topic(topic)

        # Request current shadows only after subscriptions are issued.  This
        # also runs on every reconnect.
        if self.auto_request:
            if self._robot_info:
                for blid in sorted(self._robot_info):
                    self._request_robot_shadows(blid)
            elif self._topics:
                # If the caller supplied explicit shadow topics, still request
                # the classic shadow for any BLID we can infer from them.
                for topic in self._topics:
                    match = _SHADOW_TOPIC_RE.match(topic)
                    if match:
                        self._request_robot_shadows(match.group("blid").upper())
                        break
        self._connected_event.set()
        self._notify_connection(True)

    def _on_disconnect(
        self,
        client: Any,
        userdata: Any,
        flags: Any,
        reason_code: Any,
        properties: Any,
    ) -> None:
        del client, userdata, flags, properties
        with self._lock:
            was_connected = self._connected
            self._connected = False
            self._connected_event.clear()
        if not self._stopping.is_set():
            if was_connected:
                logger.warning(
                    "Cloud MQTT disconnected: %s (reconnecting)", reason_code
                )
            else:
                logger.debug("Cloud MQTT disconnect: %s", reason_code)
        self._notify_connection(False)

    def _on_message(self, client: Any, userdata: Any, msg: Any) -> None:
        del client, userdata
        self.handle_message(msg.topic, getattr(msg, "payload", b""))

    def _on_log(self, client: Any, userdata: Any, level: Any, buf: Any) -> None:
        del client, userdata, level
        if not logger.isEnabledFor(logging.DEBUG):
            return
        text = _scrub_text(str(buf), (self.token, self.signature, self.authorizer_name))
        logger.debug("mqtt log: %s", text)

    def _notify_connection(self, connected: bool) -> None:
        """Invoke connection listeners; never let one break the paho thread."""
        with self._lock:
            callbacks = list(self._connection_callbacks)
        for callback in callbacks:
            try:
                callback(connected)
            except Exception:  # pragma: no cover - callback isolation
                logger.exception("Connection callback failed")

    # -- message ingestion -------------------------------------------------

    def handle_message(self, topic: str, payload: Any) -> NormalizedRobotState | None:
        """Ingest one MQTT message; returns the updated state when changed."""

        match = _SHADOW_TOPIC_RE.match(topic or "")
        if not match:
            logger.debug("Ignoring message on non-shadow topic %s", topic)
            return None

        blid = match.group("blid").upper()
        shadow_name = match.group("name")
        shadow_key = shadow_name or ""
        kind = f"{match.group('kind')}/{match.group('result')}"
        document = self._decode_payload(payload)
        if document is None:
            return None

        if match.group("result") == "rejected":
            logger.warning(
                "Shadow %s %s rejected for %s: %s",
                shadow_name or "classic",
                kind,
                blid,
                _redact_value(document),
            )
            return self.state_for(blid)

        if match.group("kind") == "update" and match.group("result") == "delta":
            state_block = document.get("state")
            delta = (
                state_block.get("delta")
                if isinstance(state_block, dict)
                and isinstance(state_block.get("delta"), dict)
                else document.get("delta")
            )
            if isinstance(delta, dict):
                with self._lock:
                    self._pending_deltas.setdefault(blid, {})[shadow_key] = dict(delta)
            return self.state_for(blid)

        if match.group("result") != "accepted":
            return self.state_for(blid)

        state_block = document.get("state")
        new_reported = (
            state_block.get("reported") if isinstance(state_block, dict) else None
        )
        if not isinstance(new_reported, dict):
            logger.warning("Shadow response without state.reported on %s", topic)
            return self.state_for(blid)

        new_version = _as_int(document.get("version"))
        new_timestamp = _as_number(document.get("timestamp"))
        metadata = document.get("metadata")
        meta_entries: dict[str, Any] = {}
        if isinstance(metadata, dict) and isinstance(metadata.get("reported"), dict):
            meta_entries = {
                key: dict(val) if isinstance(val, dict) else val
                for key, val in metadata["reported"].items()
            }
        desired_block = (
            state_block.get("desired")
            if isinstance(state_block, dict)
            and isinstance(state_block.get("desired"), dict)
            else {}
        )

        with self._lock:
            docs = self._shadow_docs.setdefault(blid, {})
            existing = docs.get(shadow_key)
            stale = (
                new_version is not None
                and existing is not None
                and existing.version is not None
                and (
                    new_version < existing.version
                    or (new_version == existing.version and kind != "get/accepted")
                )
            )
            if stale:
                logger.debug(
                    "Discarding stale shadow document for %s [%s] version %s <= %s",
                    blid,
                    shadow_name or "classic",
                    new_version,
                    existing.version,
                )
                return self._states.get(blid)

            if kind == "get/accepted":
                reported = dict(new_reported)
                desired = dict(desired_block)
                metadata_reported = dict(meta_entries)
                timestamp = new_timestamp
            else:
                reported = dict(existing.reported) if existing else {}
                reported.update(new_reported)
                desired = dict(existing.desired) if existing else {}
                desired.update(desired_block)
                metadata_reported = dict(existing.metadata_reported) if existing else {}
                metadata_reported.update(meta_entries)
                timestamp = (
                    new_timestamp
                    if new_timestamp is not None
                    else (existing.timestamp if existing else None)
                )

            version = (
                new_version
                if new_version is not None
                else (existing.version if existing else None)
            )
            docs[shadow_key] = ShadowDocument(
                name=shadow_name,
                reported=reported,
                desired=desired,
                metadata_reported=metadata_reported,
                version=version,
                timestamp=timestamp,
            )
            pending = self._pending_deltas.get(blid, {})
            pending.pop(shadow_key, None)

        return self._recompute(blid, notify=True, from_push=True)

    @staticmethod
    def _decode_payload(payload: Any) -> dict[str, Any] | None:
        if payload is None:
            return None
        raw = payload
        if isinstance(raw, (bytes, bytearray)):
            if not bytes(raw).strip():
                return None
            try:
                raw = bytes(raw).decode("utf-8")
            except UnicodeDecodeError:
                logger.warning("Received non-UTF-8 shadow payload")
                return None
        elif isinstance(raw, str):
            if not raw.strip():
                return None
        else:
            if isinstance(raw, dict):
                return raw
            return None
        try:
            document = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("Received invalid JSON shadow payload")
            return None
        if isinstance(document, str):
            try:
                document = json.loads(document)
            except json.JSONDecodeError:
                return None
        return document if isinstance(document, dict) else None

    # -- state recomputation ----------------------------------------------

    def _merge_shadows(self, blid: str) -> tuple[dict[str, Any], dict[str, Any], Any]:
        docs = self._shadow_docs.get(blid, {})
        keys = list(docs.keys())
        ordered: list[str] = []
        if "" in docs:
            ordered.append("")
        named = sorted(key for key in keys if key not in ("", "ro-currentstate"))
        ordered.extend(named)
        if "ro-currentstate" in docs:
            ordered.append("ro-currentstate")

        merged_reported: dict[str, Any] = {}
        merged_metadata: dict[str, Any] = {}
        merged_timestamp: Any = None
        for key in ordered:
            doc = docs[key]
            merged_reported.update(doc.reported)
            for meta_key, meta_value in doc.metadata_reported.items():
                previous = merged_metadata.get(meta_key)
                previous_ts = (
                    _as_number(previous.get("timestamp"))
                    if isinstance(previous, dict)
                    else None
                )
                new_ts = (
                    _as_number(meta_value.get("timestamp"))
                    if isinstance(meta_value, dict)
                    else None
                )
                if (
                    previous_ts is not None
                    and new_ts is not None
                    and previous_ts > new_ts
                ):
                    continue
                merged_metadata[meta_key] = meta_value
            doc_ts = _as_number(doc.timestamp)
            if doc_ts is not None and (
                merged_timestamp is None or doc_ts > float(merged_timestamp)
            ):
                merged_timestamp = doc_ts
        return merged_reported, merged_metadata, merged_timestamp

    def _recompute(
        self, blid: str, *, notify: bool = True, from_push: bool = False
    ) -> NormalizedRobotState | None:
        normalized = str(blid).upper()
        with self._lock:
            if normalized not in self._shadow_docs:
                return self._states.get(normalized)
            merged_reported, merged_metadata, merged_timestamp = self._merge_shadows(
                normalized
            )
            synthetic_shadow = {
                "state": {"reported": merged_reported},
                "metadata": {"reported": merged_metadata},
            }
            if merged_timestamp is not None:
                synthetic_shadow["timestamp"] = merged_timestamp
            observed_value = self._clock() if self._clock else None
            state = parse_shadow(
                synthetic_shadow,
                normalized,
                self._last_commands.get(normalized),
                observed_at=observed_value,
                stale_after=self.stale_after,
                robot_info=self._robot_info.get(normalized),
            )
            self._states[normalized] = state
            self._last_state = state
            callbacks = list(self._callbacks)
        if notify:
            self._notify(callbacks, state, from_push=from_push)
        return state

    def _notify(
        self,
        callbacks: Sequence[Callable[..., Any]],
        state: NormalizedRobotState,
        *,
        from_push: bool = False,
    ) -> None:
        for callback in callbacks:
            try:
                self._invoke_callback(callback, state, from_push=from_push)
            except Exception:  # pragma: no cover - callback isolation
                logger.exception("State callback failed")

    @staticmethod
    def _invoke_callback(
        callback: Callable[..., Any],
        state: NormalizedRobotState,
        *,
        from_push: bool = False,
    ) -> None:
        try:
            signature = inspect.signature(callback)
        except (TypeError, ValueError):
            callback(state)
            return
        parameters = signature.parameters
        accepts_from_push = "from_push" in parameters or any(
            param.kind == inspect.Parameter.VAR_KEYWORD for param in parameters.values()
        )
        positional = [
            param
            for param in parameters.values()
            if param.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        ]
        positional_names = [param.name for param in positional]
        # Modern callbacks take (state), (state, *args) or (state, from_push=...).
        # A second positional parameter literally named ``from_push`` marks the
        # modern form even when it is not keyword-only (bound coordinator
        # methods). Legacy callbacks take (blid, state), so ``*args`` alone
        # must not be mistaken for a legacy two-argument callback.
        modern_from_push = (
            len(positional_names) >= 2 and positional_names[1] == "from_push"
        )
        takes_blid = len(positional_names) >= 2 and not modern_from_push
        if takes_blid:
            if accepts_from_push:
                callback(state.robot.blid, state, from_push=from_push)
            else:
                callback(state.robot.blid, state)
        elif accepts_from_push:
            callback(state, from_push=from_push)
        else:
            callback(state)

    # -- misc compatibility ------------------------------------------------

    def _make_on_connect(self):  # pragma: no cover - legacy helper
        return self._on_connect
