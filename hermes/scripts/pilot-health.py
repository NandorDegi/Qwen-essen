#!/usr/bin/env python3
"""pilot-health: the operator's watchdog (a Hermes cron job with --no-agent; no model call).

Checks the pilot Spark and prints a message ONLY when something changed since the last run: a new
problem, a problem that got worse, or a recovery. Hermes delivers what this prints; empty output is
silent. The first run prints one baseline line, so the delivery path is proven at install.

Checks: the model server (/health and /v1/models), its container (running, restarts), memguard events,
MemAvailable, the disk of $HOME, SearXNG and its MCP endpoint (if phase 45 ran), the dsh web unit (if
phase 55 installed it). State: ~/pilot-logs/operator/health-state.json; one line per run in
health.jsonl (the daily report reads it). Settings: pilot-ops.json beside this file (phase 58).
Standard library only. Never prints a key.
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
OPS = json.loads((HERE / "pilot-ops.json").read_text())
X = lambda p: Path(os.path.expanduser(p))
STATE_DIR = X(OPS["state_dir"])
STATE_DIR.mkdir(parents=True, exist_ok=True)
STATE, HISTORY = STATE_DIR / "health-state.json", STATE_DIR / "health.jsonl"
RANK = {"ok": 0, "warn": 1, "crit": 2}


def key() -> str:
    try:
        return X(OPS["key_file"]).read_text().strip() if OPS.get("auth") == "key" else ""
    except OSError:
        return ""


def http(url, body=None, headers=None, timeout=8):
    h = dict(headers or {})
    data = json.dumps(body).encode() if body is not None else None
    if data is not None:
        h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=h, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(200_000)
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception as e:  # noqa: BLE001 - a refused or timed-out probe is a finding, not a crash
        return 0, type(e).__name__.encode()


def check_model(out):
    code, _ = http(f"{OPS['llm_url']}/health")
    if code != 200:
        out["model"] = ("crit", f"model server /health answers {code or 'nothing'} on {OPS['llm_url']}")
        return
    k = key()
    code, body = http(f"{OPS['llm_url']}/v1/models", headers={"Authorization": f"Bearer {k}"} if k else {})
    try:
        ids = [m["id"] for m in json.loads(body)["data"]] if code == 200 else []
    except (ValueError, KeyError):
        ids = []
    out["model"] = ("ok", f"{OPS['served_name']} serving") if OPS["served_name"] in ids else (
        "crit", f"/v1/models answers {code}, without {OPS['served_name']}")


def check_container(out, prev):
    try:
        r = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}} {{.RestartCount}} {{.State.StartedAt}}",
                            OPS["container"]], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as e:
        out["container"] = ("warn", f"docker not usable ({type(e).__name__})")
        return
    if r.returncode:
        out["container"] = ("crit", f"container {OPS['container']} does not exist")
        return
    running, restarts, started = r.stdout.split()
    last = (prev.get("_facts") or {}).get("started")
    if running != "true":
        out["container"] = ("crit", f"container {OPS['container']} is not running")
    elif last and last != started:
        out["container"] = ("warn", f"container {OPS['container']} restarted (restarts {restarts}, started {started[:19]}Z)")
    else:
        out["container"] = ("ok", f"container running, {restarts} restarts")
    out["_facts"]["started"] = started


def check_memguard(out, prev):
    p = X(OPS["memguard_log"])
    size = p.stat().st_size if p.exists() else 0
    before = (prev.get("_facts") or {}).get("memguard_size", size)
    out["_facts"]["memguard_size"] = size
    if size > before:
        with p.open() as f:
            f.seek(before)
            last = [ln.strip() for ln in f.read().splitlines() if ln.strip()][-1:]
        out["memguard"] = ("crit", f"memguard stopped the model: {last[0][:160] if last else 'see ' + str(p)}")
    else:
        out["memguard"] = ("ok", "no memguard event")


def check_memory(out):
    kb = next(int(l.split()[1]) for l in open("/proc/meminfo") if l.startswith("MemAvailable"))
    gib = kb / 1048576
    out["_facts"]["mem_gib"] = round(gib, 1)
    lvl = "crit" if gib < OPS["mem_crit_gib"] else "warn" if gib < OPS["mem_warn_gib"] else "ok"
    out["memory"] = (lvl, f"MemAvailable {gib:.1f} GiB")


def check_disk(out):
    u = shutil.disk_usage(os.path.expanduser("~"))
    pct = 100 * u.used / u.total
    out["_facts"]["disk_pct"] = round(pct, 1)
    lvl = "crit" if pct >= OPS["disk_crit_pct"] else "warn" if pct >= OPS["disk_warn_pct"] else "ok"
    out["disk"] = (lvl, f"home disk {pct:.0f} % used, {u.free / 1e9:.0f} GB free")


def check_search(out):
    s = OPS.get("search") or {}
    if not s.get("enabled"):
        return
    code, _ = http(f"{s['searxng']}/healthz")
    if code != 200:
        code, _ = http(f"{s['searxng']}/")
    out["searxng"] = ("ok", "SearXNG answers") if code == 200 else ("warn", f"SearXNG answers {code or 'nothing'}")
    code, _ = http(s["mcp"], {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "pilot-health", "version": "1"}}},
        headers={"Accept": "application/json, text/event-stream"})
    out["search_mcp"] = ("ok", "search MCP answers") if code == 200 else ("warn", f"search MCP answers {code or 'nothing'}")


def check_dsh(out):
    unit = OPS.get("dsh_unit")
    if not unit:
        return
    r = subprocess.run(["systemctl", "--user", "is-active", unit], capture_output=True, text=True)
    state = r.stdout.strip() or "unknown"
    out["dsh"] = ("ok", "dsh web UI running") if state == "active" else ("warn", f"dsh web unit is {state}")


def main():
    prev = json.loads(STATE.read_text()) if STATE.exists() else {}
    out = {"_facts": {}}
    for fn in (check_model, check_memory, check_disk, check_search, check_dsh):
        fn(out)
    check_container(out, prev)
    check_memguard(out, prev)
    now = time.strftime("%Y-%m-%d %H:%M", time.localtime())
    checks = {k: v for k, v in out.items() if not k.startswith("_")}
    worst = max((RANK[l] for l, _ in checks.values()), default=0)
    HISTORY.open("a").write(json.dumps({"t": int(time.time()), "worst": worst, **{k: l for k, (l, _) in checks.items()},
                                        **out["_facts"]}) + "\n")
    lines = []
    if not prev:
        bad = [f"- {k}: {m}" for k, (l, m) in checks.items() if l != "ok"]
        lines = [f"pilot operator {now}: first health check, " + ("all OK." if not bad else f"{len(bad)} finding(s):")] + bad
    else:
        pc = prev.get("checks") or {}
        for k, (l, m) in checks.items():
            was = (pc.get(k) or ["ok", ""])[0]
            if RANK[l] > RANK[was] or (l != "ok" and k in ("memguard", "container") and m != (pc.get(k) or ["", ""])[1]):
                lines.append(f"- {l.upper()} {k}: {m}")
            elif RANK[l] < RANK[was]:
                lines.append(f"- recovered {k}: {m}")
        if lines:
            lines.insert(0, f"pilot operator {now}:")
    # checked_at in words as well: a model converts epoch seconds badly (it dated a check a day early).
    STATE.write_text(json.dumps({"checked_at": time.strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)"), "t": int(time.time()),
                                 "checks": checks, "_facts": out["_facts"]}, indent=1))
    if lines:
        print("\n".join(lines))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - the operator must hear that the watchdog itself broke
        print(f"pilot operator: the health check failed ({type(exc).__name__}: {str(exc)[:200]})")
        sys.exit(0)
