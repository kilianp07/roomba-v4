"""Parity checks between src/roomba_v4 and the vendored custom_components lib copy."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIR = ROOT / "src" / "roomba_v4"
VENDOR_DIR = ROOT / "custom_components" / "roomba_v4" / "lib"
VENDORED_MODULES = ("__init__.py", "cloud.py", "cloud_mqtt.py", "rest.py")


@pytest.mark.parametrize("name", VENDORED_MODULES)
def test_vendored_module_exists(name):
    assert (VENDOR_DIR / name).is_file(), f"missing vendored module {name}"


@pytest.mark.parametrize("name", VENDORED_MODULES)
def test_vendored_module_is_byte_identical_to_source(name):
    source = (SOURCE_DIR / name).read_bytes()
    vendored = (VENDOR_DIR / name).read_bytes()
    assert vendored == source, (
        f"{name} differs from src/roomba_v4/{name}; run scripts/sync_lib.py"
    )


@pytest.mark.parametrize("name", VENDORED_MODULES)
def test_vendored_module_has_no_homeassistant_imports(name):
    text = (VENDOR_DIR / name).read_text(encoding="utf-8")
    assert "homeassistant" not in text
