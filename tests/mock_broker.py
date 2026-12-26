"""Tiny in-process MQTT 3.1.1 broker for offline loopback tests.

Implements just enough of the protocol for paho-mqtt: CONNECT/CONNACK,
SUBSCRIBE/SUBACK, PUBLISH (QoS 0/1), PING and DISCONNECT.  It exposes
recorded subscriptions/publishes and can push messages to connected clients.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable
from typing import Any


def encode_remaining_length(length: int) -> bytes:
    out = bytearray()
    while True:
        digit = length % 128
        length //= 128
        if length > 0:
            digit |= 0x80
        out.append(digit)
        if length == 0:
            return bytes(out)


def decode_remaining_length(buf: bytes) -> int:
    value = 0
    multiplier = 1
    for byte in buf:
        value += (byte & 0x7F) * multiplier
        if not byte & 0x80:
            return value
        multiplier *= 128
    raise ValueError("incomplete remaining length")


class MockMQTTBroker:
    def __init__(self) -> None:
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(8)
        self.port = self._listener.getsockname()[1]
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._accept_thread: threading.Thread | None = None
        self._connections: dict[int, dict[str, Any]] = {}
        self._next_conn_id = 1
        self.connection_count = 0
        self.subscriptions: list[tuple[int, str]] = []
        self.published: list[tuple[int, str, bytes]] = []
        self.on_publish: Callable[[dict[str, Any], str, bytes], None] | None = None

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> MockMQTTBroker:
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._accept_thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        try:
            self._listener.close()
        except OSError:
            pass
        with self._lock:
            connections = list(self._connections.values())
        for info in connections:
            info["alive"] = False
            try:
                info["sock"].shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                info["sock"].close()
            except OSError:
                pass
        if self._accept_thread is not None:
            self._accept_thread.join(timeout=1)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # -- accept / connection reader ---------------------------------------

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _addr = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            conn.settimeout(0.2)
            with self._lock:
                conn_id = self._next_conn_id
                self._next_conn_id += 1
                self.connection_count += 1
                info: dict[str, Any] = {
                    "id": conn_id,
                    "sock": conn,
                    "alive": True,
                    "send_lock": threading.Lock(),
                }
                self._connections[conn_id] = info
            threading.Thread(
                target=self._serve_connection, args=(info,), daemon=True
            ).start()

    def _serve_connection(self, info: dict[str, Any]) -> None:
        sock = info["sock"]
        buffer = b""
        try:
            while not self._stop.is_set() and info["alive"]:
                try:
                    data = sock.recv(4096)
                except TimeoutError:
                    continue
                except OSError:
                    break
                if not data:
                    break
                buffer += data
                while True:
                    packet = self._extract_packet(buffer)
                    if packet is None:
                        break
                    first_byte, body, buffer = packet
                    packet_type = first_byte >> 4
                    if packet_type == 1:  # CONNECT
                        self._send(info, b"\x20\x02\x00\x00")
                    elif packet_type == 8:  # SUBSCRIBE
                        self._handle_subscribe(info, body)
                    elif packet_type == 3:  # PUBLISH
                        self._handle_publish(info, first_byte, body)
                    elif packet_type == 12:  # PINGREQ
                        self._send(info, b"\xd0\x00")
                    elif packet_type == 14:  # DISCONNECT
                        return
        finally:
            info["alive"] = False
            with self._lock:
                self._connections.pop(info["id"], None)
            try:
                sock.close()
            except OSError:
                pass

    @staticmethod
    def _extract_packet(buffer: bytes) -> tuple[int, bytes, bytes] | None:
        if len(buffer) < 2:
            return None
        multiplier = 1
        remaining = 0
        idx = 1
        while True:
            if idx >= len(buffer):
                return None
            byte = buffer[idx]
            idx += 1
            remaining += (byte & 0x7F) * multiplier
            if not byte & 0x80:
                break
            multiplier *= 128
            if multiplier > 128**4:
                raise ValueError("malformed remaining length")
        end = idx + remaining
        if len(buffer) < end:
            return None
        return buffer[0], buffer[idx:end], buffer[end:]

    def _handle_subscribe(self, info: dict[str, Any], body: bytes) -> None:
        packet_id = body[:2]
        rest = body[2:]
        topics: list[str] = []
        idx = 0
        while idx + 2 <= len(rest):
            topic_len = int.from_bytes(rest[idx : idx + 2], "big")
            idx += 2
            topic = rest[idx : idx + topic_len].decode("utf-8")
            idx += topic_len + 1  # skip requested QoS
            topics.append(topic)
        with self._lock:
            self.subscriptions.extend((info["id"], topic) for topic in topics)
        payload = packet_id + bytes([0x00] * len(topics))
        self._send(
            info,
            b"\x90" + encode_remaining_length(len(payload)) + payload,
        )

    def _handle_publish(
        self, info: dict[str, Any], first_byte: int, body: bytes
    ) -> None:
        qos = (first_byte >> 1) & 0x03
        topic_len = int.from_bytes(body[:2], "big")
        topic = body[2 : 2 + topic_len].decode("utf-8")
        idx = 2 + topic_len
        packet_id = b""
        if qos > 0:
            packet_id = body[idx : idx + 2]
            idx += 2
        payload = body[idx:]
        with self._lock:
            self.published.append((info["id"], topic, payload))
        if qos == 1:
            self._send(
                info,
                b"\x40" + encode_remaining_length(len(packet_id)) + packet_id,
            )
        callback = self.on_publish
        if callback is not None:
            callback(info, topic, payload)

    # -- outbound messages -------------------------------------------------

    def _send(self, info: dict[str, Any], packet: bytes) -> None:
        with info["send_lock"]:
            if not info["alive"]:
                return
            try:
                info["sock"].sendall(packet)
            except OSError:
                info["alive"] = False

    def send_publish(
        self,
        topic: str,
        payload: bytes | str,
        info: dict[str, Any] | None = None,
    ) -> None:
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        topic_bytes = topic.encode("utf-8")
        body = len(topic_bytes).to_bytes(2, "big") + topic_bytes + payload
        packet = b"\x30" + encode_remaining_length(len(body)) + body
        with self._lock:
            targets = [info] if info is not None else list(self._connections.values())
        for target in targets:
            self._send(target, packet)

    def drop_connections(self) -> None:
        """Abruptly close all client sockets to trigger reconnect logic."""

        with self._lock:
            connections = list(self._connections.values())
        for info in connections:
            info["alive"] = False
            try:
                info["sock"].shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                info["sock"].close()
            except OSError:
                pass
        with self._lock:
            self._connections.clear()

    # -- inspection helpers ------------------------------------------------

    def subscribed_topics(self) -> list[str]:
        with self._lock:
            return [topic for _conn_id, topic in self.subscriptions]

    def published_topics(self) -> list[str]:
        with self._lock:
            return [topic for _conn_id, topic, _payload in self.published]

    def wait_for(self, predicate: Callable[[], bool], timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return predicate()
