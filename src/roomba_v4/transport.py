"""Pure-Python TLS 1.2 + MQTT 3.1.1 transport for Roomba v4 robots.

The robot speaks MQTT 3.1.1 over TLS 1.2 on port 8883 with a self-signed
certificate. Its TLS stack produces broken RSA-PSS signatures, so this
transport forces the PKCS#1 v1.5 signature algorithms through
``SSL_CTX_ctrl(SSL_CTRL_SET_SIGALGS_LIST)`` using ``ctypes`` and the system
``libssl``. This keeps the workaround scoped to this transport's ``SSL_CTX``
instead of changing process-wide OpenSSL defaults.

All socket and TLS work happens on a background worker thread. Public methods
enqueue work and return :class:`concurrent.futures.Future` objects, so callers
never block on network I/O. The worker handles the keepalive ping and
reconnects automatically when the connection drops.
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import queue
import select
import socket
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any

DEFAULT_PORT = 8883
DEFAULT_TIMEOUT = 5.0
MQTT_KEEPALIVE = 30
DEFAULT_PING_INTERVAL = 20.0
DEFAULT_RECONNECT_DELAY = 0.5
DEFAULT_MAX_RECONNECT_DELAY = 30.0
_POLL_INTERVAL = 0.05
_MAX_DRAIN_PER_ITERATION = 128

TLS1_2 = 0x0303
SSL_CTRL_SET_SIGALGS_LIST = 98
SSL_CTRL_SET_MIN_PROTO_VERSION = 123
SSL_CTRL_SET_MAX_PROTO_VERSION = 124
SSL_OP_LEGACY_SERVER_CONNECT = 0x00000004
SSL_ERROR_SSL = 1
SSL_ERROR_WANT_READ = 2
SSL_ERROR_WANT_WRITE = 3
SSL_ERROR_SYSCALL = 5
SSL_ERROR_ZERO_RETURN = 6
SIGALGS = "RSA+SHA256:RSA+SHA384:RSA+SHA512"
CIPHERS = "ECDHE-RSA-AES256-GCM-SHA384:DEFAULT"


class TransportError(ConnectionError):
    """Base error raised by the pure-Python transport."""


class TransportClosedError(TransportError):
    """Raised when the transport is closed locally."""


class TLSStreamError(TransportError):
    """Raised when the TLS layer fails."""


class MQTTProtocolError(TransportError):
    """Raised when an MQTT packet is malformed or unexpected."""


# ---------------------------------------------------------------------------
# MQTT 3.1.1 packet codec (CONNECT/SUB/PUB/PING/DISCONNECT subset)
# ---------------------------------------------------------------------------


def encode_remaining_length(length: int) -> bytes:
    """Encode an MQTT remaining length using variable-length encoding."""
    if length < 0 or length > 268_435_455:
        raise ValueError("MQTT remaining length out of range")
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
    """Decode an MQTT remaining length.

    Returns ``(value, bytes_consumed)`` or ``None`` if more bytes are needed.
    """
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


def encode_string(value: bytes | str) -> bytes:
    """Encode an MQTT UTF-8/binary string with its two-byte length prefix."""
    raw = value.encode() if isinstance(value, str) else bytes(value)
    if len(raw) > 0xFFFF:
        raise ValueError("string too long for MQTT")
    return len(raw).to_bytes(2, "big") + raw


def build_connect(
    client_id: str,
    username: str,
    password: str,
    keepalive: int = MQTT_KEEPALIVE,
    clean_session: bool = True,
) -> bytes:
    """Build an MQTT 3.1.1 CONNECT packet matching the C bridge."""
    flags = 0x80 | 0x40  # username + password
    if clean_session:
        flags |= 0x02
    variable = encode_string("MQTT") + bytes([4, flags]) + keepalive.to_bytes(2, "big")
    payload = (
        encode_string(client_id) + encode_string(username) + encode_string(password)
    )
    body = variable + payload
    return b"\x10" + encode_remaining_length(len(body)) + body


def build_subscribe_many(topics: Sequence[tuple[str, int]], packet_id: int) -> bytes:
    """Build a SUBSCRIBE packet for one or more ``(topic, qos)`` filters."""
    if not topics:
        raise ValueError("at least one subscription topic is required")
    body = bytearray(packet_id.to_bytes(2, "big"))
    for topic, qos in topics:
        body += encode_string(topic)
        body.append(qos & 0x03)
    return b"\x82" + encode_remaining_length(len(body)) + bytes(body)


def build_subscribe(topic: str, packet_id: int, qos: int = 1) -> bytes:
    """Build a SUBSCRIBE packet for a single topic."""
    return build_subscribe_many([(topic, qos)], packet_id)


def build_publish(
    topic: str,
    payload: bytes | str,
    qos: int = 0,
    packet_id: int | None = None,
    retain: bool = False,
) -> bytes:
    """Build a PUBLISH packet for QoS 0 or QoS 1."""
    if qos not in (0, 1, 2):
        raise ValueError("unsupported QoS")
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
    """Build a PUBACK packet."""
    return b"\x40\x02" + packet_id.to_bytes(2, "big")


def build_pingreq() -> bytes:
    """Build a PINGREQ packet."""
    return b"\xc0\x00"


def build_disconnect() -> bytes:
    """Build a DISCONNECT packet."""
    return b"\xe0\x00"


def parse_publish_flags(first_byte: int, body: bytes) -> tuple[str, bytes, int | None]:
    """Parse a PUBLISH body using the QoS bits from its fixed header."""
    if len(body) < 2:
        raise ValueError("truncated PUBLISH topic length")
    qos = (first_byte >> 1) & 0x03
    topic_len = int.from_bytes(body[0:2], "big")
    if len(body) < 2 + topic_len:
        raise ValueError("truncated PUBLISH topic")
    topic = body[2 : 2 + topic_len].decode("utf-8", errors="replace")
    pos = 2 + topic_len
    packet_id: int | None = None
    if qos > 0:
        if len(body) < pos + 2:
            raise ValueError("truncated PUBLISH packet id")
        packet_id = int.from_bytes(body[pos : pos + 2], "big")
        pos += 2
    return topic, body[pos:], packet_id


@dataclass
class RawPacket:
    """A decoded MQTT fixed header plus variable-length body."""

    first_byte: int
    body: bytes

    @property
    def packet_type(self) -> int:
        return self.first_byte >> 4

    @property
    def flags(self) -> int:
        return self.first_byte & 0x0F


class PacketReader:
    """Read complete MQTT packets from a stream with ``recv(size)``."""

    def __init__(self, stream: Any):
        self.stream = stream
        self._buffer = bytearray()

    def read_packet(self) -> RawPacket:
        """Return the next complete packet, reassembling fragmented reads."""
        while True:
            parsed = self._try_parse()
            if parsed is not None:
                return parsed
            chunk = self.stream.recv(4096)
            if not chunk:
                raise EOFError("stream closed before a full MQTT packet arrived")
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


# ---------------------------------------------------------------------------
# TLS 1.2 client using ctypes + libssl (per-SSL_CTX sigalgs workaround)
# ---------------------------------------------------------------------------


def _load_libssl() -> ctypes.CDLL:
    """Load the system libssl shared library."""
    names: list[str] = []
    found = ctypes.util.find_library("ssl")
    if found:
        names.append(found)
    names.extend(["libssl.so.3", "libssl.so", "libssl.dylib"])
    last_error: OSError | None = None
    seen: set[str] = set()
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        try:
            return ctypes.CDLL(name)
        except OSError as exc:
            last_error = exc
    raise TLSStreamError(f"Unable to load libssl: {last_error}")


class CtypesSSLStream:
    """Non-blocking TLS 1.2 stream backed by ``ctypes`` and system libssl.

    The context mirrors the C bridge: no certificate verification, security
    level 0, TLS 1.2 only, the same cipher list, legacy server connect, and
    PKCS#1 v1.5-only signature algorithms set per ``SSL_CTX``.
    """

    def __init__(
        self,
        host: str,
        port: int,
        sigalgs: str = SIGALGS,
        ciphers: str = CIPHERS,
        timeout: float = DEFAULT_TIMEOUT,
        on_socket: Callable[[Any], None] | None = None,
    ):
        self.host = host
        self.port = port
        self.sigalgs = sigalgs
        self.ciphers = ciphers
        self.timeout = timeout
        self._on_socket = on_socket
        self._closed = True
        self._sock: socket.socket | None = None
        self._ctx: Any = None
        self._ssl: Any = None
        self._lib = _load_libssl()
        self._sigalgs_buf: Any = None
        self._bind_lib()
        try:
            self._open()
        except BaseException:
            self.close()
            raise

    def _bind_lib(self) -> None:
        lib = self._lib
        vp = ctypes.c_void_p
        lib.TLS_client_method.argtypes = []
        lib.TLS_client_method.restype = vp
        lib.SSL_CTX_new.argtypes = [vp]
        lib.SSL_CTX_new.restype = vp
        lib.SSL_CTX_free.argtypes = [vp]
        lib.SSL_CTX_set_verify.argtypes = [vp, ctypes.c_int, vp]
        lib.SSL_CTX_set_verify.restype = None
        lib.SSL_CTX_set_cipher_list.argtypes = [vp, ctypes.c_char_p]
        lib.SSL_CTX_set_cipher_list.restype = ctypes.c_int
        lib.SSL_CTX_set_options.argtypes = [vp, ctypes.c_uint64]
        lib.SSL_CTX_set_options.restype = ctypes.c_uint64
        lib.SSL_CTX_ctrl.argtypes = [vp, ctypes.c_int, ctypes.c_long, vp]
        lib.SSL_CTX_ctrl.restype = ctypes.c_long
        lib.SSL_new.argtypes = [vp]
        lib.SSL_new.restype = vp
        lib.SSL_free.argtypes = [vp]
        lib.SSL_free.restype = None
        lib.SSL_set_fd.argtypes = [vp, ctypes.c_int]
        lib.SSL_set_fd.restype = ctypes.c_int
        lib.SSL_connect.argtypes = [vp]
        lib.SSL_connect.restype = ctypes.c_int
        lib.SSL_write.argtypes = [vp, vp, ctypes.c_int]
        lib.SSL_write.restype = ctypes.c_int
        lib.SSL_read.argtypes = [vp, vp, ctypes.c_int]
        lib.SSL_read.restype = ctypes.c_int
        lib.SSL_get_error.argtypes = [vp, ctypes.c_int]
        lib.SSL_get_error.restype = ctypes.c_int
        lib.SSL_shutdown.argtypes = [vp]
        lib.SSL_shutdown.restype = ctypes.c_int
        lib.ERR_get_error.argtypes = []
        lib.ERR_get_error.restype = ctypes.c_ulong
        lib.ERR_error_string_n.argtypes = [
            ctypes.c_ulong,
            ctypes.c_char_p,
            ctypes.c_size_t,
        ]
        lib.ERR_error_string_n.restype = None
        if hasattr(lib, "SSL_CTX_set_security_level"):
            lib.SSL_CTX_set_security_level.argtypes = [vp, ctypes.c_int]
            lib.SSL_CTX_set_security_level.restype = None
        if hasattr(lib, "ERR_clear_error"):
            lib.ERR_clear_error.argtypes = []
            lib.ERR_clear_error.restype = None

    def _errs(self) -> str:
        lib = self._lib
        messages: list[str] = []
        while True:
            code = lib.ERR_get_error()
            if not code:
                break
            buf = ctypes.create_string_buffer(256)
            lib.ERR_error_string_n(code, buf, 256)
            messages.append(buf.value.decode(errors="replace"))
        return " | ".join(messages) or "no OpenSSL error detail"

    def _open(self) -> None:
        lib = self._lib
        ctx = lib.SSL_CTX_new(lib.TLS_client_method())
        if not ctx:
            raise TLSStreamError(f"SSL_CTX_new failed: {self._errs()}")
        self._ctx = ctx
        lib.SSL_CTX_set_verify(ctx, 0, None)
        if hasattr(lib, "SSL_CTX_set_security_level"):
            lib.SSL_CTX_set_security_level(ctx, 0)
        rc = lib.SSL_CTX_ctrl(ctx, SSL_CTRL_SET_MIN_PROTO_VERSION, TLS1_2, None)
        if rc != 1:
            raise TLSStreamError(f"set min TLS version failed: {self._errs()}")
        rc = lib.SSL_CTX_ctrl(ctx, SSL_CTRL_SET_MAX_PROTO_VERSION, TLS1_2, None)
        if rc != 1:
            raise TLSStreamError(f"set max TLS version failed: {self._errs()}")
        if lib.SSL_CTX_set_cipher_list(ctx, self.ciphers.encode()) != 1:
            raise TLSStreamError(f"set cipher list failed: {self._errs()}")
        lib.SSL_CTX_set_options(ctx, SSL_OP_LEGACY_SERVER_CONNECT)
        # SSL_CTX_set1_sigalgs_list() is a macro around SSL_CTX_ctrl().
        self._sigalgs_buf = ctypes.create_string_buffer(self.sigalgs.encode())
        rc = lib.SSL_CTX_ctrl(
            ctx,
            SSL_CTRL_SET_SIGALGS_LIST,
            0,
            ctypes.cast(self._sigalgs_buf, ctypes.c_void_p),
        )
        if rc != 1:
            raise TLSStreamError(f"set sigalgs failed rc={rc}: {self._errs()}")

        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock.setblocking(False)
        self._sock = sock
        if self._on_socket is not None:
            self._on_socket(self)
        ssl_obj = lib.SSL_new(ctx)
        if not ssl_obj:
            raise TLSStreamError(f"SSL_new failed: {self._errs()}")
        self._ssl = ssl_obj
        lib.SSL_set_fd(ssl_obj, sock.fileno())
        self._closed = False
        self._handshake()

    def _wait(self, ssl_error: int, deadline: float) -> None:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("TLS operation timed out")
            sock = self._sock
            if sock is None:
                raise TLSStreamError("socket closed")
            if ssl_error == SSL_ERROR_WANT_READ:
                rlist, wlist = [sock], []
            elif ssl_error == SSL_ERROR_WANT_WRITE:
                rlist, wlist = [], [sock]
            else:
                raise TLSStreamError(f"unexpected SSL wait error {ssl_error}")
            try:
                readable, writable, _ = select.select(rlist, wlist, [], remaining)
            except InterruptedError:
                continue
            if not readable and not writable:
                raise TimeoutError("TLS operation timed out")
            return

    def _handshake(self) -> None:
        lib = self._lib
        deadline = time.monotonic() + self.timeout
        while True:
            rc = lib.SSL_connect(self._ssl)
            if rc == 1:
                return
            err = lib.SSL_get_error(self._ssl, rc)
            if err in (SSL_ERROR_WANT_READ, SSL_ERROR_WANT_WRITE):
                self._wait(err, deadline)
                continue
            raise TLSStreamError(
                f"TLS handshake failed: SSL_get_error={err}: {self._errs()}"
            )

    def sendall(self, data: bytes, timeout: float | None = None) -> None:
        """Write all bytes to the TLS stream."""
        if self._closed or self._ssl is None:
            raise TransportClosedError("TLS stream is closed")
        raw = bytes(data)
        if not raw:
            return
        lib = self._lib
        buf = ctypes.create_string_buffer(raw, len(raw))
        sent = 0
        wait_timeout = self.timeout if timeout is None else timeout
        deadline = time.monotonic() + wait_timeout
        while sent < len(raw):
            ptr = ctypes.cast(ctypes.addressof(buf) + sent, ctypes.c_void_p)
            rc = lib.SSL_write(self._ssl, ptr, len(raw) - sent)
            if rc > 0:
                sent += rc
                continue
            err = lib.SSL_get_error(self._ssl, rc)
            if err in (SSL_ERROR_WANT_READ, SSL_ERROR_WANT_WRITE):
                self._wait(err, deadline)
                continue
            raise TLSStreamError(f"SSL_write failed ({err}): {self._errs()}")

    def recv(self, size: int, timeout: float | None = None) -> bytes:
        """Read up to ``size`` bytes from the TLS stream.

        Returns ``b""`` on clean EOF and raises :class:`TimeoutError` if no
        data arrives within the timeout.
        """
        if self._closed or self._ssl is None:
            raise TransportClosedError("TLS stream is closed")
        if size <= 0:
            return b""
        lib = self._lib
        wait_timeout = self.timeout if timeout is None else timeout
        deadline = time.monotonic() + wait_timeout
        while True:
            buf = ctypes.create_string_buffer(size)
            rc = lib.SSL_read(self._ssl, ctypes.cast(buf, ctypes.c_void_p), size)
            if rc > 0:
                return buf.raw[:rc]
            err = lib.SSL_get_error(self._ssl, rc)
            if err == SSL_ERROR_ZERO_RETURN:
                return b""
            if err in (SSL_ERROR_WANT_READ, SSL_ERROR_WANT_WRITE):
                self._wait(err, deadline)
                continue
            if err == SSL_ERROR_SYSCALL and rc == 0:
                return b""
            raise TLSStreamError(f"SSL_read failed ({err}): {self._errs()}")

    def interrupt(self) -> None:
        """Shut down the underlying socket to wake a blocked operation."""
        sock = self._sock
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        """Close TLS and socket resources. Idempotent."""
        self._closed = True
        lib = self._lib
        if self._ssl is not None:
            lib.SSL_shutdown(self._ssl)
            lib.SSL_free(self._ssl)
            self._ssl = None
        if self._ctx is not None:
            lib.SSL_CTX_free(self._ctx)
            self._ctx = None
        if self._sock is not None:
            sock = self._sock
            self._sock = None
            with contextlib.suppress(OSError):
                sock.close()
        self._sigalgs_buf = None

    def __enter__(self) -> Any:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


TLSStream = CtypesSSLStream


# ---------------------------------------------------------------------------
# Threaded RobotTransport
# ---------------------------------------------------------------------------


@dataclass
class _Command:
    kind: str
    future: Future[Any]
    topic: str = ""
    topics: list[tuple[str, int]] | None = None
    payload: bytes = b""
    qos: int = 0
    retain: bool = False


@dataclass
class _PendingAck:
    kind: str
    future: Future[Any] | None
    topic_count: int = 1


class RobotTransport:
    """Thread-safe pure-Python MQTT-over-TLS transport for Roomba v4.

    Call :meth:`connect` (or non-blocking :meth:`start`) once, then use
    :meth:`subscribe`, :meth:`publish`, and :meth:`ping`. All of those return
    :class:`concurrent.futures.Future` objects and never perform blocking
    network I/O on the calling thread. A background worker owns the TLS
    connection, sends the keepalive ping, and reconnects with exponential
    backoff after a drop (re-subscribing known topics).
    """

    def __init__(
        self,
        host: str | None = None,
        blid: str = "",
        password: str = "",
        port: int = DEFAULT_PORT,
        *,
        ip: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        keepalive: int = MQTT_KEEPALIVE,
        ping_interval: float = DEFAULT_PING_INTERVAL,
        reconnect: bool = True,
        reconnect_delay: float = DEFAULT_RECONNECT_DELAY,
        max_reconnect_delay: float = DEFAULT_MAX_RECONNECT_DELAY,
        on_message: Callable[[str, bytes, int], Any] | None = None,
        sigalgs: str = SIGALGS,
        ciphers: str = CIPHERS,
    ):
        self.host = host if host is not None else (ip or "")
        self.ip = self.host
        self.blid = blid
        self.password = password
        self.port = port
        self.timeout = timeout
        self.keepalive = keepalive
        self.ping_interval = ping_interval
        self.reconnect = reconnect
        self.reconnect_delay = reconnect_delay
        self.max_reconnect_delay = max_reconnect_delay
        self.sigalgs = sigalgs
        self.ciphers = ciphers
        self._on_message = on_message

        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._queue: queue.Queue[_Command] = queue.Queue()
        self._stop_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._stream: CtypesSSLStream | None = None
        self._connected = False
        self._started = False
        self._closed_by_user = False
        self._last_error: BaseException | None = None
        self._ever_connected = False
        self._subscriptions: dict[str, int] = {}
        self._next_packet_id = 1
        self._pending_acks: dict[int, _PendingAck] = {}
        self._pending_pings: deque[Future[Any]] = deque()
        self._messages: queue.Queue[dict[str, Any]] = queue.Queue()

    # -- public state -------------------------------------------------------

    @property
    def connected(self) -> bool:
        """Whether the transport currently has an established session."""
        with self._lock:
            return self._connected

    def is_connected(self) -> bool:
        """Return whether the transport currently has a session."""
        return self.connected

    @property
    def last_error(self) -> BaseException | None:
        """Last connection/protocol error observed by the worker."""
        with self._lock:
            return self._last_error

    @property
    def messages(self) -> queue.Queue[dict[str, Any]]:
        """Queue of inbound PUBLISH messages decoded as dictionaries."""
        return self._messages

    def set_on_message(self, callback: Callable[[str, bytes, int], Any] | None) -> None:
        """Set a callback invoked as ``callback(topic, payload, qos)``."""
        with self._lock:
            self._on_message = callback

    def get_message(self, timeout: float | None = None) -> dict[str, Any] | None:
        """Return the next inbound message or ``None`` on timeout."""
        try:
            return self._messages.get(timeout=timeout)
        except queue.Empty:
            return None

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> RobotTransport:
        """Start the background worker without waiting for a connection."""
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return self
            self._stop_event.clear()
            self._closed_by_user = False
            self._started = True
            self._last_error = None
            worker = threading.Thread(
                target=self._run,
                name="roomba-transport",
                daemon=True,
            )
            self._worker = worker
            worker.start()
        return self

    def connect(
        self, timeout: float | None = None, *, wait: bool = True
    ) -> RobotTransport:
        """Start the worker and (by default) wait for the MQTT session.

        With ``wait=False`` this is equivalent to :meth:`start` and returns
        immediately. Raises :class:`TransportError` on connection failure or
        timeout.
        """
        self.start()
        if not wait:
            return self
        wait_timeout = self.timeout if timeout is None else timeout
        deadline = None if wait_timeout is None else time.monotonic() + wait_timeout
        with self._condition:
            while not self._connected:
                if self._last_error is not None:
                    error = self._last_error
                    raise TransportError(
                        f"Failed to connect to {self.host}:{self.port}: {error}"
                    ) from error
                if self._stop_event.is_set() and self._worker is None:
                    raise TransportError("Transport was stopped before connecting")
                if deadline is None:
                    self._condition.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TransportError(
                        f"Timed out connecting to {self.host}:{self.port}"
                    )
                self._condition.wait(remaining)
        return self

    def wait_connected(self, timeout: float | None = None) -> bool:
        """Wait until a session is established; return ``False`` on timeout."""
        self.start()
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._condition:
            while not self._connected:
                if self._stop_event.is_set():
                    return False
                if self._last_error is not None and not self.reconnect:
                    return False
                if deadline is None:
                    self._condition.wait(0.1)
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(min(remaining, 0.1))
            return True

    def disconnect(self, timeout: float | None = None) -> None:
        """Send DISCONNECT, stop the worker, and close the TLS socket."""
        with self._condition:
            self._closed_by_user = True
            self._started = False
            self._stop_event.set()
            stream = self._stream
            was_connected = self._connected
            worker = self._worker
            self._condition.notify_all()
        if stream is not None and not was_connected:
            stream.interrupt()
        if worker is not None and worker is not threading.current_thread():
            join_timeout = self.timeout + 2.0 if timeout is None else timeout
            worker.join(timeout=join_timeout)
        with self._condition:
            self._connected = False
            self._stream = None
            self._subscriptions.clear()
            worker_alive = worker is not None and worker.is_alive()
            if not worker_alive:
                self._worker = None
            self._condition.notify_all()
        if not worker_alive:
            self._drain_abandoned_queue(TransportClosedError("Transport disconnected"))
            self._fail_pending(TransportClosedError("Transport disconnected"))

    def close(self, timeout: float | None = None) -> None:
        """Alias for :meth:`disconnect`."""
        self.disconnect(timeout=timeout)

    def stop(self, timeout: float | None = None) -> None:
        """Alias for :meth:`disconnect`."""
        self.disconnect(timeout=timeout)

    def __enter__(self) -> Any:
        self.connect()
        return self

    def __exit__(self, *args: object) -> None:
        self.disconnect()

    # -- public operations (non-blocking: return Futures) -------------------

    def subscribe(
        self,
        topic: str | Sequence[str | tuple[str, int]],
        qos: int = 1,
    ) -> Future[Any]:
        """Subscribe to one or more topics. Returns a Future for SUBACK."""
        if isinstance(topic, str):
            entries: list[tuple[str, int]] = [(topic, qos)]
        else:
            entries = []
            for item in topic:
                if isinstance(item, str):
                    entries.append((item, qos))
                else:
                    entry_topic, entry_qos = item
                    entries.append((str(entry_topic), int(entry_qos)))
        if not entries:
            raise ValueError("at least one subscription topic is required")
        for entry_topic, entry_qos in entries:
            if not isinstance(entry_topic, str) or not entry_topic:
                raise ValueError("subscription topic must be a non-empty string")
            if entry_qos not in (0, 1):
                raise ValueError("subscribe QoS must be 0 or 1")
        future: Future[Any] = Future()
        command = _Command(kind="subscribe", future=future, topics=entries)
        with self._lock:
            self._ensure_running_locked()
            for entry_topic, entry_qos in entries:
                self._subscriptions[entry_topic] = entry_qos
            self._queue.put_nowait(command)
        return future

    def publish(
        self,
        topic: str,
        payload: str | bytes | bytearray,
        qos: int = 0,
        retain: bool = False,
    ) -> Future[Any]:
        """Publish a message. Returns a Future resolved on send/PUBACK."""
        if not isinstance(topic, str) or not topic:
            raise ValueError("publish topic must be a non-empty string")
        if qos not in (0, 1):
            raise ValueError("publish QoS must be 0 or 1")
        if isinstance(payload, str):
            data = payload.encode("utf-8")
        elif isinstance(payload, (bytes, bytearray)):
            data = bytes(payload)
        else:
            raise TypeError("payload must be str or bytes")
        future: Future[Any] = Future()
        self._enqueue(
            _Command(
                kind="publish",
                future=future,
                topic=topic,
                payload=data,
                qos=qos,
                retain=bool(retain),
            )
        )
        return future

    # Common shorthand aliases.
    pub = publish
    sub = subscribe

    def ping(self) -> Future[Any]:
        """Send PINGREQ. Returns a Future resolved on PINGRESP."""
        future: Future[Any] = Future()
        self._enqueue(_Command(kind="ping", future=future))
        return future

    # -- internal queueing / futures ---------------------------------------

    def _ensure_running_locked(self) -> None:
        worker = self._worker
        if (
            worker is None
            or not worker.is_alive()
            or not self._started
            or self._closed_by_user
        ):
            raise TransportError("Transport is not running; call connect() first")

    def _enqueue(self, command: _Command) -> None:
        with self._lock:
            self._ensure_running_locked()
            self._queue.put_nowait(command)

    @staticmethod
    def _resolve_future(future: Future[Any], value: Any) -> None:
        if not future.done():
            future.set_result(value)

    @staticmethod
    def _fail_future(future: Future[Any], error: BaseException) -> None:
        if not future.done():
            future.set_exception(error)

    def _fail_pending(self, error: BaseException) -> None:
        with self._lock:
            pending = list(self._pending_acks.values())
            self._pending_acks.clear()
            pings = list(self._pending_pings)
            self._pending_pings.clear()
        for ack in pending:
            if ack.future is not None:
                self._fail_future(ack.future, error)
        for future in pings:
            self._fail_future(future, error)

    def _drain_abandoned_queue(self, error: BaseException) -> None:
        while True:
            try:
                command = self._queue.get_nowait()
            except queue.Empty:
                return
            self._fail_future(command.future, error)

    def _allocate_packet_id(self) -> int:
        with self._lock:
            for _ in range(65535):
                pid = self._next_packet_id
                self._next_packet_id = 1 if pid >= 65535 else pid + 1
                if pid not in self._pending_acks:
                    return pid
        raise TransportError("No free MQTT packet ids")

    def _record_error(self, error: BaseException) -> None:
        with self._condition:
            self._last_error = error
            self._connected = False
            self._condition.notify_all()

    # -- worker -------------------------------------------------------------

    def _run(self) -> None:
        backoff = max(self.reconnect_delay, 0.01)
        try:
            while not self._stop_event.is_set():
                try:
                    stream, reader = self._open_connection()
                except (
                    OSError,
                    EOFError,
                    TLSStreamError,
                    MQTTProtocolError,
                    TimeoutError,
                    ValueError,
                ) as exc:
                    self._record_error(exc)
                    if self._stop_event.is_set() or not self.reconnect:
                        break
                    if self._stop_event.wait(backoff):
                        break
                    backoff = min(
                        max(backoff * 2, self.reconnect_delay),
                        self.max_reconnect_delay,
                    )
                    continue

                backoff = max(self.reconnect_delay, 0.01)
                graceful = False
                try:
                    self._connected_loop(stream, reader)
                    graceful = True
                except (
                    OSError,
                    EOFError,
                    TLSStreamError,
                    MQTTProtocolError,
                    TimeoutError,
                    ValueError,
                ) as exc:
                    if not self._stop_event.is_set():
                        self._record_error(exc)
                except Exception as exc:  # noqa: BLE001 - keep worker alive
                    if not self._stop_event.is_set():
                        self._record_error(exc)
                finally:
                    self._finish_connection(
                        stream, graceful=graceful and self._stop_event.is_set()
                    )
                if self._stop_event.is_set() or not self.reconnect:
                    break
                if self._stop_event.wait(backoff):
                    break
                backoff = min(backoff * 2, self.max_reconnect_delay)
        finally:
            self._drain_abandoned_queue(TransportClosedError("Transport stopped"))
            self._fail_pending(TransportClosedError("Transport stopped"))
            with self._condition:
                self._connected = False
                self._stream = None
                if self._worker is threading.current_thread():
                    self._worker = None
                self._condition.notify_all()

    def _open_connection(self) -> tuple[CtypesSSLStream, PacketReader]:
        stream = CtypesSSLStream(
            self.host,
            self.port,
            sigalgs=self.sigalgs,
            ciphers=self.ciphers,
            timeout=self.timeout,
            on_socket=self._register_stream,
        )
        try:
            if self._stop_event.is_set():
                raise TransportClosedError("Transport stopped during connect")
            stream.timeout = self.timeout
            reader = PacketReader(stream)
            stream.sendall(
                build_connect(
                    self.blid,
                    self.blid,
                    self.password,
                    keepalive=self.keepalive,
                    clean_session=True,
                ),
                timeout=self.timeout,
            )
            connack = reader.read_packet()
            if connack.packet_type != 2:
                raise MQTTProtocolError(
                    f"Expected CONNACK, got packet type {connack.packet_type}"
                )
            if len(connack.body) < 2:
                raise MQTTProtocolError("Truncated CONNACK")
            if connack.body[1] != 0:
                raise MQTTProtocolError(
                    f"CONNACK refused with return code {connack.body[1]}"
                )
            with self._lock:
                subscriptions = list(self._subscriptions.items())
            if subscriptions:
                pid = self._allocate_packet_id()
                packet = build_subscribe_many(subscriptions, pid)
                stream.sendall(packet, timeout=self.timeout)
                with self._lock:
                    self._pending_acks[pid] = _PendingAck(
                        "subscribe", None, len(subscriptions)
                    )
            stream.timeout = _POLL_INTERVAL
            with self._condition:
                self._stream = stream
                self._connected = True
                self._last_error = None
                self._ever_connected = True
                self._condition.notify_all()
            return stream, reader
        except BaseException:
            stream.close()
            with self._lock:
                if self._stream is stream:
                    self._stream = None
            raise

    def _register_stream(self, stream: CtypesSSLStream) -> None:
        with self._lock:
            self._stream = stream
            if self._stop_event.is_set():
                stream.interrupt()

    def _connected_loop(self, stream: CtypesSSLStream, reader: PacketReader) -> None:
        last_ping = time.monotonic()
        while not self._stop_event.is_set():
            self._drain_queue(stream)
            if self._stop_event.is_set():
                break
            now = time.monotonic()
            if self.ping_interval > 0 and now - last_ping >= self.ping_interval:
                stream.sendall(build_pingreq(), timeout=self.timeout)
                last_ping = now
            try:
                packet = reader.read_packet()
            except TimeoutError:
                continue
            self._handle_packet(stream, packet)

    def _drain_queue(self, stream: CtypesSSLStream) -> None:
        for _ in range(_MAX_DRAIN_PER_ITERATION):
            try:
                command = self._queue.get_nowait()
            except queue.Empty:
                return
            try:
                self._send_command(stream, command)
            except (TransportError, OSError, TimeoutError) as exc:
                self._fail_future(command.future, exc)
                raise

    def _flush_queue_on_stop(self, stream: CtypesSSLStream) -> None:
        while True:
            try:
                command = self._queue.get_nowait()
            except queue.Empty:
                return
            try:
                self._send_command(stream, command)
            except (TransportError, OSError, TimeoutError) as exc:
                self._fail_future(command.future, exc)

    def _send_command(self, stream: CtypesSSLStream, command: _Command) -> None:
        if command.kind == "subscribe":
            topics = command.topics or []
            pid = self._allocate_packet_id()
            stream.sendall(build_subscribe_many(topics, pid), timeout=self.timeout)
            with self._lock:
                self._pending_acks[pid] = _PendingAck(
                    "subscribe", command.future, len(topics)
                )
        elif command.kind == "publish":
            if command.qos == 0:
                stream.sendall(
                    build_publish(
                        command.topic,
                        command.payload,
                        qos=0,
                        retain=command.retain,
                    ),
                    timeout=self.timeout,
                )
                self._resolve_future(command.future, True)
            else:
                pid = self._allocate_packet_id()
                stream.sendall(
                    build_publish(
                        command.topic,
                        command.payload,
                        qos=1,
                        packet_id=pid,
                        retain=command.retain,
                    ),
                    timeout=self.timeout,
                )
                with self._lock:
                    self._pending_acks[pid] = _PendingAck("publish", command.future)
        elif command.kind == "ping":
            stream.sendall(build_pingreq(), timeout=self.timeout)
            with self._lock:
                self._pending_pings.append(command.future)
        else:
            raise TransportError(f"Unknown transport command {command.kind!r}")

    def _handle_packet(self, stream: CtypesSSLStream, packet: RawPacket) -> None:
        ptype = packet.packet_type
        body = packet.body
        if ptype == 3:  # PUBLISH
            qos = (packet.first_byte >> 1) & 0x03
            if qos not in (0, 1):
                raise MQTTProtocolError(f"Unsupported inbound PUBLISH QoS {qos}")
            try:
                topic, payload, pid = parse_publish_flags(packet.first_byte, body)
            except ValueError as exc:
                raise MQTTProtocolError(str(exc)) from exc
            if qos == 1:
                if pid is None:
                    raise MQTTProtocolError("QoS 1 PUBLISH without packet id")
                stream.sendall(build_puback(pid), timeout=self.timeout)
            message = {
                "topic": topic,
                "payload": payload,
                "qos": qos,
                "packet_id": pid,
                "retain": bool(packet.flags & 0x01),
                "dup": bool(packet.flags & 0x08),
            }
            self._messages.put(message)
            with self._lock:
                callback = self._on_message
            if callback is not None:
                callback(topic, payload, qos)
        elif ptype == 4:  # PUBACK
            if len(body) < 2:
                raise MQTTProtocolError("Truncated PUBACK")
            pid = int.from_bytes(body[:2], "big")
            with self._lock:
                ack = self._pending_acks.pop(pid, None)
            if ack is not None and ack.future is not None and ack.kind == "publish":
                self._resolve_future(ack.future, True)
        elif ptype == 9:  # SUBACK
            if len(body) < 2:
                raise MQTTProtocolError("Truncated SUBACK")
            pid = int.from_bytes(body[:2], "big")
            granted = list(body[2:])
            with self._lock:
                ack = self._pending_acks.pop(pid, None)
            if ack is not None and ack.future is not None:
                if not granted or all(code == 0x80 for code in granted):
                    self._fail_future(
                        ack.future,
                        MQTTProtocolError("Broker rejected subscription"),
                    )
                elif ack.topic_count == 1:
                    self._resolve_future(ack.future, granted[0])
                else:
                    self._resolve_future(ack.future, granted)
        elif ptype == 13:  # PINGRESP
            with self._lock:
                future = self._pending_pings.popleft() if self._pending_pings else None
            if future is not None:
                self._resolve_future(future, True)
        elif ptype == 14:  # DISCONNECT from broker
            raise TransportError("Broker sent DISCONNECT")
        elif ptype == 2:  # unexpected CONNACK
            return
        else:
            raise MQTTProtocolError(f"Unexpected MQTT packet type {ptype}")

    def _finish_connection(self, stream: CtypesSSLStream, *, graceful: bool) -> None:
        if graceful:
            self._flush_queue_on_stop(stream)
            with contextlib.suppress(OSError, TimeoutError, TLSStreamError):
                stream.sendall(build_disconnect(), timeout=min(self.timeout, 1.0))
        stream.close()
        error: BaseException
        if graceful:
            error = TransportClosedError("Transport disconnected")
        else:
            last = self._last_error
            error = TransportError(f"Connection lost: {last}")
        with self._condition:
            self._connected = False
            self._stream = None
            self._condition.notify_all()
        self._fail_pending(error)


# Friendly aliases for callers that prefer a shorter name.
Transport = RobotTransport
PythonTransport = RobotTransport
RobotTransportError = TransportError
