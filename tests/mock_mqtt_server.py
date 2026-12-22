"""Loopback TLS 1.2 + MQTT 3.1.1 mock server for offline transport tests.

All listening sockets bind to 127.0.0.1 only. The server implements just the
MQTT subset used by the robot: CONNECT/CONNACK, SUBSCRIBE/SUBACK, PUBLISH
QoS 0/1, PUBACK, PINGREQ/PINGRESP, and DISCONNECT.
"""

from __future__ import annotations

import contextlib
import socket
import ssl
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def ensure_certs(directory: Path) -> tuple[str, str]:
    """Create a self-signed RSA cert/key for the loopback server."""
    cert = directory / "server.crt"
    key = directory / "server.key"
    if cert.exists() and key.exists():
        return str(cert), str(key)
    directory.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "365",
            "-subj",
            "/CN=roomba-loopback",
            "-addext",
            "subjectAltName=IP:127.0.0.1,DNS:localhost",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return str(cert), str(key)


def encode_remaining_length(length: int) -> bytes:
    out = bytearray()
    while True:
        digit = length % 128
        length //= 128
        if length:
            digit |= 0x80
        out.append(digit)
        if not length:
            return bytes(out)


def decode_remaining_length(
    data: bytes | bytearray, offset: int = 0
) -> tuple[int, int] | None:
    multiplier = 1
    value = 0
    pos = offset
    for _ in range(4):
        if pos >= len(data):
            return None
        byte = data[pos]
        pos += 1
        value += (byte & 0x7F) * multiplier
        if not (byte & 0x80):
            return value, pos - offset
        multiplier *= 128
    raise ValueError("malformed MQTT remaining length")


def encode_string(value: str | bytes) -> bytes:
    raw = value.encode() if isinstance(value, str) else bytes(value)
    return len(raw).to_bytes(2, "big") + raw


def build_publish(
    topic: str,
    payload: str | bytes,
    qos: int = 0,
    packet_id: int | None = None,
    retain: bool = False,
) -> bytes:
    data = payload.encode() if isinstance(payload, str) else bytes(payload)
    body = bytearray(encode_string(topic))
    if qos > 0:
        if packet_id is None:
            raise ValueError("packet_id required for QoS > 0")
        body += packet_id.to_bytes(2, "big")
    body += data
    first = 0x30 | ((qos & 0x03) << 1) | (0x01 if retain else 0)
    return bytes([first]) + encode_remaining_length(len(body)) + bytes(body)


def build_puback(packet_id: int) -> bytes:
    return b"\x40\x02" + packet_id.to_bytes(2, "big")


def parse_publish(first_byte: int, body: bytes) -> tuple[str, bytes, int | None, int]:
    qos = (first_byte >> 1) & 0x03
    topic_len = int.from_bytes(body[0:2], "big")
    topic = body[2 : 2 + topic_len].decode("utf-8", errors="replace")
    pos = 2 + topic_len
    packet_id = None
    if qos > 0:
        packet_id = int.from_bytes(body[pos : pos + 2], "big")
        pos += 2
    return topic, body[pos:], packet_id, qos


@dataclass
class RawPacket:
    first_byte: int
    body: bytes

    @property
    def packet_type(self) -> int:
        return self.first_byte >> 4

    @property
    def flags(self) -> int:
        return self.first_byte & 0x0F


class PacketReader:
    def __init__(self, stream: ssl.SSLSocket):
        self.stream = stream
        self._buffer = bytearray()

    def read_packet(self) -> RawPacket:
        while True:
            parsed = self._try_parse()
            if parsed is not None:
                return parsed
            chunk = self.stream.recv(4096)
            if not chunk:
                raise EOFError("client closed connection")
            self._buffer += chunk

    def _try_parse(self) -> RawPacket | None:
        if len(self._buffer) < 2:
            return None
        decoded = decode_remaining_length(self._buffer, 1)
        if decoded is None:
            return None
        remaining, consumed = decoded
        total = 1 + consumed + remaining
        if len(self._buffer) < total:
            return None
        first = self._buffer[0]
        body = bytes(self._buffer[1 + consumed : total])
        del self._buffer[:total]
        return RawPacket(first, body)


@dataclass
class SessionRecord:
    connect: dict[str, Any] = field(default_factory=dict)
    subscriptions: list[tuple[str, int]] = field(default_factory=list)
    published: list[dict[str, Any]] = field(default_factory=list)
    pubacks: list[int] = field(default_factory=list)
    pings: int = 0
    disconnected: bool = False
    errors: list[str] = field(default_factory=list)


@dataclass
class _ActiveConnection:
    stream: ssl.SSLSocket
    send_lock: threading.Lock
    record: SessionRecord


class MQTTTLSServer:
    """Loopback TLS 1.2 MQTT broker for transport tests."""

    def __init__(self, certfile: str, keyfile: str, connack_code: int = 0):
        self.connack_code = connack_code
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(certfile, keyfile)
        self.ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        self.ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        self.ctx.set_ciphers("ECDHE-RSA-AES256-GCM-SHA384")
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(32)
        self._srv.settimeout(0.2)
        self.port = self._srv.getsockname()[1]
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self.sessions: list[SessionRecord] = []
        self._active: list[_ActiveConnection] = []
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with contextlib.suppress(OSError):
            self._srv.close()
        self.close_active()
        self._thread.join(timeout=1.0)

    def clear_sessions(self) -> None:
        with self._lock:
            self.sessions.clear()

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "connect": dict(session.connect),
                    "subscriptions": list(session.subscriptions),
                    "published": [dict(item) for item in session.published],
                    "pubacks": list(session.pubacks),
                    "pings": session.pings,
                    "disconnected": session.disconnected,
                    "errors": list(session.errors),
                }
                for session in self.sessions
            ]

    def wait_for_session(
        self, index: int = 0, timeout: float = 3.0
    ) -> dict[str, Any] | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            snapshot = self.snapshot()
            if index < len(snapshot) and snapshot[index]["connect"]:
                return snapshot[index]
            time.sleep(0.01)
        return None

    def send_chunks(self, chunks: list[bytes], delay: float = 0.02) -> None:
        """Send raw bytes to the newest active connection in chunks."""
        with self._lock:
            active = list(self._active)
        if not active:
            raise RuntimeError("no active MQTT connection")
        conn = active[-1]
        with conn.send_lock:
            for chunk in chunks:
                conn.stream.sendall(chunk)
                if delay > 0:
                    time.sleep(delay)

    def push_publish(
        self,
        topic: str,
        payload: str | bytes,
        qos: int = 0,
        packet_id: int | None = None,
    ) -> None:
        self.send_chunks(
            [build_publish(topic, payload, qos=qos, packet_id=packet_id)],
            delay=0,
        )

    def close_active(self) -> None:
        with self._lock:
            active = list(self._active)
        for conn in active:
            with conn.send_lock, contextlib.suppress(OSError):
                conn.stream.shutdown(socket.SHUT_RDWR)

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                raw, _ = self._srv.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._handle, args=(raw,), daemon=True).start()

    def _handle(self, raw: socket.socket) -> None:
        record = SessionRecord()
        with self._lock:
            self.sessions.append(record)
        stream: ssl.SSLSocket | None = None
        active: _ActiveConnection | None = None
        try:
            raw.settimeout(10.0)
            stream = self.ctx.wrap_socket(raw, server_side=True)
            active = _ActiveConnection(stream, threading.Lock(), record)
            with self._lock:
                self._active.append(active)
            self._serve(active)
        except (OSError, EOFError, ValueError) as exc:
            with self._lock:
                record.errors.append(f"{type(exc).__name__}: {exc}")
        finally:
            if active is not None:
                with self._lock, contextlib.suppress(ValueError):
                    self._active.remove(active)
            try:
                if stream is not None:
                    stream.close()
                else:
                    raw.close()
            except OSError:
                pass

    def _send(self, conn: _ActiveConnection, data: bytes) -> None:
        with conn.send_lock:
            conn.stream.sendall(data)

    def _serve(self, conn: _ActiveConnection) -> None:
        record = conn.record
        reader = PacketReader(conn.stream)
        while True:
            packet = reader.read_packet()
            ptype = packet.packet_type
            body = packet.body
            if ptype == 1:  # CONNECT
                connect = self._parse_connect(body)
                with self._lock:
                    record.connect = connect
                code = self.connack_code
                self._send(conn, bytes([0x20, 0x02, 0x00, code]))
                if code != 0:
                    return
            elif ptype == 8:  # SUBSCRIBE
                pid = int.from_bytes(body[0:2], "big")
                pos = 2
                granted: list[int] = []
                parsed_topics: list[tuple[str, int]] = []
                while pos < len(body):
                    length = int.from_bytes(body[pos : pos + 2], "big")
                    pos += 2
                    topic = body[pos : pos + length].decode()
                    pos += length
                    qos = body[pos] & 0x03
                    pos += 1
                    parsed_topics.append((topic, qos))
                    granted.append(qos)
                with self._lock:
                    record.subscriptions.extend(parsed_topics)
                payload = (
                    bytes([0x90, 2 + len(granted)])
                    + pid.to_bytes(2, "big")
                    + bytes(granted)
                )
                self._send(conn, payload)
            elif ptype == 3:  # PUBLISH
                topic, payload, pid, qos = parse_publish(packet.first_byte, body)
                with self._lock:
                    record.published.append(
                        {
                            "topic": topic,
                            "payload": payload.decode(errors="replace"),
                            "qos": qos,
                            "packet_id": pid,
                            "retain": bool(packet.flags & 0x01),
                        }
                    )
                if qos == 1 and pid is not None:
                    self._send(conn, build_puback(pid))
            elif ptype == 4:  # PUBACK
                if len(body) >= 2:
                    pid = int.from_bytes(body[:2], "big")
                    with self._lock:
                        record.pubacks.append(pid)
            elif ptype == 12:  # PINGREQ
                with self._lock:
                    record.pings += 1
                self._send(conn, b"\xd0\x00")
            elif ptype == 14:  # DISCONNECT
                with self._lock:
                    record.disconnected = True
                return
            else:
                with self._lock:
                    record.errors.append(f"unexpected packet type {ptype}")
                return

    @staticmethod
    def _parse_connect(body: bytes) -> dict[str, Any]:
        pos = 0
        proto_len = int.from_bytes(body[pos : pos + 2], "big")
        pos += 2
        proto = body[pos : pos + proto_len].decode()
        pos += proto_len
        level = body[pos]
        flags = body[pos + 1]
        keepalive = int.from_bytes(body[pos + 2 : pos + 4], "big")
        pos += 4

        def read_str() -> str:
            nonlocal pos
            length = int.from_bytes(body[pos : pos + 2], "big")
            pos += 2
            value = body[pos : pos + length].decode()
            pos += length
            return value

        client_id = read_str()
        username = read_str()
        password = read_str()
        return {
            "protocol": proto,
            "level": level,
            "flags": flags,
            "keepalive": keepalive,
            "client_id": client_id,
            "username": username,
            "password": password,
        }
