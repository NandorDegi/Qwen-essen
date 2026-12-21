# Ported by hand from rde-agent-kit (render/targets/hermes_pdm/mqtt_lite.py) on 2026-12-16.
"""mqtt_lite: a small MQTT 3.1.1 client, standard library only (rde-agent-kit, Hermes pdm loop).

The Hermes image has no paho, and an MCP server that installs packages at start is one more
thing that can fail at 03:00. This is the subset the loop needs: CONNECT with a user and a
password and an optional Last Will, SUBSCRIBE, PUBLISH at QoS 0 or 1 (with retain), PINGREQ, and
incoming PUBLISH at QoS 0 or 1 (QoS 2 is subscribed as 1, so it never arrives). No TLS: MaestroHub's port 1884 is
plain TCP on the host.

The credentials file has two lines: the user name, then the password. It is never printed.
"""
from __future__ import annotations

import os
import select
import socket
import struct
import time
from dataclasses import dataclass

CONNACK = {1: "unacceptable protocol version", 2: "client id rejected", 3: "server unavailable",
           4: "bad user name or password", 5: "not authorized"}


class MqttError(Exception):
    pass


@dataclass
class Message:
    topic: str
    payload: bytes
    qos: int
    retain: bool


def read_credentials(path: str) -> tuple[str, str]:
    lines = [l.strip() for l in open(os.path.expanduser(path)).read().splitlines() if l.strip()]
    if len(lines) != 2:
        raise MqttError(f"credentials file {path}: expected 2 lines (user, password), found {len(lines)}")
    return lines[0], lines[1]


def _str(s: str) -> bytes:
    b = s.encode()
    return struct.pack("!H", len(b)) + b


def _remaining(n: int) -> bytes:
    out = b""
    while True:
        d, n = n % 128, n // 128
        out += bytes([d | 0x80 if n else d])
        if not n:
            return out


def matches(flt: str, topic: str) -> bool:
    """MQTT topic filter match with + and #."""
    f, t = flt.split("/"), topic.split("/")
    for i, part in enumerate(f):
        if part == "#":
            return True
        if i >= len(t) or (part != "+" and part != t[i]):
            return False
    return len(f) == len(t)


@dataclass
class Will:
    """The message the broker publishes for us when the connection dies without a DISCONNECT."""
    topic: str
    payload: bytes
    qos: int = 1
    retain: bool = True


class Client:
    def __init__(self, host: str, port: int, user: str, password: str, client_id: str,
                 keepalive: int = 60, timeout: float = 10.0, will: Will | None = None):
        self.host, self.port, self.user, self.password = host, port, user, password
        self.client_id, self.keepalive, self.timeout, self.will = client_id, keepalive, timeout, will
        self.sock: socket.socket | None = None
        self.buf = b""
        self.pid = 0
        self.last_sent = 0.0
        self.pending: list[Message] = []

    # ── wire ────────────────────────────────────────────────────────────────────
    def _send(self, header: int, body: bytes) -> None:
        self.sock.sendall(bytes([header]) + _remaining(len(body)) + body)
        self.last_sent = time.monotonic()

    def _fill(self, deadline: float) -> bool:
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        r, _, _ = select.select([self.sock], [], [], left)
        if not r:
            return False
        chunk = self.sock.recv(65536)
        if not chunk:
            raise MqttError("connection closed by the broker")
        self.buf += chunk
        return True

    def _packet(self, deadline: float) -> tuple[int, bytes] | None:
        """One whole packet (first byte, body), or None at the deadline."""
        while True:
            if len(self.buf) >= 2:
                n, mult, i = 0, 1, 1
                while i < len(self.buf):
                    b = self.buf[i]
                    n += (b & 0x7F) * mult
                    mult *= 128
                    i += 1
                    if not b & 0x80:
                        if len(self.buf) >= i + n:
                            first, body = self.buf[0], self.buf[i:i + n]
                            self.buf = self.buf[i + n:]
                            return first, body
                        break
                    if i > 4:
                        raise MqttError("malformed remaining length")
            if not self._fill(deadline):
                return None

    def _next_pid(self) -> int:
        self.pid = self.pid % 65535 + 1
        return self.pid

    def _publish_in(self, first: int, body: bytes) -> Message:
        qos, retain = (first >> 1) & 3, bool(first & 1)
        (tl,) = struct.unpack("!H", body[:2])
        topic, rest = body[2:2 + tl].decode("utf-8", "replace"), body[2 + tl:]
        if qos:
            pid, rest = rest[:2], rest[2:]
            self._send(0x40, pid)                       # PUBACK
        return Message(topic, rest, qos, retain)

    def _expect(self, kind: int, deadline: float) -> bytes:
        """Wait for a packet of this type; PUBLISH packets that arrive first are kept."""
        while True:
            p = self._packet(deadline)
            if p is None:
                raise MqttError(f"timeout waiting for packet type {kind}")
            first, body = p
            if first >> 4 == kind:
                return body
            if first >> 4 == 3:
                self.pending.append(self._publish_in(first, body))

    # ── API ─────────────────────────────────────────────────────────────────────
    def connect(self) -> None:
        self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        flags = 0x02 | (0x80 if self.user else 0) | (0x40 if self.password else 0)   # clean session
        w = self.will
        if w is not None:
            if w.qos not in (0, 1):
                raise MqttError("will qos must be 0 or 1")
            flags |= 0x04 | (w.qos << 3) | (0x20 if w.retain else 0)
        body = _str("MQTT") + bytes([4, flags]) + struct.pack("!H", self.keepalive) + _str(self.client_id)
        if w is not None:
            body += _str(w.topic) + struct.pack("!H", len(w.payload)) + w.payload
        if self.user:
            body += _str(self.user)
        if self.password:
            body += _str(self.password)
        self._send(0x10, body)
        ack = self._expect(2, time.monotonic() + self.timeout)
        if len(ack) < 2 or ack[1] != 0:
            code = ack[1] if len(ack) > 1 else -1
            raise MqttError(f"CONNACK {code}: {CONNACK.get(code, 'refused')}")

    def subscribe(self, filters: list[str], qos: int = 1) -> list[int]:
        pid = self._next_pid()
        body = struct.pack("!H", pid) + b"".join(_str(f) + bytes([min(qos, 1)]) for f in filters)
        self._send(0x82, body)
        ack = self._expect(9, time.monotonic() + self.timeout)
        codes = list(ack[2:])
        if 0x80 in codes:
            refused = [f for f, c in zip(filters, codes) if c == 0x80]
            raise MqttError(f"SUBACK refused {refused} (the user's ACL does not allow it)")
        return codes

    def publish(self, topic: str, payload: bytes, qos: int = 1, retain: bool = False) -> None:
        if qos not in (0, 1):
            raise MqttError("qos must be 0 or 1")
        body = _str(topic)
        pid = 0
        if qos:
            pid = self._next_pid()
            body += struct.pack("!H", pid)
        self._send(0x30 | (qos << 1) | int(retain), body + payload)
        if qos:
            deadline = time.monotonic() + self.timeout
            while True:
                try:
                    ack = self._expect(4, deadline)
                except MqttError as e:
                    # MQTT 3.1.1 has no refusal code for a PUBLISH: the broker closes the connection
                    # (MaestroHub logs "not authorized"). Seen 2026-10-21.
                    raise MqttError(f"publish to {topic} refused ({e}): the broker's ACL does not let user "
                                    f"{self.user!r} publish there") from None
                if struct.unpack("!H", ack[:2])[0] == pid:
                    return

    def recv(self, timeout: float) -> Message | None:
        """The next incoming message, or None after `timeout` seconds. Sends PINGREQ as needed."""
        if self.pending:
            return self.pending.pop(0)
        deadline = time.monotonic() + timeout
        while True:
            if time.monotonic() - self.last_sent > self.keepalive / 2:
                self._send(0xC0, b"")                   # PINGREQ; the PINGRESP is skipped below
            p = self._packet(min(deadline, time.monotonic() + self.keepalive / 2))
            if p is None:
                if time.monotonic() >= deadline:
                    return None
                continue
            first, body = p
            if first >> 4 == 3:
                return self._publish_in(first, body)

    def close(self) -> None:
        if self.sock:
            try:
                self._send(0xE0, b"")                   # DISCONNECT
            except OSError:
                pass
            self.sock.close()
            self.sock = None


def collect(client: Client, filters: list[str], wait_s: float, limit: int) -> dict[str, Message]:
    """Subscribe and gather the newest message of each topic for `wait_s` seconds (retained
    values arrive at once), at most `limit` topics."""
    client.subscribe(filters)
    out: dict[str, Message] = {}
    deadline = time.monotonic() + wait_s
    while len(out) < limit:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        m = client.recv(left)
        if m is None:
            break
        out[m.topic] = m
    return out
