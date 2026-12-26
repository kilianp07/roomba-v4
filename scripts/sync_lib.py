#!/usr/bin/env python3
"""Copy the pure-Python roomba_v4 library into the vendored HA component lib.

Usage:
    python3 scripts/sync_lib.py          # copy files
    python3 scripts/sync_lib.py --check  # exit 1 when copies differ
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIR = ROOT / "src" / "roomba_v4"
TARGET_DIR = ROOT / "custom_components" / "roomba_v4" / "lib"
FILES = ("__init__.py", "cloud.py", "cloud_mqtt.py", "rest.py")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="only verify parity")
    args = parser.parse_args()

    differing: list[str] = []
    for name in FILES:
        source = SOURCE_DIR / name
        target = TARGET_DIR / name
        if not source.is_file():
            print(f"missing source file: {source}", file=sys.stderr)
            return 2
        if target.is_file() and target.read_bytes() == source.read_bytes():
            continue
        differing.append(name)
        if not args.check:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)

    if args.check:
        if differing:
            print(
                "vendored lib out of sync: " + ", ".join(differing),
                file=sys.stderr,
            )
            return 1
        print("vendored lib is in sync")
        return 0

    if differing:
        print("copied: " + ", ".join(differing))
    else:
        print("vendored lib already in sync")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
