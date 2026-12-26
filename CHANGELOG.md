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
- Repository (`kilianp07/roomba-v4`), Python package (`roomba_v4`), CLI
  (`roomba-v4`) and custom-repository URL are unchanged.

### Added

- Home Assistant custom integration (HACS custom repository, HA 2026.2.0+):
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
