# roomba-v4

Python client and CLI for iRobot Roomba v4 protocol robots. Provides a typed cloud shadow state client, cloud command publishing, SigV4 REST access, and an optional pure-Python local TLS/MQTT transport.

Reference hardware: Roomba Combo Max 705 (`X185040`).

**Status (v0.2.0):** library, CLI, and capture tooling. This release does **not** include a Home Assistant integration.

**Not affiliated with iRobot Corporation.**

## Protocol summary

What was observed on the reference hardware:

- **Cloud-only on X185040.** TCP port 8883 returns `RST` during normal operation. Local MQTT control only applies to other models/firmware or possibly a provisioning window, not normal control of this SKU.
- **Command path:** AWS IoT Core MQTT over WebSocket/TLS on port 443, authenticated with the custom-authorizer credentials returned by `/v2/login`. Commands are published to `{irbtTopics}/things/{BLID}/cmd`. The `irbtTopics` prefix is resolved from the robot's deployment (`svcDeplId`) in the discovery document, not from the login response.
- **State path:** named device shadows (`ro-currentstate`, `ro-stats`, `ro-configinfo`, `ro-services`) plus the classic shadow for capabilities and configuration. The client subscribes to explicit shadow topics at connect and reconnect time; it does not use wildcard subscriptions.
- **REST:** `/v1/...` endpoints on the deployment's `httpBaseAuth` endpoint, signed with AWS SigV4 using the login Cognito credentials. `/v1/p2maps` and `/v1/{BLID}/missionhistory` were read successfully with those credentials; no elevated role was needed for those calls.
- **Discovery:** UDP port 5678 with the `irobotmcs` packet. Replies do not contain the local password.

[`docs/v4-api.md`](docs/v4-api.md) contains the original MITM capture notes and endpoint reference. Some early conclusions there about named shadows, cloud state, REST permissions, and port 8883 were superseded by live validation. This README and the changelog describe v0.2.0 behaviour.

## Install

Requires Python 3.10+.

```bash
pip install -e ".[dev]"
```

Runtime dependencies: `paho-mqtt>=2.0`, `botocore>=1.30`.

The pure-Python transport uses the system OpenSSL 3 shared library (`libssl`) at runtime and needs no compilation. The C bridge (default local transport) needs OpenSSL 3 development headers and a C compiler:

```bash
# Debian/Ubuntu
sudo apt install libssl-dev

# macOS
brew install openssl@3
```

Build the C bridge only for the local bridge path:

```bash
make -C native
make -C native install   # optional
```

## CLI

### Environment variables

| Variable | Purpose |
|---|---|
| `IROBOT_EMAIL` | iRobot account email (cloud login) |
| `IROBOT_PASSWORD` | iRobot account password |
| `ROOMBA_IP` | Robot address (local commands) |
| `ROOMBA_BLID` | Robot BLID (local commands) |
| `ROOMBA_PASSWORD` | Local MQTT password (local commands) |

### Discovery

```bash
roomba-v4 discover
roomba-v4 discover --target 192.0.2.10
roomba-v4 getblid --target 192.0.2.10
```

`discover` sends to the subnet broadcast address and `255.255.255.255`; when no reply arrives, it falls back to a bounded directed unicast sweep of the local `/24`. `--target` probes one explicit address. `getblid` prints only the BLID.

### Cloud login and state stream

```bash
export IROBOT_EMAIL="<account-email>"
export IROBOT_PASSWORD="<account-password>"

roomba-v4 getpassword
roomba-v4 cloud-mqtt --duration 120
```

`getpassword` prints robot credentials from the account. `cloud-mqtt` uses the typed state client and prints `NormalizedRobotState.to_dict()` as JSON on each state update. It handles multiple robots on the account.

### Local robot commands

```bash
export ROOMBA_IP=192.0.2.10
export ROOMBA_BLID=XXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX
export ROOMBA_PASSWORD="<local-password>"

roomba-v4 start
roomba-v4 start --mop --wetness 2
roomba-v4 stop
roomba-v4 dock
roomba-v4 pause
roomba-v4 resume
```

These commands use the local transport (`bridge` by default) and require port 8883 to be reachable. On X185040 they fail with connection refused; use `CloudMQTT.publish_command()` instead.

## Python library

### Cloud state

```python
from roomba_v4.cloud import fetch_robot_credentials
from roomba_v4.cloud_mqtt import CloudMQTT

robots, iot_creds = fetch_robot_credentials(email, password)

def on_state(state):
    print(state.to_dict())

client = CloudMQTT(iot_creds, robots=robots, on_state=on_state)
client.connect()
state = client.state_for(robots[0]["blid"])
```

The client keeps per-BLID state (`states`, `state_for(blid)`), cached shadow documents (`shadow_document()`, `shadow_documents()`), and pending deltas (`pending_deltas()`). `parse_shadow()` is available for offline parsing of shadow payloads.

State handling:

- `get/accepted` replaces the cached document; `update/accepted` merges reported keys; `update/delta` is kept as pending desired state and never mutates reported state.
- Documents whose shadow version is not newer than the last applied version are discarded.
- `available` reflects whether runtime keys are present; `stale` reflects age and availability.
- Token, signature, password, and session fields are redacted from output.

State dataclasses include `NormalizedRobotState`, `Capabilities`, `RobotIdentity`, `MissionState`, `BatteryState`, `BinState`, `TankState`, `MopState`, `ErrorState`, `ReadinessState`, `PositionState`, `MapState`, and `ShadowDocument`. Unknown error and readiness codes are preserved as `UNKNOWN_ERROR` / `UNKNOWN_<code>`.

### Cloud command

```python
client.publish_command(
    blid,
    "start",
    params={"operatingMode": 2, "suctionLevel": 1},
    p2map_id="<map-id>",
    regions=[
        {"region_id": "<room-id>", "type": "rid", "params": {"operatingMode": 2}}
    ],
)
```

`publish_command()` sends simple payloads or routine payloads (with `robot_id`, `p2map_id`, `regions`, `params`) to the robot's `cmd` topic and caches the last command locally.

### REST

```python
from roomba_v4.cloud import discover_endpoints
from roomba_v4.rest import RestClient

robots, iot_creds = fetch_robot_credentials(email, password)
robot = robots[0]

client = RestClient(robot["http_base_auth"], iot_creds["cognito_credentials"])
maps = client.get(f"/v1/p2maps?robotId={robot['blid']}&visible=true")
history = client.get(f"/v1/{robot['blid']}/missionhistory")
```

### Local transport

```python
from roomba_v4.robot import Robot

robot = Robot(ip, blid, password, transport="python")  # default: "bridge"
robot.connect()
```

`RobotTransport` implements the MQTT subset over TLS 1.2 in Python and `ctypes` against the system `libssl`. The signature-algorithm workaround is applied to its own `SSL_CTX` only. It runs connection I/O on a background thread, reconnects with backoff, and sends keepalive pings.

## State model and limitations

- Observed live phases: `charge`, `run`, `padWash`, `hmPostMsn`, `evac`. They map to `docked`, `cleaning`, `returning`, and `error` activities.
- `mop.*` fields (pad status, wetness, tank levels) stayed `unknown`/`null` in live captures, including during a mop mission. The raw `dock` object contains additional subsystem states that this release does not model. Mission history does not expose tank levels.
- Live position is not published in the shadows on X185040 (`cap.pose = false`); `position` stays `null`. Map updates arrive on `{irbtTopics}/things/{BLID}/livemap/update` as presigned raw-map URLs. `tools/capture_livemap.py` records that channel read-only; decoding the raw maps is not part of this release.
- Mission history is newest-first (`missions[0]` is the latest record). `wlBars` and `startEndWlBars` are Wi-Fi signal histograms, not tank levels.
- Command coverage is simple commands plus `start` with parameters/regions. Other routines were not validated.
- Endpoints, Cognito roles, IoT policies, and shadow schemas are controlled by iRobot and can change without notice.

## Tools

- `tools/mitm_irobot.py` — mitmproxy addon that writes iRobot cloud traffic to JSONL with secret fields redacted.
- `tools/capture_api_flow.py` — runs the discovery, Gigya, and iRobot login flow through a local proxy.
- `tools/mitm_auth_capture.py` — auth-flow capture helper.
- `tools/analyze_captures.py` — summarizes captured JSONL traffic.
- `tools/capture_livemap.py` — read-only capture of shadow state and livemap messages to JSONL; resolves `irbtTopics` per `svcDeplId` and reports denied subscriptions. Sends no commands.

```bash
IROBOT_EMAIL="<account-email>" IROBOT_PASSWORD="<account-password>" \
  python tools/capture_livemap.py --duration 900 --out livemap.jsonl
```

## Tests

```bash
pytest tests/ -v
```

The offline suite covers the mock MQTT broker, shadow normalization, REST signing and routing, discovery including the unicast sweep, the C bridge protocol, the pure-Python transport with fault injection, and the CLI. It does not require a robot or a cloud account.

## License

MIT
