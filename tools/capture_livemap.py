#!/usr/bin/env python3
"""Read-only capture of the livemap channel during a mission.

Subscribes, in addition to the named-shadow state stream, to
``{irbtTopics}/things/{BLID}/livemap/update`` for every robot on the
account (or a single --blid) and logs both streams as JSON lines.

Usage:
    IROBOT_EMAIL=... IROBOT_PASSWORD=... \
        .venv/bin/python tools/capture_livemap.py --duration 900 --out cap.jsonl

No commands are sent; this is pure observation.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")
)

from roomba_v4.cloud import discover_endpoints, fetch_robot_credentials  # noqa: E402
from roomba_v4.cloud_mqtt import CloudMQTT  # noqa: E402


def _topic_prefix(deployments: dict, svc_depl_id: str) -> str:
    """Resolve {irbtTopics} for a robot's deployment (vXXX-irbthbu)."""
    dep = deployments.get(svc_depl_id) or {}
    prefix = dep.get("irbtTopics") or ""
    if not prefix:
        # fallback: any deployment advertising an irbtTopics prefix
        for d in deployments.values():
            if isinstance(d, dict) and d.get("irbtTopics"):
                prefix = d["irbtTopics"]
                break
    return prefix


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--duration", type=int, default=900, help="seconds to listen")
    ap.add_argument("--out", default="livemap-capture.jsonl", help="output JSONL file")
    ap.add_argument(
        "--blid", default="", help="restrict livemap to one BLID (default: all)"
    )
    args = ap.parse_args()

    email = os.environ.get("IROBOT_EMAIL", "").strip()
    password = os.environ.get("IROBOT_PASSWORD", "").strip()
    if not email or not password:
        print("IROBOT_EMAIL / IROBOT_PASSWORD required", file=sys.stderr)
        return 2

    print("Fetching robot credentials...", flush=True)
    dep = discover_endpoints()
    deployments = dep.get("deployments", {})
    robots, iot_creds = fetch_robot_credentials(email, password)

    out = open(args.out, "a", buffering=1)
    stats = {"livemap": 0, "state": 0}

    def on_state(state) -> None:
        stats["state"] += 1
        out.write(
            json.dumps(
                {"kind": "state", "ts": time.time(), "state": state.to_dict()},
                sort_keys=True,
                default=str,
            )
            + "\n"
        )

    print(f"Connecting to {iot_creds.get('mqtt_endpoint')}...", flush=True)
    cm = CloudMQTT(iot_creds, robots=robots, on_state=on_state)

    def _on_subscribe(client, userdata, mid, *args):  # noqa: ANN001
        # paho v1: (client, userdata, mid, granted_qos)
        # paho v2: (client, userdata, mid, properties, granted_qos)
        try:
            denied = any(
                isinstance(a, (list, tuple)) and any(int(q) & 0x80 for q in a)
                for a in args
            )
        except (TypeError, ValueError):
            denied = False
        if denied:
            print(
                f"WARNING: broker DENIED subscription mid={mid} (args={args})",
                file=sys.stderr,
                flush=True,
            )
        else:
            print(f"subscribe accepted (mid={mid})", flush=True)

    cm._client.on_subscribe = _on_subscribe  # noqa: SLF001
    cm.connect()

    def make_cb(blid: str):
        def cb(client, userdata, msg):  # noqa: ANN001
            stats["livemap"] += 1
            try:
                payload: object = json.loads(msg.payload)
            except (ValueError, TypeError):
                payload = {"raw_len": len(msg.payload)}
            out.write(
                json.dumps(
                    {
                        "kind": "livemap",
                        "ts": time.time(),
                        "blid": blid,
                        "topic": msg.topic,
                        "payload": payload,
                    },
                    ensure_ascii=False,
                    default=str,
                )
                + "\n"
            )

        return cb

    targets = [args.blid] if args.blid else list(robots)
    for robot in targets:
        if isinstance(robot, str):
            blid, svc = robot, ""
        else:
            blid, svc = str(robot["blid"]), str(robot.get("svcDeplId", ""))
        prefix = _topic_prefix(deployments, svc)
        if not prefix:
            print(
                f"No irbtTopics prefix for deployment {svc!r}; skipping {blid}",
                file=sys.stderr,
            )
            continue
        topic = f"{prefix.rstrip('/')}/things/{blid.upper()}/livemap/update"
        cm._client.message_callback_add(topic, make_cb(blid))  # noqa: SLF001
        cm._subscribe_topic(topic)  # noqa: SLF001
        print(f"subscribed: {topic}", flush=True)

    print(f"Capturing for {args.duration}s -> {args.out}", flush=True)
    try:
        time.sleep(args.duration)
    except KeyboardInterrupt:
        print("\nInterrupted.", flush=True)
    finally:
        cm.disconnect()
        out.close()
    print(f"done: {stats['livemap']} livemap / {stats['state']} state records")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
