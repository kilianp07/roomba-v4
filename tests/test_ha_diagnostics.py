"""Diagnostics redaction tests."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")
pytest.importorskip("homeassistant")

from custom_components.roomba_v4.diagnostics import async_get_config_entry_diagnostics

from .ha_support import (
    ACCOUNT_PASSWORD,
    EMAIL,
    ROBOT_A,
    setup_component,
)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


async def test_diagnostics_redacts_secrets(hass, monkeypatch):
    entry, _client = await setup_component(hass, monkeypatch)

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    dumped = json.dumps(diagnostics)

    for secret in (
        EMAIL,
        ACCOUNT_PASSWORD,
        ROBOT_A["password"],
        "token-secret",
        "sig-secret",
        "client-secret",
        "session-token",
        "secret-key",
        "auth.example.invalid",
    ):
        assert secret not in dumped

    assert diagnostics["entry"]["data"]["email"] != EMAIL
    assert diagnostics["entry"]["data"]["password"] != ACCOUNT_PASSWORD
    assert diagnostics["coordinator"]["cloud_connected"] is True
    assert diagnostics["coordinator"]["state"]["battery"]["level_pct"] == 64
    assert diagnostics["coordinator"]["rooms"] == [
        {"id": "13", "name": "Hall", "map_id": "map-test-1"},
        {"id": "14", "name": "Kitchen", "map_id": "map-test-1"},
    ]


async def test_diagnostics_survives_missing_runtime_data(hass, monkeypatch):
    entry, _client = await setup_component(hass, monkeypatch)
    entry.runtime_data = None

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert set(diagnostics) == {"entry"}
    assert diagnostics["entry"]["title"] == "Test Roomba"
    assert diagnostics["entry"]["data"]["email"] != EMAIL


async def test_diagnostics_after_unload_does_not_raise(hass, monkeypatch):
    entry, _client = await setup_component(hass, monkeypatch)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert set(diagnostics) == {"entry"}


async def test_diagnostics_handles_coordinator_without_state(hass, monkeypatch):
    entry, _client = await setup_component(hass, monkeypatch)
    entry.runtime_data.data = None

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["coordinator"]["state"] is None
    assert diagnostics["coordinator"]["blid"] == ROBOT_A["blid"]
    assert diagnostics["coordinator"]["rooms"]
