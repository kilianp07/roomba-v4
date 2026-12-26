"""Config flow for Roomba v4."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry, ConfigFlowResult
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_BLID,
    CONF_EMAIL,
    CONF_FIRMWARE,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_SKU,
    DOMAIN,
    classify_cloud_error,
    find_robot,
)
from .lib import cloud

_LOGGER = logging.getLogger(__name__)

# Upper bound for the whole cloud login sequence (discovery + Gigya + iRobot).
LOGIN_TIMEOUT = 45.0


def _robot_label(robot: dict[str, Any]) -> str:
    name = str(robot.get("name") or "").strip()
    sku = str(robot.get("sku") or "").strip()
    if name and sku:
        return f"{name} ({sku})"
    return name or sku or str(robot.get("blid") or "")


def _robot_choices(robots: list[dict[str, Any]]) -> dict[str, str]:
    """Build BLID -> label options, disambiguating identical robot labels."""
    entries = [(str(robot["blid"]).upper(), _robot_label(robot)) for robot in robots]
    counts = Counter(label for _, label in entries)
    choices: dict[str, str] = {}
    used: set[str] = set()
    for blid, label in entries:
        candidate = label
        if counts[label] > 1:
            candidate = f"{label} ({blid[-4:]})"
            if candidate in used:
                candidate = f"{label} ({blid})"
        while candidate in used:
            candidate = f"{candidate}*"
        used.add(candidate)
        choices[blid] = candidate
    return choices


def _classify_flow_error(exc: Exception) -> str:
    """Map any login exception to a safe config-flow error key."""
    if isinstance(exc, TimeoutError):
        return "cannot_connect"
    if isinstance(exc, cloud.CloudError):
        return classify_cloud_error(exc)
    if isinstance(exc, OSError):
        return "cannot_connect"
    return "unknown"


def _credentials_schema(*, email_default: str | None = None) -> vol.Schema:
    email_field = (
        vol.Required(CONF_EMAIL, default=email_default)
        if email_default is not None
        else vol.Required(CONF_EMAIL)
    )
    return vol.Schema(
        {
            email_field: TextSelector(
                TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
            ),
            vol.Required(CONF_PASSWORD): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
        }
    )


def _robot_entry_data(
    *,
    email: str,
    password: str,
    robot: dict[str, Any],
    previous_name: str | None = None,
) -> dict[str, str]:
    blid = str(robot["blid"]).upper()
    name = (
        str(robot.get("name") or "").strip()
        or str(previous_name or "").strip()
        or f"Roomba {blid[-4:]}"
    )
    return {
        CONF_EMAIL: email,
        CONF_PASSWORD: password,
        CONF_BLID: blid,
        CONF_NAME: name,
        CONF_SKU: str(robot.get("sku") or ""),
        CONF_FIRMWARE: str(
            robot.get("softwareVer") or robot.get("software_version") or ""
        ),
    }


class RoombaV4ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a single Roomba v4 robot."""

    VERSION = 1

    def __init__(self) -> None:
        self._email: str = ""
        self._password: str = ""
        self._robots: list[dict[str, Any]] = []

    async def _async_login(
        self, email: str, password: str
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return await asyncio.wait_for(
            self.hass.async_add_executor_job(
                cloud.fetch_robot_credentials, email, password
            ),
            LOGIN_TIMEOUT,
        )

    async def _async_login_robots(
        self, email: str, password: str, *, context: str
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Log in and return the robots listed on the account plus any error key."""
        try:
            robots, _iot_creds = await self._async_login(email, password)
            if not isinstance(robots, (list, tuple)):
                raise TypeError("login returned a non-list robots payload")
            validated: list[dict[str, Any]] = []
            for robot in robots:
                if not isinstance(robot, dict):
                    raise TypeError("login returned a non-dict robot entry")
                if str(robot.get("blid") or "").strip():
                    validated.append(robot)
        except Exception as exc:
            # Only the exception type is logged: messages may embed secrets.
            _LOGGER.debug("iRobot %s failed (%s)", context, type(exc).__name__)
            return [], _classify_flow_error(exc)
        return validated, None

    @callback
    def _existing_blids(self, *, exclude_entry_id: str | None = None) -> set[str]:
        return {
            str(entry.unique_id or entry.data.get(CONF_BLID) or "").upper()
            for entry in self._async_current_entries()
            if entry.entry_id != exclude_entry_id
        }

    @callback
    def _reconfigure_entry(self) -> ConfigEntry | None:
        if self.source == config_entries.SOURCE_RECONFIGURE:
            return self._get_reconfigure_entry()
        return None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            email = str(user_input[CONF_EMAIL]).strip()
            password = str(user_input[CONF_PASSWORD])
            robots, error = await self._async_login_robots(
                email, password, context="login"
            )
            if error is not None:
                errors["base"] = error
            else:
                if not robots:
                    return self.async_abort(reason="no_robots_found")
                self._email = email
                self._password = password
                self._robots = robots
                if len(robots) == 1:
                    return await self._async_create_entry(robots[0])
                return await self.async_step_robot()

        return self.async_show_form(
            step_id="user",
            data_schema=_credentials_schema(),
            errors=errors,
        )

    async def async_step_robot(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        reconfigure_entry = self._reconfigure_entry()
        existing = self._existing_blids(
            exclude_entry_id=reconfigure_entry.entry_id
            if reconfigure_entry is not None
            else None
        )
        available = [
            robot
            for robot in self._robots
            if str(robot.get("blid") or "").upper() not in existing
        ]
        if not available:
            return self.async_abort(reason="all_robots_configured")

        if user_input is not None:
            submitted = str(user_input[CONF_BLID]).upper()
            if submitted in existing:
                return self.async_abort(reason="already_configured")
            robot = find_robot(available, submitted)
            if robot is None:
                errors[CONF_BLID] = "unknown_robot"
            elif reconfigure_entry is not None:
                return self._async_finish_reconfigure(reconfigure_entry, robot)
            else:
                return await self._async_create_entry(robot)

        return self.async_show_form(
            step_id="robot",
            data_schema=vol.Schema(
                {vol.Required(CONF_BLID): vol.In(_robot_choices(available))}
            ),
            errors=errors,
            description_placeholders={"email": self._email},
        )

    async def _async_create_entry(self, robot: dict[str, Any]) -> ConfigFlowResult:
        blid = str(robot["blid"]).upper()
        await self.async_set_unique_id(blid)
        self._abort_if_unique_id_configured()
        data = _robot_entry_data(
            email=self._email, password=self._password, robot=robot
        )
        return self.async_create_entry(title=data[CONF_NAME], data=data)

    @callback
    def _async_finish_reconfigure(
        self, entry: ConfigEntry, robot: dict[str, Any]
    ) -> ConfigFlowResult:
        blid = str(robot["blid"]).upper()
        previous_blid = str(entry.unique_id or entry.data.get(CONF_BLID) or "").upper()
        data = _robot_entry_data(
            email=self._email,
            password=self._password,
            robot=robot,
            previous_name=entry.data.get(CONF_NAME) if blid == previous_blid else None,
        )
        return self.async_update_reload_and_abort(
            entry,
            unique_id=blid,
            title=data[CONF_NAME],
            data=data,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            email = str(user_input[CONF_EMAIL]).strip()
            password = str(user_input[CONF_PASSWORD])
            robots, error = await self._async_login_robots(
                email, password, context="reconfigure login"
            )
            if error is not None:
                errors["base"] = error
            else:
                if not robots:
                    return self.async_abort(reason="no_robots_found")
                self._email = email
                self._password = password
                self._robots = robots
                if len(robots) == 1:
                    robot = robots[0]
                    blid = str(robot["blid"]).upper()
                    other_entries = self._existing_blids(
                        exclude_entry_id=entry.entry_id
                    )
                    if blid in other_entries:
                        return self.async_abort(reason="already_configured")
                    return self._async_finish_reconfigure(entry, robot)
                return await self.async_step_robot()

        suggested_email = entry.data.get(CONF_EMAIL, "")
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_credentials_schema(email_default=suggested_email),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        del entry_data
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            email = str(user_input[CONF_EMAIL]).strip()
            password = str(user_input[CONF_PASSWORD])
            robots, error = await self._async_login_robots(
                email, password, context="reauth"
            )
            if error is not None:
                errors["base"] = error
            else:
                blid = str(entry.unique_id or entry.data.get(CONF_BLID) or "").upper()
                robot = find_robot(robots, blid)
                if robot is None:
                    return self.async_abort(reason="robot_not_found")
                data = _robot_entry_data(
                    email=email,
                    password=password,
                    robot=robot,
                    previous_name=entry.data.get(CONF_NAME),
                )
                return self.async_update_reload_and_abort(entry, data=data)

        suggested_email = entry.data.get(CONF_EMAIL, "")
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_credentials_schema(email_default=suggested_email),
            errors=errors,
            description_placeholders={
                "email": suggested_email,
                "robot": entry.title or entry.data.get(CONF_NAME) or "",
            },
        )
