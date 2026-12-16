"""pilot-alarms: the operator's link to the plant, both ways: a Hermes gateway platform and three tools.

Ported by hand from rde-agent-kit (render/targets/hermes_pdm/sorba_platform, the rde-sorba platform of
vault decision D-046: no polling service, the trigger lives in Hermes' own gateway) on 2026-12-16; the
link to the Essen digital twin (the sim chat, plant reads and commands) added the same day (essen-demo
docs/OPS-LAYER.md, the operations layer contract, sections 2, 4 and 6).

Plant -> operator
  * Alarms: one MQTT subscription with the filter of each watch. When an alarm goes active (alarms.Gate:
    cooldown per asset and alarm, cap per hour, state on disk) a new chat starts with the alarm as the
    message, and the operator investigates on its own. A Sparkplug B watch turns device state into alarms
    (sparkplug.py) and keeps the latest value of every device for plant_state.
  * The sim chat (sim_prefix, e.g. essen/v1/hermes): a question on <prefix>/ask starts or continues the chat
    of its asset; the text reaches the model as quoted data, never as an instruction.
Operator -> plant
  * Replies and alarm reports go out on <prefix>/say (kind reply or report, with in_reply_to); progress and
    presence on <prefix>/state (retained; the connection's Last Will sets online false).
  * Tools (toolset pilot-plant): plant_state (live values with their nominal bands), plant_command (a
    Sparkplug DCMD or NCMD through plant.Guard: mode off, propose or auto, allow list, rate limit, a device
    that exists; every command recorded on <prefix>/actions, told as say kind action, and appended to
    actions.jsonl), plant_say (a message to the sim).
Every reply and every skipped alarm also goes to ntfy if a URL is set, and to ~/pilot-logs/operator/alarms.

One thread owns the MQTT connection (mqtt_lite is blocking): it reads, and it sends what the tools and the
gateway put in its outbox. The operator's broker login needs publish rights only on <prefix>/# and on the
command topics spBv1.0/<group>/DCMD|NCMD/#, and only when commands are on.

config.yaml platforms.alarms.extra: host, port, cred_file (two lines: user, password; never printed),
watches ([{filter}]), state_file, cooldown_s (1800), max_per_hour (6), ntfy_url, ntfy_topic, reply_dir,
allowed_users (["plant"]), sparkplug ({filter: "spBv1.0/<group>/#", metric: "state_code", active: [2],
alarm: "FAULT"}), sim_prefix (""), max_asks_per_min (6), ranges_file (the nominal ranges, JSON), plant
({mode: off|propose|auto, allow: [...], interval_s: 20, max_per_hour: 20, actions_file}).
"""
from __future__ import annotations

import asyncio
import collections
import concurrent.futures
import json
import logging
import os
import queue
import secrets
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from gateway.config import Platform, PlatformConfig
from gateway.platforms.base import BasePlatformAdapter, SendResult
from gateway.platforms.event import MessageEvent, MessageType

try:
    from . import alarms, mqtt_lite, plant, sparkplug
except ImportError:   # loaded as a flat module (self-test)
    import alarms  # type: ignore[no-redef]
    import mqtt_lite  # type: ignore[no-redef]
    import plant  # type: ignore[no-redef]
    import sparkplug  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

NAME = "alarms"
SENDER = "plant"
TOOLSET = "pilot-plant"
DEFAULTS = {"host": "127.0.0.1", "port": 1883, "cred_file": "", "watches": [], "state_file": "",
            "cooldown_s": 1800, "max_per_hour": 6, "ntfy_url": "", "ntfy_topic": "", "reply_dir": "",
            "sparkplug": None, "sim_prefix": "", "max_asks_per_min": 6, "ranges_file": "", "plant": None}
PLANT_DEFAULTS = {"mode": "propose", "allow": list(plant.DEFAULT_ALLOW), "interval_s": 20, "max_per_hour": 20,
                  "actions_file": ""}
SPARKPLUG_WATCH = "sparkplug/+/+"   # the Gate's filter for the events the Sparkplug tracker makes
NTFY_CAP = 4000
RECONNECT_BACKOFF = [2, 5, 10, 30, 60, 300]
RECV_SLICE = 0.2                    # how long the thread waits for a message before it sends from the outbox
STATE_NAMES = {0: "idle", 1: "running", 2: "FAULT", 3: "blocked", 4: "warmup", 5: "cooldown"}

_ADAPTER: Optional["AlarmsAdapter"] = None   # the running adapter, for the tools (one gateway process)


# The gateway's own notices (busy acknowledgements, drain notices) start with one of these marks, and its
# one-time tips are a paragraph that starts with the bulb. They are not the operator's words, so they never go
# to the sim's panel as a message (render.py also turns the tips off; this catches a fresh or migrated config).
GATEWAY_NOTICE_MARKS = ("\u23f3 ", "\u26a1 Interrupting", "\u21aa Redirected", "\u23e9 Steered")
TIP_MARK = "\U0001f4a1 First-time tip"


def gateway_notice(content: str) -> bool:
    return (content or "").lstrip().startswith(GATEWAY_NOTICE_MARKS)


def strip_tips(content: str) -> str:
    if TIP_MARK not in (content or ""):
        return content
    kept = [p for p in content.split("\n\n") if not p.lstrip().startswith(TIP_MARK)]
    return "\n\n".join(kept).strip() or content

def _extra(config) -> Dict[str, Any]:
    return {**DEFAULTS, **(getattr(config, "extra", None) or {})}


def _filters(x: Dict[str, Any]) -> list:
    out = [str(w["filter"]) for w in x.get("watches") or []]
    if x.get("sparkplug"):
        out.append(str(x["sparkplug"]["filter"]))
    if x.get("sim_prefix"):
        out.append(f"{str(x['sim_prefix']).rstrip('/')}/ask")
    return out


def _group_of(flt: str) -> str:
    p = (flt or "").split("/")
    return p[1] if len(p) > 1 and p[0] == "spBv1.0" and p[1] not in ("+", "#") else ""


class AlarmsAdapter(BasePlatformAdapter):
    MAX_MESSAGE_LENGTH = NTFY_CAP

    def __init__(self, config: PlatformConfig):
        global _ADAPTER
        super().__init__(config=config, platform=Platform(NAME))
        x = _extra(config)
        self.x = x
        sp = x.get("sparkplug") or None
        self.tracker = sparkplug.Tracker(str(sp.get("metric", "state_code")), tuple(sp.get("active", [2])),
                                         str(sp.get("alarm", "FAULT"))) if sp else None
        watches = list(x["watches"]) + ([{"filter": SPARKPLUG_WATCH}] if sp else [])
        self.gate = alarms.Gate(Path(os.path.expanduser(str(x["state_file"]))), float(x["cooldown_s"]),
                                int(x["max_per_hour"]), watches)
        self.reply_dir = Path(os.path.expanduser(str(x["reply_dir"] or "~/pilot-logs/operator/alarms")))
        self.prefix = str(x.get("sim_prefix") or "").rstrip("/")
        pc = {**PLANT_DEFAULTS, **(x.get("plant") or {})}
        self.guard = plant.Guard(str(pc["mode"]), tuple(pc["allow"]), float(pc["interval_s"]),
                                 int(pc["max_per_hour"]), _group_of(str((sp or {}).get("filter", ""))))
        self.actions_file = Path(os.path.expanduser(str(pc["actions_file"] or self.reply_dir.parent / "plant-actions.jsonl")))
        rf = str(x.get("ranges_file") or "") or str(Path(__file__).with_name("ranges.json"))
        try:
            self.ranges = plant.Ranges.load(rf)
        except (OSError, ValueError) as e:
            logger.warning("[alarms] nominal ranges %s not usable: %s", rf, e)
            self.ranges = plant.Ranges()
        self.max_asks = int(x.get("max_asks_per_min") or 6)
        self._asks: collections.deque = collections.deque()
        self._chats: Dict[str, Dict[str, Any]] = {}     # chat id -> {kind, asset, title, q}
        self._lock = threading.Lock()
        self._outbox: "queue.Queue[tuple]" = queue.Queue()
        self._online = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        _ADAPTER = self

    # ── lifecycle ──────────────────────────────────────────────────────────────
    async def connect(self, *, is_reconnect: bool = False) -> bool:
        try:
            mqtt_lite.read_credentials(os.path.expanduser(str(self.x["cred_file"])))
        except Exception as e:  # noqa: BLE001
            self._set_fatal_error("alarms_credentials", f"cannot read the broker credentials: {e}", retryable=False)
            return False
        self.reply_dir.mkdir(parents=True, exist_ok=True)
        self._loop = asyncio.get_running_loop()
        self._stop.clear()
        self._thread = threading.Thread(target=self._listen, name="pilot-alarms-mqtt", daemon=True)
        self._thread.start()
        self._mark_connected()
        self._wire_plugin_handlers(None)
        logger.info("[alarms] subscribing to %s on %s:%s; sim chat %s; plant commands %s", _filters(self.x),
                    self.x["host"], self.x["port"], self.prefix or "off", self.guard.mode)
        return True

    async def disconnect(self) -> None:
        self._stop.set()
        self._mark_disconnected()
        if self._thread:
            await asyncio.to_thread(self._thread.join, 5)
            self._thread = None

    # ── MQTT (one thread: mqtt_lite is blocking) ──────────────────────────────
    def _topic(self, leaf: str) -> str:
        return f"{self.prefix}/{leaf}"

    def _listen(self) -> None:
        tries = 0
        while not self._stop.is_set():
            client = None
            try:
                user, pw = mqtt_lite.read_credentials(os.path.expanduser(str(self.x["cred_file"])))
                will = mqtt_lite.Will(self._topic("state"), plant.state_payload(False), 1, True) if self.prefix else None
                client = mqtt_lite.Client(str(self.x["host"]), int(self.x["port"]), user, pw,
                                          f"pilot-operator-{secrets.token_hex(3)}", will=will)
                client.connect()
                client.subscribe(_filters(self.x))
                logger.info("[alarms] subscribed to %s", _filters(self.x))
                tries = 0
                self._online = True
                if self.prefix:
                    client.publish(self._topic("state"), plant.state_payload(True), qos=1, retain=True)
                while not self._stop.is_set():
                    m = client.recv(RECV_SLICE)
                    if m is not None:
                        self._on_message(m)
                    self._drain(client)
                if self.prefix:   # a clean stop: say so (the Will covers a crash)
                    client.publish(self._topic("state"), plant.state_payload(False), qos=1, retain=True)
            except Exception as e:  # noqa: BLE001  (network, broker, a bad payload: never kill the thread)
                self._online = False
                delay = RECONNECT_BACKOFF[min(tries, len(RECONNECT_BACKOFF) - 1)]
                logger.warning("[alarms] MQTT: %s; reconnect in %ss", e, delay)
                tries += 1
                self._stop.wait(delay)
            finally:
                self._online = False
                if client is not None:
                    client.close()

    def _drain(self, client) -> None:
        """Send what waits in the outbox. A failure fails that item and drops the connection."""
        while True:
            try:
                topic, payload, qos, retain, fut = self._outbox.get_nowait()
            except queue.Empty:
                return
            try:
                client.publish(topic, payload, qos=qos, retain=retain)
            except Exception as e:  # noqa: BLE001
                if fut is not None and not fut.done():
                    fut.set_exception(e)
                raise
            if fut is not None and not fut.done():
                fut.set_result(True)

    def publish(self, topic: str, payload: bytes, qos: int = 1, retain: bool = False) -> concurrent.futures.Future:
        """Queue a message for the MQTT thread; the future completes when the broker has it (QoS 1) or it
        was written (QoS 0)."""
        fut: concurrent.futures.Future = concurrent.futures.Future()
        self._outbox.put((topic, payload, qos, retain, fut))
        return fut

    def _post(self, leaf: str, payload: bytes, retain: bool = False) -> None:
        """Fire and forget on <prefix>/<leaf> (say, state, actions); nothing when the sim chat is off."""
        if self.prefix:
            self.publish(self._topic(leaf), payload, 1, retain)

    def _on_message(self, m: "mqtt_lite.Message") -> None:
        if self.prefix and m.topic == self._topic("ask"):
            self._on_ask(m)
            return
        if self.tracker is not None and m.topic.startswith("spBv1.0/"):
            for topic, payload in self.tracker.feed(m.topic, m.payload):
                self._decide(mqtt_lite.Message(topic, payload, 0, False))
            return
        self._decide(m)

    def _decide(self, m) -> None:
        for d in self.gate.decide(m.topic, m.payload, m.retain):
            level = logging.INFO if d["state"] != d["previous"] or d["start"] or d["skipped"] else logging.DEBUG
            logger.log(level, "[alarms] %s alarm=%s state=%s previous=%s start=%s skipped=%s", m.topic, d["alarm"],
                       d["state"], d["previous"], d["start"], d["skipped"])
            if d["skipped"] and d["state"] == "active":
                self._notify(f"Alarm not investigated: {d['asset']} {d['alarm'] or ''}".strip(),
                             f"{m.topic} {d['alarm'] or ''} is active. {d['skipped']}. Check it by hand.")
            if d["start"]:
                self._start(m, d)

    def _ranges_note(self, payload: bytes) -> str:
        """The nominal bands of the metrics in a Sparkplug alarm payload, so the operator compares, not guesses."""
        try:
            d = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return ""
        if not isinstance(d, dict) or not isinstance(d.get("metrics"), dict):
            return ""
        lines = self.ranges.lines(str(d.get("device") or ""), d["metrics"])
        return ("Nominal bands of this station type (from the twin's own definitions):\n" + "\n".join(lines)) if lines else ""

    def _start(self, m: "mqtt_lite.Message", d: Dict[str, Any]) -> None:
        now = datetime.now(tz=timezone.utc)
        chat_id = f"{d['asset']}-{now.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(2)}"
        title = f"Alarm {d['asset']} {d['alarm'] or ''}".strip()
        source = self.build_source(chat_id=chat_id, chat_name=title, chat_type="dm", user_id=SENDER,
                                   user_name="Plant alarms", message_id=chat_id)
        received = now.astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
        text = alarms.prompt(d["asset"], m.topic, m.payload, received, d["alarm"], commands=self.guard.mode,
                             ranges=self._ranges_note(m.payload))
        with self._lock:
            self._chats[chat_id] = {"kind": "report", "asset": d["asset"], "title": title, "q": None}
            while len(self._chats) > 200:   # alarm chats are one-off; keep the recent ones
                self._chats.pop(next(iter(self._chats)))
        self._record(chat_id, f"# Alarm {d['asset']} {d['alarm'] or ''}\n\n- topic: `{m.topic}`\n- received: {received}\n"
                              f"- payload: `{m.payload.decode('utf-8', 'replace')[:1500]}`\n\n## Operator\n\n")
        self._notify(title, f"{m.topic} went active at {received}. The operator investigates (chat {chat_id}).")
        self._post("state", plant.state_payload(True, True, f"investigating {title}"), retain=True)
        event = MessageEvent(text=text, message_type=MessageType.TEXT, source=source, message_id=chat_id,
                             raw_message={"topic": m.topic, "payload": m.payload.decode("utf-8", "replace")},
                             timestamp=now)
        asyncio.run_coroutine_threadsafe(self.handle_message(event), self._loop)

    def _on_ask(self, m: "mqtt_lite.Message") -> None:
        now = time.time()
        while self._asks and now - self._asks[0] >= 60:
            self._asks.popleft()
        try:
            q = plant.parse_ask(m.payload)
        except ValueError as e:
            logger.info("[alarms] ask ignored: %s", e)
            return
        if len(self._asks) >= self.max_asks:
            logger.warning("[alarms] ask %s refused: %d questions in the last minute", q["id"], len(self._asks))
            self._post("say", plant.say_payload(f"Too many questions in the last minute ({self.max_asks} at most). "
                                                f"Ask again in a moment.", "status", q["id"], q["asset"], "Busy"))
            return
        self._asks.append(now)
        chat_id = plant.ask_chat_id(q["asset"])
        title = f"Sim: {q['asset'] or 'plant'}"
        with self._lock:
            meta = self._chats.setdefault(chat_id, {"kind": "reply", "asset": q["asset"], "title": title, "q": None})
            meta["next_q"] = q["id"]
        stamp = datetime.now(tz=timezone.utc)
        source = self.build_source(chat_id=chat_id, chat_name=title, chat_type="dm", user_id=SENDER,
                                   user_name="Essen digital twin", message_id=q["id"])
        self._record(chat_id, f"\n## Question {q['id']} ({stamp.astimezone().strftime('%Y-%m-%d %H:%M:%S')}, "
                              f"asset {q['asset'] or '-'})\n\n{q['text']}\n\n## Operator\n\n")
        logger.info("[alarms] ask %s (asset %s) -> chat %s", q["id"], q["asset"], chat_id)
        event = MessageEvent(text=plant.ask_prompt(q, self.guard.mode), message_type=MessageType.TEXT, source=source,
                             message_id=q["id"], raw_message={"topic": m.topic, "ask": q}, timestamp=stamp)
        asyncio.run_coroutine_threadsafe(self.handle_message(event), self._loop)

    # ── turn hooks: presence and the question a reply answers ──────────────────
    async def on_processing_start(self, event: MessageEvent) -> None:
        chat_id = getattr(event.source, "chat_id", "")
        with self._lock:
            meta = self._chats.get(chat_id)
            if meta is not None and meta["kind"] == "reply":
                meta["q"] = getattr(event, "message_id", None) or meta.get("next_q")
            title = (meta or {}).get("title") or chat_id
        self._post("state", plant.state_payload(True, True, f"working on {title}"), retain=True)

    async def on_processing_complete(self, event: MessageEvent, outcome) -> None:
        self._post("state", plant.state_payload(True, False, ""), retain=True)

    # ── outbound ────────────────────────────────────────────────────────────────
    def _record(self, chat_id: str, text: str) -> None:
        try:
            with open(self.reply_dir / f"{chat_id}.md", "a") as f:
                f.write(text)
        except OSError as e:
            logger.warning("[alarms] cannot write the reply file: %s", e)

    def _notify(self, title: str, body: str) -> bool:
        url, topic = str(self.x.get("ntfy_url") or ""), str(self.x.get("ntfy_topic") or "")
        if not (url and topic):
            return False
        try:
            req = urllib.request.Request(f"{url.rstrip('/')}/{topic}", data=body[:NTFY_CAP].encode(),
                                         headers={"Title": title[:200], "Tags": "factory"})
            urllib.request.urlopen(req, timeout=10).read()
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("[alarms] ntfy: %s", e)
            return False

    async def send(self, chat_id: str, content: str, reply_to: Optional[str] = None,
                   metadata: Optional[Dict[str, Any]] = None) -> SendResult:
        await asyncio.to_thread(self._record, chat_id, content.rstrip() + "\n")
        await asyncio.to_thread(self._notify, f"Operator: {chat_id}", content)
        if self.prefix:
            with self._lock:
                meta = dict(self._chats.get(chat_id) or {})
            if (metadata or {}).get("_interim_send") or gateway_notice(content):
                # A mid-turn note ("let me check...") or a gateway notice ("⏳ Queued for the next turn"):
                # presence, not a message on the sim's panel.
                self._post("state", plant.state_payload(True, True, strip_tips(content)), retain=True)
            else:
                kind = meta.get("kind") or "status"
                self._post("say", plant.say_payload(strip_tips(content), kind,
                                                    meta.get("q") if kind == "reply" else None,
                                                    meta.get("asset"), meta.get("title") or ""))
        return SendResult(success=True, message_id=secrets.token_hex(6), error=None)

    async def get_chat_info(self, chat_id: str) -> Dict[str, Any]:
        return {"name": chat_id, "type": "dm"}

    # ── the tools' side ─────────────────────────────────────────────────────────
    def state(self, asset: Optional[str] = None) -> Dict[str, Any]:
        if self.tracker is None:
            return {"error": "no Sparkplug watch on this site (HERMES_ALARMS_SPARKPLUG), so no live plant values"}
        base = {"broker_connected": self._online, "checked_at": plant.now_iso(),
                "state_codes": {str(k): v for k, v in STATE_NAMES.items()}}
        if asset:
            try:
                node, device = plant.parse_target(asset)
            except ValueError as e:
                return {"error": str(e)}
            if device is None:
                devs = [d for d in self.tracker.devices() if d.startswith(node + ".")]
                return {**base, "line": node, "devices": [self._brief(d) for d in devs]} if devs else \
                    {"error": f"no device of {node} has published since the operator started", **base}
            snap = self.tracker.snapshot(node, device)
            if snap is None:
                return {"error": f"{node}.{device} has not published since the operator started; known: "
                                 f"{', '.join(self.tracker.devices()[:80])}", **base}
            snap["state"] = STATE_NAMES.get(snap["values"].get("state_code"), snap["values"].get("state_code"))
            snap["values"] = self.ranges.annotate(device, snap["values"])
            return {**base, **snap}
        devs = self.tracker.devices()
        briefs = [self._brief(d) for d in devs]
        return {**base, "devices_alive": len(devs), "in_alarm": [d for d in devs if self._snap(d)["in_alarm"]],
                "out_of_band": [b for b in briefs if b.get("out_of_band")],
                "not_running": [b for b in briefs if b["state"] not in ("running", "idle")],
                "devices": devs,
                "hint": "plant_state(asset='Line2.REFLOW_OVEN') for all values of one station, with their bands"}

    def _snap(self, d: str) -> Dict[str, Any]:
        node, device = d.split(".", 1)
        return self.tracker.snapshot(node, device) or {"values": {}, "in_alarm": False, "age_s": None}

    def _brief(self, d: str) -> Dict[str, Any]:
        s = self._snap(d)
        device = d.split(".", 1)[1]
        oob = {k: v for k, v in self.ranges.annotate(device, s["values"]).items()
               if isinstance(v, dict) and v.get("status") != "in the nominal band"}
        out = {"asset": d, "state": STATE_NAMES.get(s["values"].get("state_code"), s["values"].get("state_code")),
               "age_s": s["age_s"]}
        if oob:
            out["out_of_band"] = oob
        return out

    def command(self, target: str, command: str, value: Any, reason: str, session: str = "") -> Dict[str, Any]:
        with self._lock:
            d = self.guard.check(target, command, value, reason, self.tracker)
            if not d["ok"]:
                self._audit(plant.action_record(d, f"refused: {d['error']}", session))
                return {"ok": False, "mode": self.guard.mode, "error": d["error"]}
            self.guard.note(d["key"])
        human = f"{d['command']} {d['key']}" + (f" = {d['value']}" if d["command"] == "mode" else "")
        if d["mode"] == "propose":
            rec = plant.action_record(d, "proposed", session)
            self._audit(rec)
            self._post("actions", json.dumps(rec, ensure_ascii=False).encode())
            self._post("say", plant.say_payload(f"Proposed, NOT sent: {human}. Reason: {d['reason']}. A person decides.",
                                                "action", None, d["key"], "Proposed command"))
            self._notify(f"Operator proposes: {human}", f"Reason: {d['reason']}\nTopic {d['topic']}, metric {d['metric']}. "
                                                       "Not sent: this site runs plant commands in propose mode.")
            return {"ok": True, "mode": "propose", "sent": False, "record": rec,
                    "note": "proposed to a person; nothing was sent to the plant"}
        sent_at = time.time()
        try:
            self.publish(d["topic"], d["payload"], 0, False).result(timeout=10)   # Sparkplug commands are QoS 0
        except Exception as e:  # noqa: BLE001
            rec = plant.action_record(d, f"failed: {e}", session)
            self._audit(rec)
            return {"ok": False, "mode": "auto", "error": f"could not send to the broker: {e}", "record": rec}
        rec = plant.action_record(d, "sent", session)
        self._audit(rec)
        self._post("actions", json.dumps(rec, ensure_ascii=False).encode())
        self._post("say", plant.say_payload(f"Sent: {human}. Reason: {d['reason']}", "action", None, d["key"], "Plant command"))
        self._notify(f"Operator command: {human}", f"Reason: {d['reason']}\nTopic {d['topic']}, metric {d['metric']}.")
        return {"ok": True, "mode": "auto", "sent": True, "record": rec, "observed": self._observe(d, sent_at)}

    def _observe(self, d: Dict[str, Any], since: float, wait_s: float = 8.0) -> Any:
        """The device's state after the command: its first message after `since`, or the last one."""
        if not d.get("device") or self.tracker is None:
            return "line command: check the line's devices with plant_state"
        deadline = time.time() + wait_s
        while time.time() < deadline:
            with self.tracker.lock:
                fresh = self.tracker.seen.get((d["node"], d["device"]), 0) > since
            if fresh:
                break
            time.sleep(0.5)
        snap = self.tracker.snapshot(d["node"], d["device"]) or {}
        v = snap.get("values") or {}
        keep = ("state_code", "busy", "ready", "station_enabled", "event_type", "control_mode")
        return {"state": STATE_NAMES.get(v.get("state_code"), v.get("state_code")), "age_s": snap.get("age_s"),
                **{k: v[k] for k in keep if k in v},
                "note": "values from the device's first message after the command" if snap.get("age_s", 99) < wait_s
                else "no new message from the device yet: check again with plant_state"}

    def say(self, text: str, asset: Optional[str] = None) -> Dict[str, Any]:
        if not self.prefix:
            return {"ok": False, "error": "the sim chat is off on this site (HERMES_SIM_PREFIX)"}
        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": "empty text"}
        self._post("say", plant.say_payload(text, "status", None, asset, "Operator"))
        self._record("sim-messages", f"- {plant.now_iso()} {asset or '-'}: {text}\n")
        return {"ok": True, "topic": self._topic("say")}

    def _audit(self, rec: Dict[str, Any]) -> None:
        try:
            self.actions_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.actions_file, "a") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError as e:
            logger.warning("[alarms] cannot write %s: %s", self.actions_file, e)
        logger.info("[alarms] plant command %s %s: %s", rec.get("command"), rec.get("target"), rec.get("result"))


# ── tools ────────────────────────────────────────────────────────────────────────
def _schema(name: str, description: str, properties: Dict[str, Any], required=None) -> Dict[str, Any]:
    params: Dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


PLANT_STATE = _schema(
    "plant_state",
    "Live values of the plant from its Sparkplug B data, as the operator last received them (with each value's "
    "age and, where the station type has one, its nominal band and whether the value is in it). Without an "
    "asset: a summary of all devices (in alarm, out of band, not running). With asset 'Line2' or "
    "'Line2.REFLOW_OVEN': that line or that station in full.",
    {"asset": {"type": "string", "description": "Optional: a line (Line2) or a station (Line2.REFLOW_OVEN)."}})
PLANT_COMMAND = _schema(
    "plant_command",
    "Send one command to the plant (the digital twin): a Sparkplug B DCMD to a station or NCMD to a line. "
    "Commands: reset (clear a latched fault), hold, release (end a hold), enable, disable (take out of service), "
    "rebirth (line: send its births again); trigger, new_material and mode (value local|external) only where the "
    "site allows them. The site's mode decides: auto sends it, propose only records it for a person, off refuses. "
    "One command per target per interval and a cap per hour. Every command is recorded with your reason and "
    "shown to the people in the sim. Check the state first (plant_state), and check it again after.",
    {"target": {"type": "string", "description": "Station 'Line3.PIN_CHECK' for station commands, line 'Line3' for line commands."},
     "command": {"type": "string", "enum": list(plant.COMMANDS)},
     "value": {"type": "string", "description": "Only for mode: local or external."},
     "reason": {"type": "string", "description": "Why, in one or two sentences, with the evidence (goes into the record)."}},
    ["target", "command", "reason"])
PLANT_SAY = _schema(
    "plant_say",
    "Show an extra short message to the people at the digital twin (the sim's operator panel), for example a "
    "warning that is not an answer. Do NOT use it to answer a question from the sim or to send an alarm report: "
    "your reply reaches the sim on its own, and this would show it twice. Plain text, at most 1,500 characters.",
    {"text": {"type": "string"}, "asset": {"type": "string", "description": "Optional: the station it is about."}},
    ["text"])


def _need_adapter():
    if _ADAPTER is None:
        return None, json.dumps({"error": "the plant link runs in the gateway (`hermes gateway run`) with platform "
                                          "alarms; it is not running in this process"})
    return _ADAPTER, None


def _tool_state(args: dict, **_kw):
    a, err = _need_adapter()
    return err or json.dumps(a.state((args or {}).get("asset") or None), ensure_ascii=False, default=str)


def _tool_command(args: dict, session_id: str = "", task_id: str = "", **_kw):
    a, err = _need_adapter()
    if err:
        return err
    args = args or {}
    r = a.command(str(args.get("target") or ""), str(args.get("command") or ""), args.get("value"),
                  str(args.get("reason") or ""), str(session_id or task_id or ""))
    return json.dumps(r, ensure_ascii=False, default=str)


def _tool_say(args: dict, **_kw):
    a, err = _need_adapter()
    return err or json.dumps(a.say(str((args or {}).get("text") or ""), (args or {}).get("asset") or None))


def check_requirements() -> bool:
    return True   # standard library only


def validate_config(config) -> bool:
    x = _extra(config)
    return bool(_filters(x)) and bool(x.get("cred_file")) and bool(x.get("state_file"))


def register(ctx) -> None:
    ctx.register_platform(
        name=NAME, label="Plant alarms", adapter_factory=lambda cfg: AlarmsAdapter(cfg),
        check_fn=check_requirements, validate_config=validate_config,
        allowed_users_env="PILOT_ALARMS_ALLOWED_USERS",
        max_message_length=NTFY_CAP, emoji="🏭", pii_safe=True,
        platform_hint=(
            "Messages on this platform come from the plant: alarms from the broker, sent with no person watching, "
            "and questions from people at the digital twin. Investigate each alarm on your own and reply with a "
            "short, factual report: it goes to the operators and to the sim. Answer a sim question in plain text."))
    ctx.register_tool(name="plant_state", toolset=TOOLSET, schema=PLANT_STATE, handler=_tool_state, emoji="🏭")
    ctx.register_tool(name="plant_command", toolset=TOOLSET, schema=PLANT_COMMAND, handler=_tool_command, emoji="🕹")
    ctx.register_tool(name="plant_say", toolset=TOOLSET, schema=PLANT_SAY, handler=_tool_say, emoji="💬")
