# Changelog

All notable changes to this project are documented in this file. Release notes
for each version live in [`docs/release-notes/`](docs/release-notes/), following
[`TEMPLATE.md`](docs/release-notes/TEMPLATE.md).

## [0.3.0] - 2026-12-26

First public release of the Vacufy Home Assistant integration, together with
the 0.3.0 library and CLI.

### Breaking changes

- Home Assistant integration domain and folder renamed `roomba_v4` → `vacufy`;
  service `roomba_v4.clean_room` → `vacufy.clean_room`. No migration path from
  the pre-release domain.
- The GitHub repository is now `kilianp07/vacufy`; the Python package
  (`roomba_v4`) and CLI (`roomba-v4`) keep their names.

### Added

- Home Assistant custom integration (HA 2026.2.0+; install from the built-in
  Marketplace on 2026.11+, legacy HACS custom repository on 2026.10 and older):
  cloud MQTT push and REST API, vacuum entity (start/resume, pause, stop, return
  to dock, locate), battery/phase/error/mission sensors, cloud/stale/bin binary
  sensors, cleaning mode and suction level selects, `vacufy.clean_room` service,
  setup/re-authentication/reconfigure flows, diagnostics redaction.
- Pure-Python TLS/MQTT transport option: `Robot(..., transport="python")`.
- Read-only livemap capture tool `tools/capture_livemap.py`.

### Changed

- Typed cloud shadow state model; `cloud-mqtt` prints structured JSON state.
- V4 persistent map capability derived from `p2map_id`/`p2maps` instead of the
  legacy `cap.pmaps` flag.
- Directed /24 discovery sweep fallback when broadcast discovery finds nothing.

### Fixed

- Start from pause sends an explicit `resume` command.
- Mission number read from `cleanMissionStatus.nMssn`.
- `clean_room` prefers exact region-id matches, normalizes room names and
  rejects ambiguous matches.
- `bin_full` created only when the robot advertises a bin-full detector or
  reports `bin.full`.
- Cloud MQTT command publish failures (`rc != 0`) are treated as errors.
- Connection recovery: token refresh before expiry, exponential re-login
  backoff after connection loss, staleness tracking and re-authentication.

### Release notes

- [Vacufy 0.3.0](docs/release-notes/v0.3.0.md)
- [Release notes template](docs/release-notes/TEMPLATE.md)

## [0.2.0] - 2026-12-26

Live-validated release: cloud shadow state, cloud command publishing, SigV4 REST,
pure-Python local transport, and capture tooling. No Home Assistant integration is
included in this release.

### Added

- Pure-Python TLS 1.2 + MQTT 3.1.1 transport (`roomba_v4.transport.RobotTransport`):
  MQTT packet codec, background worker with non-blocking futures, keepalive,
  automatic reconnect with exponential backoff, and the PKCS#1 v1.5 signature
  algorithm workaround applied per `SSL_CTX` via `ctypes`/`libssl`.
- `Robot(..., transport="python")` option; `transport="bridge"` remains the default
  and existing bridge behaviour is preserved.
- Typed cloud shadow state client (`roomba_v4.cloud_mqtt.CloudMQTT` and
  `parse_shadow`): named shadows `ro-currentstate`, `ro-stats`, `ro-configinfo`,
  and `ro-services` plus the classic shadow; subscriptions at connect/reconnect;
  `get/accepted` replacement, `update/accepted` merge, `update/delta` pending-only
  handling; per-shadow version deduplication; per-BLID multi-robot state;
  availability/staleness tracking; state callbacks; secret redaction; and
  `to_dict()` / `to_json()` serialization.
- Typed state dataclasses: `NormalizedRobotState`, `Capabilities`, `RobotIdentity`,
  `MissionState`, `BatteryState`, `BinState`, `TankState`, `MopState`, `ErrorState`,
  `ReadinessState`, `PositionState`, `MapState`, and `ShadowDocument`; unknown error
  and readiness codes are preserved as `UNKNOWN_ERROR` / `UNKNOWN_<code>`.
- `CloudMQTT.publish_command()` for publishing to
  `{irbtTopics}/things/{BLID}/cmd`, including routine command payloads with
  `robot_id`, `p2map_id`, `regions`, and `params`, plus a last-command cache.
- Read-only livemap capture tool `tools/capture_livemap.py`: records state updates
  and `livemap/update` messages to JSONL, resolves the `irbtTopics` prefix per
  robot `svcDeplId`, and reports SUBACK denials. No robot commands are sent.
- Test support for the new components: mock MQTT broker, mock MQTT server, fault
  proxy, state-model fixtures, and tests for transport, state client, and discovery.

### Changed

- `roomba-v4 cloud-mqtt` now uses the typed state client and prints normalized
  state JSON instead of raw shadow notifications.
- Discovery now performs a bounded directed unicast sweep of the local `/24` when
  broadcast discovery receives no reply; explicit `--target` probing is unchanged.
- REST client usage is documented as per-robot via the deployment's
  `httpBaseAuth` endpoint and SigV4 with login Cognito credentials; `/v1/p2maps`
  and `/v1/{BLID}/missionhistory` were confirmed live with those credentials (the
  earlier elevated-role assumption in `docs/v4-api.md` did not hold for these
  reads).
- README rewritten around the validated v4 architecture: cloud-only X185040
  (`8883` returns RST), AWS IoT named shadows and `cmd` topic, SigV4 REST, pure-
  Python transport option, and capture tooling.

### Fixed

- V4 map capability: `Capabilities.persistent_maps` is now derived from
  `p2maps`/map entries and the active `p2map_id` rather than the legacy
  `cap.pmaps` flag, which remains unset on this firmware.
- Active map ID and version resolution across `pmaps`/`p2maps` entries and the
  last `start` command; target region IDs are extracted from `start` payloads.
- Discovery reply parsing now ignores non-matching packets without aborting the
  receive loop, and timeout handling is bounded by the caller's time budget.

### Notes

- `docs/v4-api.md` is kept as the original MITM capture reference. Some early
  conclusions in it about named shadows, cloud state availability, REST
  permissions, and local port 8883 have been superseded by live validation; this
  README and changelog describe v0.2.0 behaviour.
- Live observations confirmed phases `charge`, `run`, `padWash`, `hmPostMsn`, and
  `evac`. Mop/tank telemetry and live position are not fully available from the
  shadow stream in this release; see the README limitations section.
