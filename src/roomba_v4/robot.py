"""High-level Roomba v4 robot control."""

import json
import time

from .bridge import Bridge
from .transport import RobotTransport


class Robot:
    """Control a Roomba v4 robot via the C bridge or pure-Python transport."""

    def __init__(
        self,
        ip: str,
        blid: str,
        password: str,
        transport: str = "bridge",
        port: int = 8883,
    ):
        self.ip = ip
        self.blid = blid
        self.password = password
        self.port = port
        mode = transport.lower() if isinstance(transport, str) else ""
        if mode in ("bridge", "c"):
            self._transport_mode = "bridge"
            self._bridge = Bridge()
            self._transport = None
        elif mode in ("python", "py", "pure-python"):
            self._transport_mode = "python"
            self._bridge = None
            self._transport = None
        else:
            raise ValueError("transport must be 'bridge' (default) or 'python'")
        self._connected = False

    def connect(self):
        """Start the transport and connect to the robot."""
        if self._transport_mode == "python":
            kwargs: dict[str, object] = {}
            if self.port != 8883:
                kwargs["port"] = self.port
            transport = RobotTransport(self.ip, self.blid, self.password, **kwargs)
            try:
                transport.connect()
            except (ConnectionError, OSError, TimeoutError, ValueError) as exc:
                transport.disconnect()
                raise ConnectionError(f"Failed to connect: {exc}") from exc
            self._transport = transport
            self._connected = True

            # Subscribe to all topics for any state updates
            transport.subscribe("#", qos=1)
            shadow_topic = f"$aws/things/{self.blid}/#"
            transport.subscribe(shadow_topic, qos=1)
            return

        self._bridge.start()
        resp = self._bridge.send(f"CONNECT {self.ip} {self.blid} {self.password}")
        if not resp.startswith("OK"):
            raise ConnectionError(f"Failed to connect: {resp}")
        self._connected = True

        # Subscribe to all topics for any state updates
        self._bridge.send("SUB #")
        shadow_topic = f"$aws/things/{self.blid}/#"
        self._bridge.send(f"SUB {shadow_topic}")

    def disconnect(self):
        """Disconnect from the robot."""
        if self._transport is not None:
            self._transport.disconnect()
            self._transport = None
        if self._bridge is not None:
            self._bridge.stop()
        self._connected = False

    def _send_command(self, command: str, **extra):
        """Send a command to the robot on the 'cmd' topic."""
        if not self._connected:
            raise ConnectionError("Not connected")
        payload = {
            "command": command,
            "time": int(time.time()),
            "initiator": "localApp",
            **extra,
        }
        if self._transport is not None:
            future = self._transport.publish("cmd", json.dumps(payload), qos=0)
            if hasattr(future, "result"):
                try:
                    timeout = getattr(self._transport, "timeout", 5.0) + 2.0
                    future.result(timeout=timeout)
                except (ConnectionError, TimeoutError) as exc:
                    raise ConnectionError(f"Failed to send command: {exc}") from exc
            return
        self._bridge.send(f"PUB cmd {json.dumps(payload)}")

    def start(self, mop: bool = False, wetness: int = 2):
        """Start a cleaning mission.

        Args:
            mop: Enable mopping (vacuum + mop). Default: vacuum only.
            wetness: Mop pad wetness 1=eco, 2=normal, 3=max. Only used if mop=True.
        """
        params = {}
        if mop:
            params["operatingMode"] = 6
            params["padWetness"] = {"disposable": wetness, "reusable": wetness}
        else:
            params["operatingMode"] = 2
        self._send_command("start", params=params)

    def stop(self):
        """Stop the current mission."""
        self._send_command("stop")

    def dock(self):
        """Send the robot back to its dock."""
        self._send_command("dock")

    def pause(self):
        """Pause the current mission."""
        self._send_command("pause")

    def resume(self):
        """Resume a paused mission."""
        self._send_command("resume")

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *args):
        self.disconnect()

    def __repr__(self):
        return f"Robot(ip={self.ip!r}, blid={self.blid[:8]}...)"
