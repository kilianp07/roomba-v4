"""Discover Roomba robots on the local network via UDP port 5678."""

import json
import socket
import struct
import time

DISCOVERY_PORT = 5678
DISCOVERY_PACKET = b"irobotmcs"
MAX_SWEEP_TIMEOUT = 2.0


def _get_local_ipv4() -> str | None:
    """Return the local IPv4 address used for outbound traffic (no packets sent)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # Connect to a public IP (no traffic sent) to find local address
        sock.connect(("8.8.8.8", 80))
        local_ip = sock.getsockname()[0]
    except (OSError, IndexError, TypeError):
        return None
    finally:
        sock.close()
    parts = str(local_ip).split(".")
    if len(parts) != 4 or not all(
        part.isdigit() and 0 <= int(part) <= 255 for part in parts
    ):
        return None
    return str(local_ip)


def _get_subnet_broadcast() -> str | None:
    """Derive the subnet broadcast address from the default route interface."""
    local_ip = _get_local_ipv4()
    if local_ip is None:
        return None
    # Assume /24 — covers the vast majority of home networks
    parts = local_ip.split(".")
    parts[3] = "255"
    return ".".join(parts)


def _sweep_targets(subnet_broadcast: str) -> list[str]:
    """Return all host addresses in the /24 containing *subnet_broadcast*."""
    parts = subnet_broadcast.split(".")
    if len(parts) != 4 or not all(
        part.isdigit() and 0 <= int(part) <= 255 for part in parts
    ):
        return []
    prefix = ".".join(parts[:3])
    return [f"{prefix}.{host}" for host in range(1, 255)]


def _collect_responses(
    sock: socket.socket,
    wait: float,
    seen: set[str],
    robots: list[dict],
) -> None:
    """Read discovery replies for at most *wait* seconds."""
    deadline = time.monotonic() + max(0.0, wait)
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        sock.settimeout(remaining)
        try:
            data, addr = sock.recvfrom(4096)
        except OSError:
            return
        if addr[0] in seen:
            continue
        seen.add(addr[0])
        robot = _parse_discovery(data, addr[0])
        if robot:
            robots.append(robot)


def discover(timeout: float = 5.0, target: str | None = None) -> list[dict]:
    """Send iRobot discovery packet and collect responses.

    Args:
        timeout: Overall time budget in seconds.  When no explicit *target* is
                given, part of it is reserved for a directed unicast /24 sweep.
        target: IP or broadcast address to probe. If None, tries subnet
                broadcast then falls back to 255.255.255.255 and, if nothing
                replies, a bounded directed unicast sweep of the local /24.

    Returns a list of dicts with robot info (ip, blid, hostname, firmware, sku, etc).
    """
    timeout = max(0.0, float(timeout))
    robots: list[dict] = []
    seen: set[str] = set()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

    try:
        subnet_bc: str | None = None
        if target:
            targets = [target]
        else:
            subnet_bc = _get_subnet_broadcast()
            targets = []
            if subnet_bc:
                targets.append(subnet_bc)
            targets.append("255.255.255.255")

        for addr in targets:
            try:
                sock.sendto(DISCOVERY_PACKET, (addr, DISCOVERY_PORT))
            except OSError:
                continue

        sweep_budget = 0.0
        if target is None and subnet_bc and timeout > 0:
            sweep_budget = min(timeout / 2.0, MAX_SWEEP_TIMEOUT)
        broadcast_wait = max(0.0, timeout - sweep_budget)

        _collect_responses(sock, broadcast_wait, seen, robots)

        if target is None and subnet_bc and not robots and sweep_budget > 0:
            for addr in _sweep_targets(subnet_bc):
                try:
                    sock.sendto(DISCOVERY_PACKET, (addr, DISCOVERY_PORT))
                except OSError:
                    continue
            _collect_responses(sock, sweep_budget, seen, robots)
    finally:
        sock.close()

    return robots


def _parse_discovery(data: bytes, ip: str) -> dict | None:
    """Parse the iRobot discovery response."""
    try:
        # Response format: 2-byte length prefix, then JSON
        if len(data) < 2:
            return None

        # Try raw JSON first (some robots send plain JSON)
        try:
            info = json.loads(data)
        except (json.JSONDecodeError, UnicodeDecodeError):
            # Try with 2-byte length prefix
            length = struct.unpack(">H", data[:2])[0]
            info = json.loads(data[2 : 2 + length])

        return {
            "ip": ip,
            "hostname": info.get("hostname", ""),
            "robotname": info.get("robotname", ""),
            "firmware": info.get("sw", ""),
            "sku": info.get("sku", ""),
            "blid": _extract_blid(info),
            "mac": info.get("mac", ""),
        }
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, struct.error):
        return None


def _extract_blid(info: dict) -> str:
    """Extract BLID from discovery info."""
    hostname = info.get("hostname", "")
    # BLID is usually in the hostname: iRobot-BLID or Roomba-BLID
    for prefix in ("iRobot-", "Roomba-"):
        if hostname.startswith(prefix):
            return hostname[len(prefix) :]
    return hostname
