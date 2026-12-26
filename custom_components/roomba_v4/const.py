"""Constants and pure lookup tables for the Roomba v4 integration."""

from __future__ import annotations

from homeassistant.const import Platform

from .lib.cloud_mqtt import ERROR_CATALOG

DOMAIN = "roomba_v4"
NAME = "Roomba v4"
MANUFACTURER = "iRobot"
MODEL_FALLBACK = "Roomba v4"
VERSION = "0.3.0"
DOCUMENTATION_URL = "https://github.com/kilianp07/roomba-v4"

PLATFORMS: list[Platform] = [
    Platform.VACUUM,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SELECT,
]

# Config entry data keys.
CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_BLID = "blid"
CONF_ROBOT_PASSWORD = "robot_password"
CONF_NAME = "name"
CONF_SKU = "sku"
CONF_FIRMWARE = "firmware"
CONF_HTTP_BASE_AUTH = "http_base_auth"

# Explicit startup timeouts (seconds).
CONNECT_TIMEOUT = 10.0
SEED_TIMEOUT = 5.0
STALE_AFTER_SECONDS = 300.0
# How often the coordinator re-evaluates staleness while no pushes arrive.
FRESHNESS_RECHECK_INTERVAL = 30.0
# Renew cloud credentials this long before the IoT token expires.
TOKEN_REFRESH_MARGIN = 300.0
# Delay before retrying a cloud login after an MQTT connection loss.
RELOGIN_RETRY_SECONDS = 5.0
# Upper bound for the exponential re-login backoff.
RELOGIN_RETRY_MAX_SECONDS = 300.0

# Operating modes accepted in RoutineCommand payloads (validated live: 2).
OPERATING_MODE_VACUUM = 2
OPERATING_MODE_MOP = 4
OPERATING_MODE_VAC_THEN_MOP = 512

CLEANING_MODE_TO_CODE: dict[str, int] = {
    "vacuum": OPERATING_MODE_VACUUM,
    "mop": OPERATING_MODE_MOP,
    "vac_then_mop": OPERATING_MODE_VAC_THEN_MOP,
}
CLEANING_MODE_OPTIONS: list[str] = list(CLEANING_MODE_TO_CODE)
DEFAULT_OPERATING_MODE = OPERATING_MODE_VACUUM

SUCTION_LEVEL_OPTIONS: list[str] = ["1", "2", "3", "4"]
SUCTION_LEVEL_VALUES: tuple[int, ...] = (1, 2, 3, 4)
DEFAULT_SUCTION_LEVEL = 1

# Parser activity strings mapped to Home Assistant vacuum activities.
PHASE_TO_ACTIVITY: dict[str, str] = {
    "run": "cleaning",
    "charge": "docked",
    "stop": "idle",
    "pause": "paused",
    "hmPostMsn": "returning",
    "hmUsrDock": "returning",
    "stuck": "error",
    "evac": "idle",
    "idle": "idle",
}

# Translation-safe state slugs: Home Assistant translation keys must match
# [a-z0-9-_]+, while the robot reports mixed-case phase names.
PHASE_TO_STATE: dict[str, str] = {
    "run": "run",
    "charge": "charge",
    "stop": "stop",
    "pause": "pause",
    "stuck": "stuck",
    "idle": "idle",
    "hmPostMsn": "hm_post_msn",
    "hmUsrDock": "hm_usr_dock",
    "hmMidMsn": "hm_mid_msn",
    "hmUsrCancel": "hm_usr_cancel",
    "evac": "evac",
    "new": "new",
    "cancelled": "cancelled",
}

PHASE_OPTIONS: list[str] = [*PHASE_TO_STATE.values(), "unknown"]


def phase_state(phase: str | None, activity: str | None = None) -> str:
    """Return the translation-safe phase slug for a state snapshot.

    The robot reports ``phase='stop'`` while paused; when the normalized
    vacuum activity is ``paused`` expose ``'pause'`` instead of ``'stop'``.
    """
    if str(activity or "").strip().lower() == "paused":
        return PHASE_TO_STATE["pause"]
    return PHASE_TO_STATE.get(phase or "", "unknown")


# code -> name, category, message (vendored catalogue, single source of truth).
ERROR_CATALOGUE = ERROR_CATALOG

DIAGNOSTIC_REDACT_KEYS = {
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_ROBOT_PASSWORD,
    CONF_HTTP_BASE_AUTH,
    "iot_token",
    "iot_signature",
    "iot_clientid",
    "token",
    "access_token",
    "secret",
    "session",
    "cognito_credentials",
    "authorization",
    "session_token",
}


def find_robot(robots: list[dict], blid: str) -> dict | None:
    """Return the robot record matching *blid* (case-insensitive)."""
    wanted = blid.upper()
    for robot in robots:
        if str(robot.get("blid") or "").upper() == wanted:
            return robot
    return None


def classify_cloud_error(exc: Exception) -> str:
    """Map a login/fetch exception to a config-flow error key."""
    auth_failed = getattr(exc, "auth_failed", None)
    if auth_failed is True:
        return "invalid_auth"
    if auth_failed is False:
        return "cannot_connect"
    text = str(exc).lower()
    if "gigya login failed" in text or "irobot login failed" in text:
        return "invalid_auth"
    return "cannot_connect"
