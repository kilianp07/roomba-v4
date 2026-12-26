"""Static metadata / translation sanity checks for the custom component."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("homeassistant")

COMPONENT_DIR = (
    Path(__file__).resolve().parent.parent / "custom_components" / "roomba_v4"
)


def test_manifest_matches_spec():
    manifest = json.loads((COMPONENT_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["domain"] == "roomba_v4"
    assert manifest["name"] == "Roomba v4"
    assert manifest["codeowners"] == ["@kilianp07"]
    assert manifest["config_flow"] is True
    assert manifest["iot_class"] == "cloud_push"
    assert manifest["requirements"] == ["paho-mqtt>=2.0", "botocore>=1.30"]
    assert manifest["version"] == "0.3.0"
    assert manifest["documentation"].startswith(
        "https://github.com/kilianp07/roomba-v4"
    )


def test_strings_and_english_translations_are_identical():
    strings = json.loads((COMPONENT_DIR / "strings.json").read_text(encoding="utf-8"))
    english = json.loads(
        (COMPONENT_DIR / "translations" / "en.json").read_text(encoding="utf-8")
    )
    assert strings == english


def test_required_translation_sections_exist():
    strings = json.loads((COMPONENT_DIR / "strings.json").read_text(encoding="utf-8"))
    assert {"user", "robot", "reauth_confirm"} <= set(strings["config"]["step"])
    assert {"invalid_auth", "cannot_connect", "unknown_robot"} <= set(
        strings["config"]["error"]
    )
    assert {
        "already_configured",
        "no_robots_found",
        "reauth_successful",
        "robot_not_found",
    } <= set(strings["config"]["abort"])
    entity = strings["entity"]
    assert {"battery", "phase", "error", "mission"} <= set(entity["sensor"])
    assert {
        "cloud_connected",
        "stale",
        "bin_full",
        "bin_present",
    } <= set(entity["binary_sensor"])
    assert {"cleaning_mode", "suction_level"} <= set(entity["select"])


def test_suction_level_states_are_translated():
    strings = json.loads((COMPONENT_DIR / "strings.json").read_text(encoding="utf-8"))
    states = strings["entity"]["select"]["suction_level"]["state"]
    assert states == {
        "1": "Quiet",
        "2": "Standard",
        "3": "Strong",
        "4": "Max",
    }
