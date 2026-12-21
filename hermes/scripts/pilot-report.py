#!/usr/bin/env python3
"""pilot-report: the data of the operator's daily report (a Hermes cron job; this output goes into the
agent's prompt, and the agent writes the report from it).

Summarises the last 24 hours of health.jsonl (written by pilot-health.py), the current state, memguard
events and the error lines of the model container's log. Also saves the summary as
~/pilot-logs/operator/daily-<date>.json. Standard library only. Never prints a key.
"""
import json
import os
import re
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
OPS = json.loads((HERE / "pilot-ops.json").read_text())
STATE_DIR = Path(os.path.expanduser(OPS["state_dir"]))
SECRET = re.compile(r"(?i)\b(?:bearer\s+\S+|(?:api[_-]?key|token|secret|password)\s*[:=]\s*\S+)|sk-[A-Za-z0-9]{16,}")


def history(since):
    p = STATE_DIR / "health.jsonl"
    if not p.exists():
        return []
    rows = []
    for line in p.read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("t", 0) >= since:
            rows.append(r)
    return rows


def container_errors(hours=24):
    try:
        r = subprocess.run(["docker", "logs", "--since", f"{hours}h", OPS["container"]],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return {"available": False}
    lines = (r.stdout + r.stderr).splitlines()
    err = [l for l in lines if re.search(r"\b(ERROR|CRITICAL|Traceback|OutOfMemory|CUDA error)\b", l)]
    return {"available": True, "lines": len(lines), "error_lines": len(err),
            "last_errors": [SECRET.sub("<redacted>", l)[:240] for l in err[-5:]]}


def main():
    now = int(time.time())
    rows = history(now - 86400)
    checks = sorted({k for r in rows for k in r if k not in ("t", "worst", "started", "memguard_size", "mem_gib", "disk_pct")})
    summary = {
        "generated": time.strftime("%Y-%m-%d %H:%M %Z"),
        "runs_24h": len(rows),
        "runs_all_ok": sum(1 for r in rows if r.get("worst") == 0),
        "not_ok_by_check": {c: sum(1 for r in rows if r.get(c) not in (None, "ok")) for c in checks},
        "mem_available_gib": {"min": min((r["mem_gib"] for r in rows if "mem_gib" in r), default=None),
                              "last": rows[-1].get("mem_gib") if rows else None},
        "disk_used_pct": {"first": rows[0].get("disk_pct") if rows else None, "last": rows[-1].get("disk_pct") if rows else None},
        "container_starts_24h": len({r["started"] for r in rows if r.get("started")}),
        "current": json.loads((STATE_DIR / "health-state.json").read_text()).get("checks") if (STATE_DIR / "health-state.json").exists() else None,
        "model_container_log": container_errors(),
    }
    (STATE_DIR / f"daily-{time.strftime('%Y-%m-%d')}.json").write_text(json.dumps(summary, indent=1))
    print("Health data of the last 24 hours (health check every few minutes; 'worst' 0 = all OK):")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
