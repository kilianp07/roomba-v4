"""Config flow for Roomba v4."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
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


def _robot_label(robot: dict[str, Any]) -> str:
    name = str(robot.get("name") or "").strip()
    sku = str(robot.get("sku") or "").strip()
    if name and sku:
        return f"{name} ({sku})"
    return name or sku or str(robot.get("blid") or "")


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
    *, email: str, password: str, robot: dict[str, Any]
) -> dict[str, str]:
    blid = str(robot["blid"]).upper()
    name = str(robot.get("name") or "").strip() or f"Roomba {blid[-4:]}"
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
        return await self.hass.async_add_executor_job(
            cloud.fetch_robot_credentials, email, password
        )

    @callback
    def _existing_blids(self) -> set[str]:
        return {
            str(entry.unique_id or entry.data.get(CONF_BLID) or "").upper()
            for entry in self._async_current_entries()
        }

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            email = str(user_input[CONF_EMAIL]).strip()
            password = str(user_input[CONF_PASSWORD])
            try:
                robots, _iot_creds = await self._async_login(email, password)
            except (cloud.CloudError, OSError) as exc:
                _LOGGER.debug("iRobot login failed (%s)", type(exc).__name__)
                errors["base"] = classify_cloud_error(exc)
            else:
                robots = [r for r in robots if str(r.get("blid") or "").strip()]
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
        existing = self._existing_blids()
        available = [
            robot
            for robot in self._robots
            if str(robot.get("blid") or "").upper() not in existing
        ]
        if not available:
            return self.async_abort(reason="already_configured")

        if user_input is not None:
            robot = find_robot(available, str(user_input[CONF_BLID]))
            if robot is None:
                errors[CONF_BLID] = "unknown_robot"
            else:
                return await self._async_create_entry(robot)

        return self.async_show_form(
            step_id="robot",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_BLID): vol.In(
                        {
                            str(robot["blid"]).upper(): _robot_label(robot)
                            for robot in available
                        }
                    )
                }
            ),
            errors=errors,
        )

    async def _async_create_entry(self, robot: dict[str, Any]) -> ConfigFlowResult:
        blid = str(robot["blid"]).upper()
        await self.async_set_unique_id(blid)
        self._abort_if_unique_id_configured()
        data = _robot_entry_data(
            email=self._email, password=self._password, robot=robot
        )
        return self.async_create_entry(title=data[CONF_NAME], data=data)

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
            try:
                robots, _iot_creds = await self._async_login(email, password)
            except (cloud.CloudError, OSError) as exc:
                _LOGGER.debug("iRobot reauth failed (%s)", type(exc).__name__)
                errors["base"] = classify_cloud_error(exc)
            else:
                blid = str(entry.unique_id or entry.data.get(CONF_BLID) or "").upper()
                robot = find_robot(robots, blid)
                if robot is None:
                    return self.async_abort(reason="robot_not_found")
                else:
                    data = _robot_entry_data(
                        email=email, password=password, robot=robot
                    )
                    # Preserve the user-visible title/name chosen earlier if the
                    # account API does not report a robot name.
                    if not robot.get("name"):
                        data[CONF_NAME] = entry.data.get(CONF_NAME, data[CONF_NAME])
                    return self.async_update_reload_and_abort(entry, data=data)

        suggested_email = entry.data.get(CONF_EMAIL, "")
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_credentials_schema(email_default=suggested_email),
            errors=errors,
        )
