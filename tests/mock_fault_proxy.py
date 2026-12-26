"""Loopback TLS fault-injection proxy for testing the RSA-PSS workaround.

The proxy corrupts one byte of the ServerKeyExchange RSA-PSS signature when
the server selects a PSS signature algorithm, modelling the robot's broken
TLS stack. It also records the selected signature algorithm so tests can
assert that clients used PKCS#1 v1.5.
"""

from __future__ import annotations

import socket
import threading
import time
from dataclasses import asdict, dataclass

PSS_SIGALGS = {
    0x0804: "rsa_pss_rsae_sha256",
    0x0805: "rsa_pss_rsae_sha384",
    0x0806: "rsa_pss_rsae_sha512",
    0x0809: "rsa_pss_pss_sha256",
    0x080A: "rsa_pss_pss_sha384",
    0x080B: "rsa_pss_pss_sha512",
}
PKCS1_SIGALGS = {
    0x0401: "rsa_pkcs1_sha256",
    0x0501: "rsa_pkcs1_sha384",
    0x0601: "rsa_pkcs1_sha512",
}


@dataclass
class HandshakeEvent:
    sigalg: int | None = None
    sigalg_name: str | None = None
    corrupted_pss_signature: bool = False
    note: str = ""


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    out = bytearray()
    while len(out) < count:
        chunk = sock.recv(count - len(out))
        if not chunk:
            raise EOFError("socket closed")
        out += chunk
    return bytes(out)


def _parse_handshake_messages(stream: bytes) -> list[tuple[int, int, int]]:
    out: list[tuple[int, int, int]] = []
    pos = 0
    while pos + 4 <= len(stream):
        msg_type = stream[pos]
        length = int.from_bytes(stream[pos + 1 : pos + 4], "big")
        if pos + 4 + length > len(stream):
            break
        out.append((pos, msg_type, length))
        pos += 4 + length
    return out


class FaultProxy:
    """TCP proxy that corrupts RSA-PSS ServerKeyExchange signatures."""

    def __init__(self, upstream_host: str, upstream_port: int):
        self.upstream = (upstream_host, upstream_port)
        self.events: list[HandshakeEvent] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(16)
        self._srv.settimeout(0.2)
        self.port = self._srv.getsockname()[1]
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self._srv.close()
        except OSError:
            pass
        self._thread.join(timeout=1.0)

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [asdict(event) for event in self.events]

    def clear_events(self) -> None:
        with self._lock:
            self.events.clear()

    def wait_for_event(self, timeout: float = 3.0) -> dict | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            events = self.snapshot()
            if events and events[-1]["sigalg"] is not None:
                return events[-1]
            time.sleep(0.01)
        return None

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                client, _ = self._srv.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        try:
            server = socket.create_connection(self.upstream, timeout=5)
        except OSError as exc:
            with self._lock:
                self.events.append(HandshakeEvent(note=f"upstream error: {exc}"))
            client.close()
            return

        event = HandshakeEvent()
        with self._lock:
            self.events.append(event)
        stop = threading.Event()

        def client_to_server() -> None:
            try:
                while not stop.is_set():
                    data = client.recv(4096)
                    if not data:
                        break
                    server.sendall(data)
            except OSError:
                pass
            finally:
                stop.set()

        thread = threading.Thread(target=client_to_server, daemon=True)
        thread.start()

        try:
            records: list[list[bytes | bytearray]] = []
            handshake = bytearray()
            done = False
            while not done:
                header = _recv_exact(server, 5)
                length = int.from_bytes(header[3:5], "big")
                payload = _recv_exact(server, length)
                records.append([header, bytearray(payload)])
                if header[0] == 22:  # handshake
                    handshake += payload
                    for _, msg_type, _ in _parse_handshake_messages(handshake):
                        if msg_type == 14:  # ServerHelloDone
                            done = True
                            break
                elif header[0] == 20:  # ChangeCipherSpec
                    done = True

            self._inspect_and_mutate(records, handshake, event)

            for header, payload in records:
                client.sendall(bytes(header) + bytes(payload))

            while not stop.is_set():
                data = server.recv(4096)
                if not data:
                    break
                client.sendall(data)
        except (OSError, EOFError):
            pass
        finally:
            stop.set()
            for sock in (client, server):
                try:
                    sock.close()
                except OSError:
                    pass

    @staticmethod
    def _inspect_and_mutate(
        records: list[list[bytes | bytearray]],
        handshake: bytearray,
        event: HandshakeEvent,
    ) -> None:
        for offset, msg_type, body_len in _parse_handshake_messages(bytes(handshake)):
            if msg_type != 12:  # ServerKeyExchange
                continue
            body_offset = offset + 4
            body = bytes(handshake[body_offset : body_offset + body_len])
            curve_type = body[0]
            pos = 1
            if curve_type == 3:  # named_curve
                pos += 2
                pub_len = body[pos]
                pos += 1 + pub_len
            elif curve_type == 1:  # explicit prime
                pos += 1 + body[pos]
                pos += 1 + body[pos]
                pos += 1 + body[pos]
            else:
                event.note = f"unsupported curve_type={curve_type}"
                continue
            sigalg = int.from_bytes(body[pos : pos + 2], "big")
            siglen = int.from_bytes(body[pos + 2 : pos + 4], "big")
            sig_offset = body_offset + pos + 4
            event.sigalg = sigalg
            event.sigalg_name = PSS_SIGALGS.get(sigalg) or PKCS1_SIGALGS.get(
                sigalg, f"0x{sigalg:04x}"
            )
            if sigalg in PSS_SIGALGS and siglen > 0:
                target = sig_offset + siglen - 1
                if FaultProxy._mutate_handshake_byte(records, target):
                    event.corrupted_pss_signature = True

    @staticmethod
    def _mutate_handshake_byte(
        records: list[list[bytes | bytearray]], target: int
    ) -> bool:
        pos = 0
        for header, payload in records:
            if header[0] != 22:
                continue
            payload_len = len(payload)
            if pos <= target < pos + payload_len:
                payload[target - pos] ^= 0xFF
                return True
            pos += payload_len
        return False
