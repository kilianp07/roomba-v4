# Vacufy

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/brand/header-dark.png">
  <img src="assets/brand/header-light.png" alt="Vacufy — Home Assistant integration for iRobot v4 robots" width="640">
</picture>

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=kilianp07&repository=vacufy&category=integration)
[![CI](https://github.com/kilianp07/vacufy/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/kilianp07/vacufy/actions/workflows/ci.yml)

Python CLI and Home Assistant integration for iRobot Roomba robots that use
the v4 cloud protocol, such as the Roomba Combo Max 705 (model X185040). The
`vacufy` integration is **cloud-only**: it needs an iRobot Home account
(e-mail and password) and internet access, and it has no local-only mode. The
Python package (`roomba_v4`) and CLI (`roomba-v4`) keep their names. Local
MQTT control lives in the CLI only and works on robots that still expose port
8883.

Not affiliated with iRobot Corporation.

## What works / What doesn't

| What works | What doesn't |
|---|---|
| **Home Assistant integration** (`vacufy`, cloud-only, HA 2026.2.0+): one vacuum entity with start, pause, stop, return to dock and locate (start also resumes from pause); battery, phase, error and mission sensors; cloud connection, state outdated and dust-bin binary sensors; cleaning mode and suction level selects. | **No local-only mode in Home Assistant.** The integration uses the iRobot cloud (AWS IoT Core MQTT over WSS and the REST API) and needs internet access. |
| **Several robots on one account:** one config entry per robot. Run the setup flow again for each additional robot. | **No map entities yet.** Cleaning one mapped room is available only through the `vacufy.clean_room` service. |
| **Cloud CLI:** `cloud-mqtt` monitors device shadows. `getpassword` fetches the robot MQTT password using your iRobot Home account. | The dust bin full sensor exists only on robots that advertise a bin-full detector or report `bin.full`. |
| **Local CLI:** discovery, BLID retrieval, `start` (vacuum), stop, dock, pause and resume over local MQTT, on robots where port 8883 is open. | Tested v4 hardware (Roomba Combo Max 705, model X185040) has port 8883 closed, so local control does not work on it. |
| **Diagnostics** redact credentials, the robot BLID and composite identifiers derived from that BLID. | Local MQTT has no state feedback (command-only), and the bridge handles one connection at a time. |

## Why

iRobot's v4 protocol (used in newer models like the Combo Max) has no
open-source support. This project reverse-engineers the cloud API/MQTT path and
the local MQTT-over-TLS protocol; see [docs/v4-api.md](docs/v4-api.md).
On tested v4 hardware (Combo Max 705, model X185040) the local MQTT port 8883
is closed (connection refused) and the robot is controlled through the iRobot
cloud. Local CLI control only works on robots that still expose port 8883.

## Prerequisites

- Python 3.10+
- OpenSSL 3 development headers
- A C compiler (cc/gcc/clang)

**macOS:**
```bash
brew install openssl@3
```

**Debian/Ubuntu:**
```bash
sudo apt install libssl-dev
```

## Build

Compile the native TLS+MQTT bridge:

```bash
make -C native
```

Optionally install the binary to `~/.local/bin`:

```bash
make -C native install
```

## Install

```bash
pip install -e ".[dev]"
```

## Usage

### Discover robots on your network

```bash
roomba-v4 discover
```

If broadcast discovery doesn't find anything (common with AP isolation or routers that filter broadcast traffic), target the robot's IP directly:

```bash
roomba-v4 discover --target 192.0.2.100
```

### Get BLID from a known IP

```bash
roomba-v4 getblid --target 192.0.2.100
# prints: XXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX
```

Useful for scripting or initial setup — outputs just the BLID, nothing else.

### Extract the robot password

```bash
roomba-v4 getpassword
```

Prompts for your iRobot Home app credentials (email + password), then fetches your robot's MQTT password from the iRobot cloud API. This calls the same API the official app uses — it accesses your own account data, nothing more.

### Cloud MQTT — monitor robot state from the cloud

```bash
# Set cloud credentials
export IROBOT_EMAIL="you@example.com"
export IROBOT_PASSWORD="your-irobot-password"

# Listen for shadow updates (default: 60s)
roomba-v4 cloud-mqtt
roomba-v4 cloud-mqtt --duration 120
roomba-v4 cloud-mqtt --debug   # verbose MQTT logging
```

Connects to the iRobot AWS IoT Core MQTT broker via WebSocket, requests device shadows, and logs all messages. Uses `IROBOT_EMAIL` / `IROBOT_PASSWORD` environment variables, or prompts interactively if not set.

### Control your robot

```bash
# Set credentials
export ROOMBA_IP=192.0.2.100
export ROOMBA_BLID=XXXXXXXXXXXXXXXX
export ROOMBA_PASSWORD=":1:1234567890:secretkey"

# Commands
roomba-v4 start              # Start vacuuming
roomba-v4 stop               # Stop mission
roomba-v4 dock               # Return to dock
roomba-v4 pause              # Pause mission
roomba-v4 resume             # Resume paused mission
```

Credentials can also be passed as arguments:

```bash
roomba-v4 start --ip 192.0.2.100 --blid XXXX --password '<redacted-secret>'
```

## Home Assistant

**The Home Assistant integration is cloud-only** and requires Home Assistant
**2026.2.0 or newer**. It uses your iRobot Home account (e-mail + password),
connects to the iRobot cloud (AWS IoT Core MQTT over WSS and the REST API), and
requires internet access. There is no local-only mode. This is separate from the
CLI's local control described above.

The integration exposes one vacuum entity (activity and commands), battery,
phase, error and mission sensors, cloud/stale/bin binary sensors (bin full only
on models that report a bin-full detector), and cleaning mode and suction level
selects. Suction level options `1`–`4` are displayed in the UI as Quiet,
Standard, Strong and Max; the entity state stays numeric. Commands are start
(also resumes from pause), pause, stop, return to dock and locate. Cleaning one
mapped room is available through the `vacufy.clean_room` service; map
entities are not available yet. Downloaded diagnostics redact credentials, the
robot BLID and composite identifiers derived from the BLID.

### Installation (Home Assistant Marketplace)

On Home Assistant 2026.11 and newer, HACS is built into Home Assistant as the
**Marketplace**; install Vacufy from there:

1. Open **Settings → Marketplace** and connect GitHub when asked (required for
   custom repositories).
2. Choose **Add from link**, enter `https://github.com/kilianp07/vacufy`;
   Marketplace detects the **Integration** category. Add the repository.
3. Open **Vacufy** in Marketplace and click **Install**.
4. Go to **Settings → Devices & services → Add integration**, search for
   **Vacufy**, and sign in with your iRobot Home e-mail and password.
5. If the account has several robots, pick the robot to add. Repeat steps 4–5
   for each additional robot: one config entry controls exactly one robot.

On Home Assistant 2026.10 and older, install it as a HACS custom repository:

1. Open **HACS → Integrations → ⋮ → Custom repositories**, enter
   `https://github.com/kilianp07/vacufy`, select category **Integration**, and
   click **Add**.
2. Find **Vacufy**, click **Install** (or **Download**), then restart Home
   Assistant (**Settings → System → Restart**).
3. Add the integration as in steps 4–5 above.

Manual installation, the full entity list, and troubleshooting:
[docs/ha-install.md](docs/ha-install.md).

## Configuration

| Environment variable | Description |
|---|---|
| `ROOMBA_IP` | Robot IP address |
| `ROOMBA_BLID` | Robot BLID (from discovery or hostname) |
| `ROOMBA_PASSWORD` | Robot MQTT password (use `roomba-v4 getpassword` to retrieve it) |
| `IROBOT_EMAIL` | iRobot Home app email (for `cloud-mqtt` / `getpassword`) |
| `IROBOT_PASSWORD` | iRobot Home app password (for `cloud-mqtt` / `getpassword`) |

## Architecture

```
┌──────────────┐       Unix socket       ┌──────────────────┐     TLS+MQTT     ┌─────────┐
│  Python CLI  │ ◄────────────────────► │  mqtt_bridge (C)  │ ◄──────────────► │  Roomba  │
│  (robot.py)  │   line-based protocol   │  OpenSSL + MQTT   │   port 8883      │          │
└──────────────┘                         └──────────────────┘                   └─────────┘
```

- **`mqtt_bridge`** (C): Handles TLS 1.2 with cipher/sigalgs workarounds and implements MQTT 3.1.1 packet encoding. Communicates with Python via a Unix domain socket using a simple line protocol (`CONNECT`, `SUB`, `PUB`, `PING`, `DISCONNECT`).
- **`robot.py`**: High-level Python API wrapping the bridge. Sends JSON commands on the `cmd` MQTT topic.
- **`discovery.py`**: UDP discovery on port 5678. Sends to both subnet broadcast and `255.255.255.255`, or to a specific target IP via `--target`.
- **`cloud.py`**: Fetches robot credentials from the iRobot cloud API (Gigya auth + iRobot login).
- **`cloud_mqtt.py`**: Cloud MQTT client — connects to AWS IoT Core via WebSocket using the custom authorizer credentials from `cloud.py`.
- **`__main__.py`**: CLI entry point.

## Protocol Notes

- The robot uses TLS 1.2 on port 8883 with a self-signed certificate.
- The robot's TLS implementation has broken RSA-PSS signatures. The bridge forces PKCS1v1.5 (`RSA+SHA256`) via OpenSSL sigalgs configuration.
- MQTT 3.1.1 with BLID as client ID, username, and password.
- Commands are JSON payloads published to the `cmd` topic with `initiator: "localApp"`.
- Discovery uses the `"irobotmcs"` magic packet on UDP port 5678.

## Known Limitations

- **No state feedback**: The robot does not publish any MQTT messages. Control is command-only (fire-and-forget).
- **Broadcast discovery may fail**: Some networks block UDP broadcast (AP isolation, router filtering). Use `--target <IP>` as a workaround.
- **Single robot**: The bridge handles one connection at a time.
- **Password extraction**: `getpassword` requires your iRobot cloud account credentials. The Gigya/iRobot API may change without notice.

## License

MIT
