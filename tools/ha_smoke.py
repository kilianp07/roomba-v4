#!/usr/bin/env python3
"""Post-deploy smoke check for the Roomba v4 Home Assistant integration.

Reads HASS_URL / HASS_TOKEN from the environment and verifies, read-only:
  1. every roomba_v4 config entry is loaded;
  2. every registered entity reports a sane state (unavailable allowed only
     for capability-gated optional entities);
  3. the system log has no recent error/warning from roomba_v4.

Usage:
  HASS_URL=http://homeassistant.local:8123 HASS_TOKEN=... python tools/ha_smoke.py

Exit code 0 = all checks passed, 1 = at least one anomaly.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import urllib.request
from typing import Any

DOMAIN = "roomba_v4"
# Entities whose availability is capability-gated by design.
OPTIONAL_ENTITIES = {"binary_sensor.bin_full"}
LOG_LEVELS = {"WARNING", "ERROR", "CRITICAL"}


def _rest_get(url: str, token: str) -> Any:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
        return json.loads(response.read().decode())


def _ws_command(base: str, token: str, command: dict[str, Any]) -> Any:
    """Run one read-only WebSocket command (entity registry, system log)."""
    import websockets

    ws_url = base.replace("http", "ws", 1) + "/api/websocket"
    payload = {"id": 1, **command}

    async def run() -> Any:
        async with websockets.connect(ws_url, max_size=32 * 1024 * 1024) as ws:
            await ws.recv()
            await ws.send(json.dumps({"type": "auth", "access_token": token}))
            auth = json.loads(await ws.recv())
            if auth.get("type") != "auth_ok":
                raise RuntimeError("websocket authentication failed")
            await ws.send(json.dumps(payload))
            reply = json.loads(await ws.recv())
            if not reply.get("success"):
                raise RuntimeError(f"command failed: {reply.get('error')}")
            return reply.get("result")

    return asyncio.run(run())


def check_entries(base: str, token: str) -> tuple[list[dict[str, Any]], list[str]]:
    entries = [
        entry
        for entry in _rest_get(f"{base}/api/config/config_entries/entry", token)
        if entry.get("domain") == DOMAIN
    ]
    problems: list[str] = []
    if not entries:
        problems.append("no roomba_v4 config entry found")
    for entry in entries:
        if entry.get("state") != "loaded":
            problems.append(
                f"entry {entry.get('title')!r} ({entry.get('entry_id')}) is "
                f"{entry.get('state')!r}, expected 'loaded'"
            )
    return entries, problems


def entity_ids_of_integration(base: str, token: str) -> set[str]:
    registry = _ws_command(base, token, {"type": "config/entity_registry/list"})
    return {
        item["entity_id"] for item in registry or [] if item.get("platform") == DOMAIN
    }


def check_states(base: str, token: str, entity_ids: set[str]) -> list[str]:
    states = [
        state
        for state in _rest_get(f"{base}/api/states", token)
        if state["entity_id"] in entity_ids
    ]
    problems: list[str] = []
    if not states:
        problems.append("no roomba_v4 entity has a state")
    for state in sorted(states, key=lambda item: item["entity_id"]):
        entity_id = state["entity_id"]
        print(f"  {entity_id} = {state['state']}")
        if state["state"] == "unavailable" and entity_id not in OPTIONAL_ENTITIES:
            problems.append(f"{entity_id} is unavailable")
    print(f"entities: {len(states)} registered")
    return problems


def check_log(base: str, token: str) -> list[str]:
    entries = _ws_command(base, token, {"type": "system_log/list"}) or []
    hits = [entry for entry in entries if DOMAIN in json.dumps(entry).lower()]
    problems = [
        f"system_log {entry.get('level')}: {str(entry.get('message'))[:160]}"
        for entry in hits
        if entry.get("level") in LOG_LEVELS
    ]
    print(f"system_log: {len(hits)} roomba entries, {len(problems)} problems")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=os.environ.get("HASS_URL", ""))
    parser.add_argument("--token", default=os.environ.get("HASS_TOKEN", ""))
    args = parser.parse_args()
    if not args.base or not args.token:
        print("HASS_URL and HASS_TOKEN must be set", file=sys.stderr)
        return 2
    base = args.base.rstrip("/")

    entries, problems = check_entries(base, args.token)
    for entry in entries:
        print(f"entry: {entry.get('title')!r} = {entry.get('state')}")
    if entries and not problems:
        entity_ids = entity_ids_of_integration(base, args.token)
        problems.extend(check_states(base, args.token, entity_ids))
        problems.extend(check_log(base, args.token))

    if problems:
        print("\nFAIL")
        for problem in problems:
            print(f" - {problem}")
        return 1
    print("\nOK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
