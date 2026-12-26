"""Config flow tests for the Roomba v4 integration (synthetic fixtures only)."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")
pytest.importorskip("homeassistant")

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorType,
)
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.roomba_v4 as component
from custom_components.roomba_v4.const import DOMAIN
from custom_components.roomba_v4.lib import cloud
from custom_components.roomba_v4.lib.cloud import CloudError

from .ha_support import (
    ACCOUNT_PASSWORD,
    BLID_A,
    BLID_B,
    EMAIL,
    IOT_CREDS,
    ROBOT_A,
    ROBOT_B,
    entry_data,
)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def mock_setup_entry(monkeypatch):
    monkeypatch.setattr(component, "async_setup_entry", AsyncMock(return_value=True))


async def _start_user_flow(hass: HomeAssistant):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def test_single_robot_creates_entry(hass, monkeypatch):
    def fake_login(email, password):
        assert email == EMAIL
        assert password == ACCOUNT_PASSWORD
        return [dict(ROBOT_A)], dict(IOT_CREDS)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await _start_user_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Test Roomba"
    assert result["data"]["blid"] == BLID_A
    assert result["data"]["email"] == EMAIL
    # Robot-local secrets and IOT tokens are fetched at setup, not persisted.
    assert "robot_password" not in result["data"]
    assert "iot_token" not in result["data"]
    entry = result["result"]
    assert entry.unique_id == BLID_A


@pytest.mark.parametrize(
    ("message", "error"),
    [
        ("Gigya login failed: bad credentials", "invalid_auth"),
        ("iRobot login failed: HTTP 401 — forbidden", "invalid_auth"),
        ("Failed to fetch discovery endpoints: offline", "cannot_connect"),
    ],
)
async def test_login_errors_are_mapped(hass, monkeypatch, message, error):
    def fake_login(email, password):
        raise CloudError(message)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}


async def test_network_error_is_cannot_connect(hass, monkeypatch):
    def fake_login(email, password):
        raise OSError("network unreachable")

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_multiple_robots_require_explicit_selection(hass, monkeypatch):
    def fake_login(email, password):
        return [dict(ROBOT_A), dict(ROBOT_B)], dict(IOT_CREDS)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "robot"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"blid": BLID_B}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Second Roomba"
    assert result["data"]["blid"] == BLID_B
    assert result["result"].unique_id == BLID_B


async def test_already_configured_aborts(hass, monkeypatch):
    def fake_login(email, password):
        return [dict(ROBOT_A)], dict(IOT_CREDS)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)
    MockConfigEntry(
        domain=DOMAIN, unique_id=BLID_A, data=entry_data(ROBOT_A)
    ).add_to_hass(hass)

    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_no_robots_aborts(hass, monkeypatch):
    def fake_login(email, password):
        return [], dict(IOT_CREDS)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_robots_found"


async def test_reauth_updates_entry_data(hass, monkeypatch):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_A,
        title="Test Roomba",
        data={
            **entry_data(ROBOT_A),
            "email": "old@example.invalid",
            "password": "old-password",
        },
    )
    entry.add_to_hass(hass)

    def fake_login(email, password):
        assert email == EMAIL
        assert password == ACCOUNT_PASSWORD
        return [dict(ROBOT_A)], dict(IOT_CREDS)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["email"] == EMAIL
    assert entry.data["password"] == ACCOUNT_PASSWORD
    assert entry.data["blid"] == BLID_A


async def test_reauth_invalid_auth_shows_error(hass, monkeypatch):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_A,
        title="Test Roomba",
        data=entry_data(ROBOT_A),
    )
    entry.add_to_hass(hass)

    def fake_login(email, password):
        raise CloudError("Gigya login failed: bad credentials")

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": "wrong"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "invalid_auth"}


def _field_selector(result, field: str):
    schema = result["data_schema"].schema
    for key, selector in (
        (getattr(key, "schema", key), value) for key, value in schema.items()
    ):
        if key == field:
            return selector
    raise AssertionError(f"field {field!r} not in form schema")


async def test_user_form_uses_email_and_password_selectors(hass):
    result = await _start_user_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    email = _field_selector(result, "email")
    assert isinstance(email, TextSelector)
    assert email.config["type"] == TextSelectorType.EMAIL
    assert email.config["autocomplete"] == "username"

    password = _field_selector(result, "password")
    assert isinstance(password, TextSelector)
    assert password.config["type"] == TextSelectorType.PASSWORD


async def test_reauth_form_uses_email_and_password_selectors(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_A,
        title="Test Roomba",
        data=entry_data(ROBOT_A),
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    email = _field_selector(result, "email")
    assert isinstance(email, TextSelector)
    assert email.config["type"] == TextSelectorType.EMAIL
    assert email.config["autocomplete"] == "username"

    password = _field_selector(result, "password")
    assert isinstance(password, TextSelector)
    assert password.config["type"] == TextSelectorType.PASSWORD


async def test_robot_choice_unknown_robot_uses_dedicated_error(hass, monkeypatch):
    def fake_login(email, password):
        return [dict(ROBOT_A), dict(ROBOT_B)], dict(IOT_CREDS)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["step_id"] == "robot"

    # Home Assistant validates the form schema before calling the step, so an
    # unknown BLID can only reach the branch when the account changed between
    # rendering the list and submitting the choice. Drive the step directly to
    # cover the stale-selection path.
    flow = hass.config_entries.flow._progress[result["flow_id"]]
    result = await flow.async_step_robot({"blid": "000000000000000000000000000000FF"})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "robot"
    assert result["errors"] == {"blid": "unknown_robot"}


@pytest.mark.parametrize(
    ("message", "error"),
    [
        ("Gigya login failed: bad credentials", "invalid_auth"),
        ("iRobot login failed: HTTP 401 — forbidden", "invalid_auth"),
        ("Failed to fetch discovery endpoints: offline", "cannot_connect"),
    ],
)
async def test_reconfigure_login_errors_are_mapped(hass, monkeypatch, message, error):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_A,
        title="Test Roomba",
        data=entry_data(ROBOT_A),
    )
    entry.add_to_hass(hass)

    def fake_login(email, password):
        raise CloudError(message)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": error}
    assert entry.data["email"] == EMAIL


async def test_reauth_form_exposes_account_and_robot_placeholders(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_A,
        title="Test Roomba",
        data=entry_data(ROBOT_A),
    )
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    placeholders = result["description_placeholders"]
    assert placeholders["email"] == EMAIL
    assert placeholders["robot"] == "Test Roomba"
    # The stored account e-mail is offered as the form default.
    prefilled = result["data_schema"]({"password": "placeholder"})
    assert prefilled["email"] == EMAIL


async def test_robot_form_exposes_account_placeholder(hass, monkeypatch):
    def fake_login(email, password):
        return [dict(ROBOT_A), dict(ROBOT_B)], dict(IOT_CREDS)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "robot"
    assert result["description_placeholders"] == {"email": EMAIL}


async def test_all_robots_configured_aborts(hass, monkeypatch):
    def fake_login(email, password):
        return [dict(ROBOT_A), dict(ROBOT_B)], dict(IOT_CREDS)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)
    MockConfigEntry(
        domain=DOMAIN, unique_id=BLID_A, data=entry_data(ROBOT_A)
    ).add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN, unique_id=BLID_B, data=entry_data(ROBOT_B)
    ).add_to_hass(hass)

    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "all_robots_configured"


async def test_reconfigure_updates_credentials_in_place(hass, monkeypatch):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_A,
        title="Test Roomba",
        data={
            **entry_data(ROBOT_A),
            "email": "old@example.invalid",
            "password": "old-password",
        },
    )
    entry.add_to_hass(hass)

    def fake_login(email, password):
        assert email == EMAIL
        assert password == ACCOUNT_PASSWORD
        return [dict(ROBOT_A)], dict(IOT_CREDS)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    prefilled = result["data_schema"]({"password": "placeholder"})
    assert prefilled["email"] == "old@example.invalid"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["email"] == EMAIL
    assert entry.data["password"] == ACCOUNT_PASSWORD
    assert entry.unique_id == BLID_A
    assert entry.title == "Test Roomba"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_reconfigure_can_switch_to_another_robot(hass, monkeypatch):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_A,
        title="Test Roomba",
        data=entry_data(ROBOT_A),
    )
    entry.add_to_hass(hass)

    def fake_login(email, password):
        return [dict(ROBOT_A), dict(ROBOT_B)], dict(IOT_CREDS)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "robot"
    assert result["description_placeholders"] == {"email": EMAIL}
    options = _field_selector(result, "blid")
    assert set(options.container) == {BLID_A, BLID_B}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"blid": BLID_B}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.unique_id == BLID_B
    assert entry.title == "Second Roomba"
    assert entry.data["blid"] == BLID_B
    assert entry.data["name"] == "Second Roomba"
    assert entry.data["email"] == EMAIL
    assert entry.data["password"] == ACCOUNT_PASSWORD
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_reconfigure_reattaches_when_robot_left_account(hass, monkeypatch):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_A,
        title="Test Roomba",
        data=entry_data(ROBOT_A),
    )
    entry.add_to_hass(hass)

    def fake_login(email, password):
        return [dict(ROBOT_B)], dict(IOT_CREDS)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.unique_id == BLID_B
    assert entry.data["blid"] == BLID_B
    assert entry.title == "Second Roomba"


async def test_reconfigure_robot_menu_excludes_other_entries(hass, monkeypatch):
    entry_a = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_A,
        title="Test Roomba",
        data=entry_data(ROBOT_A),
    )
    entry_a.add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_B,
        title="Second Roomba",
        data=entry_data(ROBOT_B),
    ).add_to_hass(hass)

    def fake_login(email, password):
        return [dict(ROBOT_A), dict(ROBOT_B)], dict(IOT_CREDS)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await entry_a.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "robot"
    options = _field_selector(result, "blid")
    assert set(options.container) == {BLID_A}

    flow = hass.config_entries.flow._progress[result["flow_id"]]
    result = await flow.async_step_robot({"blid": BLID_B})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "robot"
    assert result["errors"] == {"blid": "unknown_robot"}
    assert entry_a.unique_id == BLID_A


async def test_reconfigure_aborts_when_target_robot_belongs_to_other_entry(
    hass, monkeypatch
):
    entry_a = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_A,
        title="Test Roomba",
        data=entry_data(ROBOT_A),
    )
    entry_a.add_to_hass(hass)
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_B,
        title="Second Roomba",
        data=entry_data(ROBOT_B),
    ).add_to_hass(hass)

    def fake_login(email, password):
        return [dict(ROBOT_B)], dict(IOT_CREDS)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await entry_a.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry_a.unique_id == BLID_A


async def test_reconfigure_aborts_when_account_has_no_robots(hass, monkeypatch):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_A,
        title="Test Roomba",
        data=entry_data(ROBOT_A),
    )
    entry.add_to_hass(hass)

    def fake_login(email, password):
        return [], dict(IOT_CREDS)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_robots_found"
    assert entry.unique_id == BLID_A


async def test_reauth_aborts_when_robot_left_the_account(hass, monkeypatch):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BLID_A,
        title="Test Roomba",
        data=entry_data(ROBOT_A),
    )
    entry.add_to_hass(hass)

    def fake_login(email, password):
        return [dict(ROBOT_B)], dict(IOT_CREDS)

    monkeypatch.setattr(cloud, "fetch_robot_credentials", fake_login)

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": EMAIL, "password": ACCOUNT_PASSWORD},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "robot_not_found"
    assert entry.data["blid"] == BLID_A
