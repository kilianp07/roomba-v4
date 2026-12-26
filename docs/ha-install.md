# Home Assistant — installing the `roomba_v4` integration

Home Assistant integration for Roomba robots that use the v4 cloud protocol
(e.g. Roomba Combo Max 705, model X185040). It talks to the iRobot cloud, so
an iRobot Home account is required.

## Requirements

- Home Assistant 2026.2.0 or newer (tested on 2026.2 and 2026.12).
- A working iRobot Home account (e-mail + password).
- The integration communicates with the iRobot cloud (MQTT over AWS IoT Core
  and a REST API). Internet access is required; there is no fully local mode
  at the moment.

## Installation

### Manual

1. Copy the `custom_components/roomba_v4` folder from this repository into
   your Home Assistant `/config/custom_components/` directory:

   ```bash
   cp -r custom_components/roomba_v4 /config/custom_components/
   ```

2. Restart Home Assistant (**Settings → System → Restart**).

3. Add the integration: **Settings → Devices & Services → Add integration**,
   search for **Roomba v4**.

4. Enter the e-mail address and password of the iRobot Home account.

5. If the account holds more than one robot, pick the robot to add from the
   list (one per BLID). To add another robot, repeat step 3.

### HACS (custom repository)

`hacs.json` and the integration metadata are provided, so the repository can
be added as a HACS custom repository (category: Integration).

One config entry controls exactly one robot: commands are never broadcast to
every robot on the account.

## What is exposed

- **Vacuum**: activity/state, battery, and basic commands (start, pause,
  resume, stop, return to dock, locate).
- **Sensors**: battery, phase/status, error, current mission.
- **Binary sensors**: cloud connection, stale state, bin present, and bin
  full when the robot reports a bin-full detector.
- **Selects**: cleaning mode and suction level (used at the next start).

## Known limitations

- **Cloud required**: on tested hardware (Combo Max 705, model X185040) the
  local MQTT port 8883 is closed (RST); state and commands go through the
  iRobot cloud.
- **Basic commands only**: start, stop, pause, resume, return to dock, locate.
  Cleaning by room and saved routines are not available yet.
- **No map entities yet**: maps and room names are not exposed as entities.
- **Model-dependent sensors**: a sensor is only created when the robot reports
  the underlying data (e.g. no bin-full sensor on robots without a bin-full
  detector).
- Account credentials are stored in the Home Assistant config entry; the
  per-robot credentials returned by the cloud are kept in memory only.

## Uninstalling

Remove the integration from **Devices & Services**, delete
`/config/custom_components/roomba_v4`, then restart Home Assistant.

---

This project is not affiliated with iRobot Corporation. “Roomba” and “iRobot”
are trademarks of their respective owners.
