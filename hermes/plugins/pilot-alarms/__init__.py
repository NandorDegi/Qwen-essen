"""pilot-alarms: a Hermes gateway platform that turns plant alarms on an MQTT broker into operator turns.

Ported by hand from rde-agent-kit (render/targets/hermes_pdm/sorba_platform, the rde-sorba platform of
vault decision D-046: no polling service, the trigger lives in Hermes' own gateway) on 2026-12-16.

The adapter holds one MQTT subscription with the filter of each watch. When an alarm goes active
(alarms.Gate: cooldown per asset and alarm, cap per hour, state on disk), it starts a new chat with the
alarm as the message, and the operator investigates on its own. Its reply, and every alarm it skipped,
go to ntfy if a URL is set, and always to ~/pilot-logs/operator/alarms/<chat>.md.

The adapter never publishes to the broker: the operator's MQTT login only needs to subscribe.

config.yaml platforms.alarms.extra: host, port, cred_file (two lines: user, password; never printed),
watches ([{filter}]), state_file, cooldown_s (1800), max_per_hour (6), ntfy_url, ntfy_topic,
reply_dir, allowed_users (["plant"]: the one sender this platform has), and optionally sparkplug
({filter: "spBv1.0/<group>/#", metric: "state_code", active: [2], alarm: "FAULT"}): a Sparkplug B
device is in alarm while that metric has one of those values (sparkplug.py).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import threading
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from gateway.config import Platform, PlatformConfig
from gateway.platforms.base import BasePlatformAdapter, SendResult
from gateway.platforms.event import MessageEvent, MessageType

try:
    from . import alarms, mqtt_lite, sparkplug
except ImportError:   # loaded as a flat module (self-test)
    import alarms  # type: ignore[no-redef]
    import mqtt_lite  # type: ignore[no-redef]
    import sparkplug  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

NAME = "alarms"
SENDER = "plant"
DEFAULTS = {"host": "127.0.0.1", "port": 1883, "cred_file": "", "watches": [], "state_file": "",
            "cooldown_s": 1800, "max_per_hour": 6, "ntfy_url": "", "ntfy_topic": "", "reply_dir": "",
            "sparkplug": None}
SPARKPLUG_WATCH = "sparkplug/+/+"   # the Gate's filter for the events the Sparkplug tracker makes
NTFY_CAP = 4000
RECONNECT_BACKOFF = [2, 5, 10, 30, 60, 300]


def _extra(config) -> Dict[str, Any]:
    return {**DEFAULTS, **(getattr(config, "extra", None) or {})}


def _filters(x: Dict[str, Any]) -> list:
    out = [str(w["filter"]) for w in x.get("watches") or []]
    if x.get("sparkplug"):
        out.append(str(x["sparkplug"]["filter"]))
    return out


class AlarmsAdapter(BasePlatformAdapter):
    MAX_MESSAGE_LENGTH = NTFY_CAP

    def __init__(self, config: PlatformConfig):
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
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()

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
        logger.info("[alarms] subscribing to %s on %s:%s", _filters(self.x), self.x["host"], self.x["port"])
        return True

    async def disconnect(self) -> None:
        self._stop.set()
        self._mark_disconnected()
        if self._thread:
            await asyncio.to_thread(self._thread.join, 5)
            self._thread = None

    # ── MQTT (a thread: mqtt_lite is blocking) ─────────────────────────────────
    def _listen(self) -> None:
        tries = 0
        while not self._stop.is_set():
            client = None
            try:
                user, pw = mqtt_lite.read_credentials(os.path.expanduser(str(self.x["cred_file"])))
                client = mqtt_lite.Client(str(self.x["host"]), int(self.x["port"]), user, pw,
                                          f"pilot-operator-{secrets.token_hex(3)}")
                client.connect()
                client.subscribe(_filters(self.x))
                logger.info("[alarms] subscribed to %s", _filters(self.x))
                tries = 0
                while not self._stop.is_set():
                    m = client.recv(1.0)
                    if m is not None:
                        self._on_alarm(m)
            except Exception as e:  # noqa: BLE001  (network, broker, a bad payload: never kill the thread)
                delay = RECONNECT_BACKOFF[min(tries, len(RECONNECT_BACKOFF) - 1)]
                logger.warning("[alarms] MQTT: %s; reconnect in %ss", e, delay)
                tries += 1
                self._stop.wait(delay)
            finally:
                if client is not None:
                    client.close()

    def _on_alarm(self, m: "mqtt_lite.Message") -> None:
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

    def _start(self, m: "mqtt_lite.Message", d: Dict[str, Any]) -> None:
        now = datetime.now(tz=timezone.utc)
        chat_id = f"{d['asset']}-{now.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(2)}"
        source = self.build_source(chat_id=chat_id, chat_name=f"Alarm {d['asset']} {d['alarm'] or ''}".strip(),
                                   chat_type="dm", user_id=SENDER, user_name="Plant alarms", message_id=chat_id)
        received = now.astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
        text = alarms.prompt(d["asset"], m.topic, m.payload, received, d["alarm"])
        self._record(chat_id, f"# Alarm {d['asset']} {d['alarm'] or ''}\n\n- topic: `{m.topic}`\n- received: {received}\n"
                              f"- payload: `{m.payload.decode('utf-8', 'replace')[:1500]}`\n\n## Operator\n\n")
        self._notify(f"Alarm: {d['asset']} {d['alarm'] or ''}".strip(),
                     f"{m.topic} went active at {received}. The operator investigates (chat {chat_id}).")
        event = MessageEvent(text=text, message_type=MessageType.TEXT, source=source, message_id=chat_id,
                             raw_message={"topic": m.topic, "payload": m.payload.decode("utf-8", "replace")},
                             timestamp=now)
        asyncio.run_coroutine_threadsafe(self.handle_message(event), self._loop)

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
        return SendResult(success=True, message_id=secrets.token_hex(6), error=None)

    async def get_chat_info(self, chat_id: str) -> Dict[str, Any]:
        return {"name": chat_id, "type": "dm"}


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
            "Messages on this platform are plant alarms from the broker, sent with no person watching. "
            "Investigate each one on your own and reply with a short, factual report: it goes to the operators."))
