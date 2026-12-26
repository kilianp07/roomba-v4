"""Static metadata / translation sanity checks for the custom component."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

pytest.importorskip("homeassistant")

COMPONENT_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "vacufy"
REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_manifest_matches_spec():
    manifest = json.loads((COMPONENT_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["domain"] == "vacufy"
    assert manifest["name"] == "Vacufy"
    assert manifest["codeowners"] == ["@kilianp07"]
    assert manifest["categories"] == ["appliances_cleaning.cleaning"]
    assert manifest["config_flow"] is True
    assert manifest["connectivity"] == ["cloud"]
    assert manifest["iot_class"] == "cloud_push"
    assert manifest["requirements"] == ["paho-mqtt>=2.0", "botocore>=1.30"]
    assert manifest["version"] == "0.3.0"
    assert manifest["documentation"].startswith("https://github.com/kilianp07/vacufy")


def test_strings_and_english_translations_are_identical():
    strings = json.loads((COMPONENT_DIR / "strings.json").read_text(encoding="utf-8"))
    english = json.loads(
        (COMPONENT_DIR / "translations" / "en.json").read_text(encoding="utf-8")
    )
    assert strings == english


def test_required_translation_sections_exist():
    strings = json.loads((COMPONENT_DIR / "strings.json").read_text(encoding="utf-8"))
    assert {"user", "robot", "reauth_confirm", "reconfigure"} <= set(
        strings["config"]["step"]
    )
    assert {"invalid_auth", "cannot_connect", "unknown", "unknown_robot"} <= set(
        strings["config"]["error"]
    )
    assert {
        "already_configured",
        "all_robots_configured",
        "no_robots_found",
        "reauth_successful",
        "reconfigure_successful",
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


def test_reconfigure_step_translations():
    step = _load_json(COMPONENT_DIR / "strings.json")["config"]["step"]["reconfigure"]
    assert step["title"] == "Reconfigure Vacufy"
    assert step["description"] == (
        "Update the iRobot account or pick a different robot for this entry."
    )
    assert {"email", "password"} <= set(step["data"])
    assert {"email", "password"} <= set(step["data_description"])


def test_reauth_confirm_has_field_descriptions_and_placeholders():
    step = _load_json(COMPONENT_DIR / "strings.json")["config"]["step"][
        "reauth_confirm"
    ]
    assert set(step["data"]) == {"email", "password"}
    assert set(step["data_description"]) == {"email", "password"}
    assert "{email}" in step["description"]
    assert "{robot}" in step["description"]


def test_robot_step_explains_selection_and_context():
    step = _load_json(COMPONENT_DIR / "strings.json")["config"]["step"]["robot"]
    assert "{email}" in step["description"]
    assert step["data_description"]["blid"] == (
        "Only the selected robot is controlled by this entry."
    )


def test_reconfigure_and_all_robots_abort_texts():
    abort = _load_json(COMPONENT_DIR / "strings.json")["config"]["abort"]
    assert abort["all_robots_configured"] == (
        "All robots on this iRobot account are already configured."
    )
    assert abort["reconfigure_successful"] == "Reconfiguration succeeded."
    assert "Reconfigure" in abort["robot_not_found"]


def test_entity_names_are_explicit():
    entity = _load_json(COMPONENT_DIR / "strings.json")["entity"]
    assert entity["sensor"]["phase"]["name"] == "Cleaning phase"
    assert entity["sensor"]["mission"]["name"] == "Current mission"
    assert entity["binary_sensor"]["cloud_connected"]["name"] == "Cloud connection"
    assert entity["binary_sensor"]["stale"]["name"] == "State outdated"
    assert entity["binary_sensor"]["bin_present"]["name"] == "Dust bin present"
    assert entity["binary_sensor"]["bin_full"]["name"] == "Dust bin full"


def test_hacs_metadata():
    hacs = _load_json(REPO_ROOT / "hacs.json")
    assert hacs["name"] == "Vacufy"
    assert hacs["render_readme"] is True
    assert hacs["homeassistant"] == "2026.2.0"


def test_versions_are_consistent():
    manifest_version = _load_json(COMPONENT_DIR / "manifest.json")["version"]
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    pyproject_version = re.search(
        r'^version\s*=\s*"([^"]+)"', pyproject, re.MULTILINE
    ).group(1)
    init = (REPO_ROOT / "src" / "roomba_v4" / "__init__.py").read_text(encoding="utf-8")
    init_version = re.search(r'^__version__\s*=\s*"([^"]+)"', init, re.MULTILINE).group(
        1
    )
    const = (COMPONENT_DIR / "const.py").read_text(encoding="utf-8")
    const_version = re.search(r'^VERSION\s*=\s*"([^"]+)"', const, re.MULTILINE).group(1)
    assert manifest_version == pyproject_version == init_version == const_version


def test_docs_use_exact_integration_name():
    for relative in ("docs/ha-install.md", "README.md"):
        text = (REPO_ROOT / relative).read_text(encoding="utf-8")
        assert "Vacufy" in text
        assert "**Roomba v4**" not in text


def test_docs_document_suction_labels():
    docs = (REPO_ROOT / "docs" / "ha-install.md").read_text(encoding="utf-8")
    for label in ("Quiet", "Standard", "Strong", "Max"):
        assert label in docs
    assert "`1`–`4`" in docs or "`1` to `4`" in docs


def test_docs_document_diagnostics_privacy():
    docs = (REPO_ROOT / "docs" / "ha-install.md").read_text(encoding="utf-8")
    privacy = docs.split("## Privacy", 1)[1].split("\n## ", 1)[0]
    assert "BLID" in privacy
    assert "redact" in privacy.lower()
    assert "composite identifiers" in privacy.lower()
