"""sparkplug: alarms from Sparkplug B device data (pilot-kit, pilot-alarms). Standard library only.

A plant that speaks Sparkplug B (Ignition, the Unreal factory twin, most edge gateways) does not publish
alarm messages: a device publishes its state as a metric. This module turns that into alarm events
for alarms.Gate: a device is in alarm while a chosen metric has one of the chosen values (for the
factory twin: state_code 2 = Fault).

  * decode(payload): a minimal Sparkplug B (Tahu protobuf) decoder: timestamp, seq and the metrics with
    name, alias, datatype and value. Unknown fields are skipped.
  * Tracker: keeps the alias map of each device from its DBIRTH (DDATA carries aliases, not names) and
    the latest value of each metric. feed(topic, payload) returns [(synthetic topic, JSON payload)] for
    the Gate: topic sparkplug/<node>.<device>/<alarm>, payload {"active": bool, ...context}.
  * encode_payload(metrics): a minimal encoder for the commands the operator sends (DCMD, NCMD): metric
    name, datatype and value; round-trips through decode().
A device whose birth was missed (the operator started after it) is decoded from the next birth; the
edge node sends one at each (re)connect. The tracker also keeps the time of each device's last message,
so plant_state can tell a stale value; it is fed by the MQTT thread and read by the tools (a lock).
"""
from __future__ import annotations

import json
import struct
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

# Metric fields of the Tahu payload (sparkplug_b.proto).
_VALUE_FIELDS = {10: "int", 11: "long", 12: "float", 13: "double", 14: "bool", 15: "string"}
# Sparkplug B datatypes (the ones a command uses, and the value field each travels in).
INT8, INT16, INT32, INT64, UINT8, UINT16, UINT32, UINT64 = 1, 2, 3, 4, 5, 6, 7, 8
FLOAT, DOUBLE, BOOLEAN, STRING, DATETIME, TEXT = 9, 10, 11, 12, 13, 14


def _varint(b: bytes, i: int) -> Tuple[int, int]:
    shift = result = 0
    while True:
        byte = b[i]
        i += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, i
        shift += 7
        if shift > 70:
            raise ValueError("varint too long")


def _fields(b: bytes):
    """(field number, wire type, value) of one protobuf message; values raw."""
    i, n = 0, len(b)
    while i < n:
        key, i = _varint(b, i)
        num, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(b, i)
        elif wt == 1:
            v, i = b[i:i + 8], i + 8
        elif wt == 2:
            ln, i = _varint(b, i)
            v, i = b[i:i + ln], i + ln
        elif wt == 5:
            v, i = b[i:i + 4], i + 4
        else:
            raise ValueError(f"wire type {wt} not supported")
        yield num, wt, v


def _signed32(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v & 0x80000000 else v


def _metric(b: bytes) -> Dict[str, Any]:
    m: Dict[str, Any] = {"name": None, "alias": None, "datatype": None, "value": None, "is_null": False}
    for num, wt, v in _fields(b):
        if num == 1 and wt == 2:
            m["name"] = v.decode("utf-8", "replace")
        elif num == 2 and wt == 0:
            m["alias"] = v
        elif num == 4 and wt == 0:
            m["datatype"] = v
        elif num == 7 and wt == 0:
            m["is_null"] = bool(v)
        elif num in _VALUE_FIELDS:
            kind = _VALUE_FIELDS[num]
            if kind == "int":
                # Int8/16/32 travel as uint32 (two's complement); UInt types as plain unsigned.
                m["value"] = _signed32(v) if m["datatype"] in (1, 2, 3) else v
            elif kind == "long":
                m["value"] = v - (1 << 64) if (m["datatype"] == 4 and v & (1 << 63)) else v
            elif kind == "float":
                m["value"] = round(struct.unpack("<f", v)[0], 6)
            elif kind == "double":
                m["value"] = struct.unpack("<d", v)[0]
            elif kind == "bool":
                m["value"] = bool(v)
            elif kind == "string":
                m["value"] = v.decode("utf-8", "replace")
    if m["is_null"]:
        m["value"] = None
    return m


def _venc(n: int) -> bytes:
    out = b""
    while True:
        b, n = n & 0x7F, n >> 7
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            return out


def _key(num: int, wt: int) -> bytes:
    return _venc((num << 3) | wt)


def _ldelim(num: int, data: bytes) -> bytes:
    return _key(num, 2) + _venc(len(data)) + data


def encode_metric(name: str, datatype: int, value: Any, timestamp: Optional[int] = None) -> bytes:
    """One Metric message: name, timestamp, datatype and the value in the field of its type."""
    out = _ldelim(1, name.encode("utf-8"))
    if timestamp is not None:
        out += _key(3, 0) + _venc(int(timestamp))
    out += _key(4, 0) + _venc(datatype)
    if value is None:
        return out + _key(7, 0) + _venc(1)                                  # is_null
    if datatype == BOOLEAN:
        return out + _key(14, 0) + _venc(1 if value else 0)
    if datatype in (STRING, TEXT):
        return out + _ldelim(15, str(value).encode("utf-8"))
    if datatype in (INT8, INT16, INT32, UINT8, UINT16, UINT32):
        return out + _key(10, 0) + _venc(int(value) & 0xFFFFFFFF)
    if datatype in (INT64, UINT64, DATETIME):
        return out + _key(11, 0) + _venc(int(value) & 0xFFFFFFFFFFFFFFFF)
    if datatype == FLOAT:
        return out + _key(12, 5) + struct.pack("<f", float(value))
    if datatype == DOUBLE:
        return out + _key(13, 1) + struct.pack("<d", float(value))
    raise ValueError(f"datatype {datatype} not supported by the encoder")


def encode_payload(metrics: List[Tuple[str, int, Any]], timestamp: Optional[int] = None,
                   seq: Optional[int] = None) -> bytes:
    """A Sparkplug B payload of (name, datatype, value) metrics. A command (DCMD, NCMD) carries no seq."""
    ts = int(time.time() * 1000) if timestamp is None else int(timestamp)
    out = _key(1, 0) + _venc(ts)
    for name, datatype, value in metrics:
        out += _ldelim(2, encode_metric(name, datatype, value, ts))
    if seq is not None:
        out += _key(3, 0) + _venc(int(seq))
    return out


def decode(payload: bytes) -> Dict[str, Any]:
    out: Dict[str, Any] = {"timestamp": None, "seq": None, "metrics": []}
    for num, wt, v in _fields(payload):
        if num == 1 and wt == 0:
            out["timestamp"] = v
        elif num == 2 and wt == 2:
            out["metrics"].append(_metric(v))
        elif num == 3 and wt == 0:
            out["seq"] = v
    return out


class Tracker:
    """Device state from Sparkplug B; one per watch."""

    def __init__(self, metric: str = "state_code", active_values=(2,), alarm: str = "FAULT", context_max: int = 40):
        self.metric, self.active, self.alarm, self.context_max = metric, set(active_values), alarm, context_max
        self.aliases: Dict[Tuple[str, str], Dict[int, str]] = {}
        self.values: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self.seen: Dict[Tuple[str, str], float] = {}       # device -> time of its last message
        self.nodes: Dict[str, float] = {}                   # edge node -> time of its last message
        self.groups: Dict[str, str] = {}                    # edge node -> its group
        self.lock = threading.Lock()

    @staticmethod
    def parse_topic(topic: str) -> Optional[Tuple[str, str, str, str]]:
        """(group, message type, node, device) of spBv1.0/<group>/<type>/<node>/<device>, else None."""
        p = topic.split("/")
        if len(p) != 5 or p[0] != "spBv1.0":
            return None
        return p[1], p[2], p[3], p[4]

    def feed(self, topic: str, payload: bytes, now: Optional[float] = None) -> List[Tuple[str, bytes]]:
        now = time.time() if now is None else now
        p = topic.split("/")
        if len(p) == 4 and p[0] == "spBv1.0" and p[2] in ("NBIRTH", "NDATA"):
            with self.lock:
                self.nodes[p[3]] = now
                self.groups[p[3]] = p[1]
            return []
        t = self.parse_topic(topic)
        if t is None or t[1] not in ("DBIRTH", "DDATA", "DDEATH"):
            return []
        with self.lock:
            return self._feed(t, payload, now)

    def _feed(self, t, payload: bytes, now: float) -> List[Tuple[str, bytes]]:
        group, kind, node, device = t
        key = (node, device)
        self.nodes[node] = now
        self.groups[node] = group
        if kind == "DDEATH":
            self.values.pop(key, None)
            self.seen.pop(key, None)
            return []
        try:
            data = decode(payload)
        except (ValueError, IndexError, struct.error):
            return []
        self.seen[key] = now
        if kind == "DBIRTH":
            self.aliases[key] = {m["alias"]: m["name"] for m in data["metrics"] if m["alias"] is not None and m["name"]}
            self.values[key] = {}
        names = self.aliases.get(key, {})
        vals = self.values.setdefault(key, {})
        seen_metric = False
        for m in data["metrics"]:
            name = m["name"] or names.get(m["alias"])
            if not name:
                continue
            vals[name] = m["value"]
            seen_metric |= name == self.metric
        if not seen_metric or self.metric not in vals:
            return []
        state = vals[self.metric]
        context = {k: v for k, v in list(vals.items())[: self.context_max]}
        body = {"active": state in self.active, self.metric: state, "source": "sparkplug", "group": group,
                "node": node, "device": device, "message": kind, "timestamp": data["timestamp"], "metrics": context}
        return [(f"sparkplug/{node}.{device}/{self.alarm}", json.dumps(body, default=str).encode())]

    # ── reads for the operator's tools (plant_state, plant_command) ────────────────
    def devices(self) -> List[str]:
        """Every device seen alive, as "<node>.<device>"."""
        with self.lock:
            return sorted(f"{n}.{d}" for n, d in self.values)

    def has_device(self, node: str, device: str) -> bool:
        with self.lock:
            return (node, device) in self.values

    def has_node(self, node: str) -> bool:
        with self.lock:
            return node in self.nodes

    def group_of(self, node: str) -> Optional[str]:
        with self.lock:
            return self.groups.get(node)

    def snapshot(self, node: str, device: str, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """The latest values of one device and their age, or None when it was never seen."""
        now = time.time() if now is None else now
        with self.lock:
            key = (node, device)
            if key not in self.values:
                return None
            return {"asset": f"{node}.{device}", "age_s": round(now - self.seen.get(key, now), 1),
                    "in_alarm": self.values[key].get(self.metric) in self.active,
                    "values": dict(self.values[key])}
