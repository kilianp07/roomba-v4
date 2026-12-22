"""Offline loopback tests for roomba_v4.transport and Robot python mode.

All sockets bind/connect to 127.0.0.1 only. No real robot, LAN, or real
credentials are used.
"""

from __future__ import annotations

import contextlib
import json
import socket
import threading
import time
from concurrent.futures import Future
from typing import Any

import pytest

from roomba_v4.robot import Robot
from roomba_v4.transport import (
    PacketReader,
    RobotTransport,
    TransportError,
    build_publish,
    decode_remaining_length,
    encode_remaining_length,
)
from tests.mock_fault_proxy import FaultProxy
from tests.mock_mqtt_server import MQTTTLSServer, ensure_certs

BLID = "TESTBLID"
PASSWORD = ":1:test:secret"


def wait_until(predicate: Any, timeout: float = 3.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


class FakeChunkStream:
    def __init__(self, chunks: list[bytes]):
        self._chunks = list(chunks)

    def recv(self, size: int) -> bytes:
        if not self._chunks:
            return b""
        return self._chunks.pop(0)


class TestCodec:
    def test_remaining_length_roundtrip(self):
        for length in (0, 1, 127, 128, 16383, 16384, 2_097_151):
            encoded = encode_remaining_length(length)
            assert decode_remaining_length(encoded) == (length, len(encoded))

    def test_packet_reader_reassembles_fragments(self):
        packet0 = build_publish("state", '{"state":"ready"}', qos=0)
        packet1 = build_publish("state", '{"state":"docked"}', qos=1, packet_id=9)
        stream = FakeChunkStream([packet0[:3], packet0[3:] + packet1[:4], packet1[4:]])
        reader = PacketReader(stream)
        first = reader.read_packet()
        second = reader.read_packet()
        assert first.packet_type == 3
        assert second.packet_type == 3
        assert second.flags == 0x02


@pytest.fixture(scope="session")
def certs(tmp_path_factory: pytest.TempPathFactory) -> tuple[str, str]:
    return ensure_certs(tmp_path_factory.mktemp("certs"))


@pytest.fixture
def server(certs: tuple[str, str]):
    srv = MQTTTLSServer(*certs)
    srv.start()
    try:
        yield srv
    finally:
        srv.stop()


@pytest.fixture
def make_transport(server: MQTTTLSServer):
    created: list[RobotTransport] = []

    def _make(port: int | None = None, **kwargs: Any) -> RobotTransport:
        kwargs.setdefault("timeout", 2.0)
        kwargs.setdefault("reconnect_delay", 0.05)
        kwargs.setdefault("max_reconnect_delay", 0.2)
        transport = RobotTransport(
            "127.0.0.1",
            BLID,
            PASSWORD,
            port=server.port if port is None else port,
            **kwargs,
        )
        created.append(transport)
        return transport

    yield _make
    for transport in created:
        transport.disconnect()


class TestConnect:
    def test_connect_wire_fields_and_clean_disconnect(
        self, server: MQTTTLSServer, make_transport: Any
    ):
        transport = make_transport()
        assert transport.connect(timeout=3) is transport
        assert transport.connected

        session = server.wait_for_session(0, timeout=2.0)
        assert session is not None
        connect = session["connect"]
        assert connect["protocol"] == "MQTT"
        assert connect["level"] == 4
        assert connect["flags"] == 0xC2
        assert connect["keepalive"] == 30
        assert connect["client_id"] == BLID
        assert connect["username"] == BLID
        assert connect["password"] == PASSWORD

        transport.disconnect()
        assert not transport.connected
        assert wait_until(lambda: server.snapshot()[0]["disconnected"])
        assert transport._worker is None or not transport._worker.is_alive()

    def test_connect_non_blocking_start_and_context_manager(self, make_transport: Any):
        transport = make_transport()
        started = time.monotonic()
        assert transport.connect(wait=False) is transport
        assert time.monotonic() - started < 0.5
        assert transport.wait_connected(timeout=3.0) is True

        transport.disconnect()
        with make_transport() as managed:
            assert managed.connected
        assert not managed.connected

    def test_disconnect_is_idempotent_and_publish_requires_running(
        self, make_transport: Any
    ):
        transport = make_transport()
        with pytest.raises(TransportError, match="not running"):
            transport.publish("cmd", "{}")
        transport.disconnect()
        transport.disconnect()
        assert not transport.connected

    def test_disconnect_interrupts_stalled_handshake(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(0.2)
        port = listener.getsockname()[1]
        accepted = threading.Event()
        stop = threading.Event()
        connections: list[socket.socket] = []

        def accept_loop() -> None:
            while not stop.is_set():
                try:
                    conn, _ = listener.accept()
                except TimeoutError:
                    continue
                except OSError:
                    return
                connections.append(conn)
                accepted.set()

        thread = threading.Thread(target=accept_loop, daemon=True)
        thread.start()
        transport = RobotTransport(
            "127.0.0.1",
            BLID,
            PASSWORD,
            port=port,
            timeout=5.0,
            reconnect=False,
        )
        try:
            transport.connect(wait=False)
            assert accepted.wait(timeout=2.0)
            started = time.monotonic()
            transport.disconnect(timeout=1.5)
            assert time.monotonic() - started < 1.0
            assert not transport.connected
        finally:
            transport.disconnect()
            stop.set()
            with contextlib.suppress(OSError):
                listener.close()
            for conn in connections:
                with contextlib.suppress(OSError):
                    conn.close()
            thread.join(timeout=1.0)

    def test_connack_refusal_raises_and_stops_worker(self, certs: tuple[str, str]):
        refused = MQTTTLSServer(*certs, connack_code=5)
        refused.start()
        transport = RobotTransport(
            "127.0.0.1",
            BLID,
            PASSWORD,
            port=refused.port,
            timeout=1.0,
            reconnect=False,
        )
        try:
            with pytest.raises(TransportError, match="Failed to connect"):
                transport.connect(timeout=2.0)
            assert not transport.connected
            assert wait_until(
                lambda: transport._worker is None or not transport._worker.is_alive()
            )
        finally:
            transport.disconnect()
            refused.stop()


class TestSigalgs:
    def test_ctypes_forces_pkcs1_sigalgs_through_fault_proxy(
        self, certs: tuple[str, str]
    ):
        srv = MQTTTLSServer(*certs)
        srv.start()
        proxy = FaultProxy("127.0.0.1", srv.port)
        proxy.start()
        transport = RobotTransport(
            "127.0.0.1",
            BLID,
            PASSWORD,
            port=proxy.port,
            timeout=3.0,
            reconnect=False,
        )
        try:
            transport.connect(timeout=3.0)
            event = proxy.wait_for_event(timeout=2.0)
            assert event is not None
            assert event["sigalg"] == 0x0401
            assert event["sigalg_name"] == "rsa_pkcs1_sha256"
            assert event["corrupted_pss_signature"] is False

            published = transport.publish("cmd", '{"command":"start"}', qos=0)
            assert published.result(timeout=2.0) is True
            assert wait_until(
                lambda: srv.snapshot() and len(srv.snapshot()[0]["published"]) == 1
            )
            assert srv.snapshot()[0]["published"][0]["topic"] == "cmd"
        finally:
            transport.disconnect()
            proxy.stop()
            srv.stop()


class TestPubSubPing:
    def test_subscribe_and_publish_qos0_qos1(
        self, server: MQTTTLSServer, make_transport: Any
    ):
        transport = make_transport()
        transport.connect(timeout=3)

        assert transport.subscribe("state", qos=1).result(timeout=2) == 1
        assert wait_until(
            lambda: (
                server.snapshot()
                and ("state", 1) in server.snapshot()[0]["subscriptions"]
            )
        )

        fut0 = transport.publish("cmd", '{"command":"start"}', qos=0)
        assert fut0.result(timeout=2) is True
        fut1 = transport.publish("cmd", '{"command":"dock"}', qos=1)
        assert fut1.result(timeout=2) is True

        assert wait_until(
            lambda: server.snapshot() and len(server.snapshot()[0]["published"]) == 2
        )
        published = server.snapshot()[0]["published"]
        assert published[0] == {
            "topic": "cmd",
            "payload": '{"command":"start"}',
            "qos": 0,
            "packet_id": None,
            "retain": False,
        }
        assert published[1]["topic"] == "cmd"
        assert published[1]["qos"] == 1
        assert published[1]["packet_id"] is not None
        assert published[1]["payload"] == '{"command":"dock"}'

    def test_subscribe_multiple_topics(
        self, server: MQTTTLSServer, make_transport: Any
    ):
        transport = make_transport()
        transport.connect(timeout=3)
        assert transport.subscribe(["cmd", "state"], qos=1).result(timeout=2) == [1, 1]
        assert wait_until(
            lambda: (
                server.snapshot()
                and ("cmd", 1) in server.snapshot()[0]["subscriptions"]
                and ("state", 1) in server.snapshot()[0]["subscriptions"]
            )
        )

    def test_ping_and_automatic_keepalive(
        self, server: MQTTTLSServer, make_transport: Any
    ):
        transport = make_transport(ping_interval=0.1)
        transport.connect(timeout=3)
        assert transport.ping().result(timeout=2) is True
        assert wait_until(
            lambda: server.snapshot() and server.snapshot()[0]["pings"] >= 2,
            timeout=3.0,
        )

    def test_inbound_publish_fragmented_coalesced_and_callback(
        self, server: MQTTTLSServer, make_transport: Any
    ):
        transport = make_transport()
        transport.connect(timeout=3)
        assert transport.subscribe("state", qos=1).result(timeout=2) == 1

        packet0 = build_publish("state", '{"state":"ready"}', qos=0)
        packet1 = build_publish("state", '{"state":"docked"}', qos=1, packet_id=77)
        server.send_chunks([packet0 + packet1[:5], packet1[5:]], delay=0.02)

        message0 = transport.get_message(timeout=2.0)
        message1 = transport.get_message(timeout=2.0)
        assert message0 is not None
        assert message0["topic"] == "state"
        assert message0["payload"] == b'{"state":"ready"}'
        assert message0["qos"] == 0
        assert message1 is not None
        assert message1["payload"] == b'{"state":"docked"}'
        assert message1["qos"] == 1
        assert message1["packet_id"] == 77
        assert wait_until(
            lambda: server.snapshot() and 77 in server.snapshot()[0]["pubacks"]
        )

        seen: list[tuple[str, bytes, int]] = []
        transport.set_on_message(
            lambda topic, payload, qos: seen.append((topic, payload, qos))
        )
        server.push_publish("state", b"\x00\x01", qos=0)
        queued = transport.get_message(timeout=2.0)
        assert queued is not None
        assert queued["payload"] == b"\x00\x01"
        assert wait_until(lambda: seen == [("state", b"\x00\x01", 0)])
        assert transport.get_message(timeout=0.01) is None


class TestNonBlockingAndConcurrency:
    def test_publish_returns_future_immediately_and_thread_safe(
        self, server: MQTTTLSServer, make_transport: Any
    ):
        transport = make_transport()
        transport.connect(timeout=3)

        started = time.monotonic()
        first = transport.publish("cmd", "first", qos=0)
        elapsed = time.monotonic() - started
        assert isinstance(first, Future)
        assert elapsed < 0.25
        assert first.result(timeout=2) is True

        count = 24
        barrier = threading.Barrier(count)
        futures: list[Future[Any]] = []
        errors: list[BaseException] = []
        lock = threading.Lock()

        def worker(index: int) -> None:
            try:
                barrier.wait(timeout=2)
                future = transport.publish("cmd", f"msg-{index}", qos=0)
                with lock:
                    futures.append(future)
            except BaseException as exc:  # noqa: BLE001 - test capture
                with lock:
                    errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(i,), daemon=True)
            for i in range(count)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=3)

        assert errors == []
        assert len(futures) == count
        for future in futures:
            assert future.result(timeout=3) is True

        assert wait_until(
            lambda: (
                server.snapshot()
                and len(server.snapshot()[0]["published"]) == count + 1
            ),
            timeout=5.0,
        )
        payloads = {item["payload"] for item in server.snapshot()[0]["published"]}
        assert {f"msg-{i}" for i in range(count)} <= payloads


class TestReconnect:
    def test_reconnect_resubscribes_and_keeps_working(
        self, server: MQTTTLSServer, make_transport: Any
    ):
        transport = make_transport(reconnect=True)
        transport.connect(timeout=3)
        assert transport.subscribe("cmd", qos=1).result(timeout=2) == 1
        assert transport.publish("cmd", "one", qos=0).result(timeout=2) is True
        assert wait_until(
            lambda: server.snapshot() and len(server.snapshot()[0]["published"]) == 1
        )

        server.close_active()
        second = server.wait_for_session(1, timeout=3.0)
        assert second is not None
        assert wait_until(
            lambda: (
                transport.connected
                and len(server.snapshot()) >= 2
                and ("cmd", 1) in server.snapshot()[1]["subscriptions"]
            ),
            timeout=3.0,
        )
        assert transport.publish("cmd", "two", qos=0).result(timeout=3) is True
        assert wait_until(
            lambda: (
                len(server.snapshot()) >= 2
                and len(server.snapshot()[1]["published"]) == 1
                and server.snapshot()[1]["published"][0]["payload"] == "two"
            ),
            timeout=3.0,
        )


class TestRobotPythonTransport:
    def test_robot_python_transport_commands(self, server: MQTTTLSServer):
        robot = Robot(
            "127.0.0.1",
            BLID,
            PASSWORD,
            transport="python",
            port=server.port,
        )
        try:
            robot.connect()
            assert robot._connected
            robot.start(mop=True, wetness=3)
            robot.dock()
            assert wait_until(
                lambda: (
                    server.snapshot() and len(server.snapshot()[0]["published"]) >= 2
                ),
                timeout=3.0,
            )
        finally:
            robot.disconnect()

        assert not robot._connected
        published = server.snapshot()[0]["published"]
        start_payload = json.loads(published[0]["payload"])
        assert start_payload["command"] == "start"
        assert start_payload["initiator"] == "localApp"
        assert start_payload["params"]["operatingMode"] == 6
        assert start_payload["params"]["padWetness"] == {
            "disposable": 3,
            "reusable": 3,
        }
        dock_payload = json.loads(published[1]["payload"])
        assert dock_payload["command"] == "dock"
        assert published[0]["topic"] == "cmd"

    def test_robot_invalid_transport(self):
        with pytest.raises(ValueError, match="transport must be"):
            Robot("127.0.0.1", BLID, PASSWORD, transport="bogus")

    def test_robot_python_connect_failure(self, certs: tuple[str, str]):
        refused = MQTTTLSServer(*certs, connack_code=4)
        refused.start()
        robot = Robot(
            "127.0.0.1",
            BLID,
            PASSWORD,
            transport="python",
            port=refused.port,
        )
        try:
            with pytest.raises(ConnectionError, match="Failed to connect"):
                robot.connect()
            assert not robot._connected
        finally:
            robot.disconnect()
            refused.stop()
