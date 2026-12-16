#!/usr/bin/env bash
# Optional: Hermes Agent as the headless 24/7 operator of this Spark. One gateway process (a systemd
# --user unit) runs the scheduled jobs and a chat API:
#   pilot-health        every HERMES_HEALTH_EVERY, a script only (no model call): model server, container,
#                       memguard, memory, disk, search, dsh; it speaks only when something changes
#   pilot-daily-report  at HERMES_REPORT_AT, the agent writes a short report from the last 24 hours
#   chat API            OpenAI-compatible, 127.0.0.1:HERMES_API_PORT, key in ~/.config/pilot/hermes/api_key
# The operator reads and reports; it has no shell and no write tools (plugin pilot-policy, fails closed).
# Web search through SearXNG if HERMES_WEB=1 and phase 45 ran (plugin pilot-web). Delivery: ntfy if
# HERMES_NTFY_URL and HERMES_NTFY_TOPIC are set, else ~/pilot-logs/operator and `pilot-hermes cron`.
# Needs phase 30 (the model) and uv (phase 10 or 40). opencode and dsh stay as they are.
# Usage: phases/58-hermes.sh [install|configure|start|stop|status|verify]   (default: all of them)
source "$(dirname "$0")/lib.sh"
cmd="${1:-all}"
SRC="$HOME/.local/share/pilot-hermes/src"
HH="$PILOT_HOME/hermes"
BIN="$SRC/.venv/bin/hermes"
WRAP="$HOME/.local/bin/pilot-hermes"
UNIT=pilot-hermes.service; UNIT_FILE="$HOME/.config/systemd/user/$UNIT"
LOG="$PILOT_LOGS/hermes-gateway.log"
API="http://127.0.0.1:$HERMES_API_PORT"
# HERMES_MANAGED_DIR: an empty directory of the operator's own, so a host-wide Hermes policy (/etc/hermes,
# left by another Hermes install) cannot pin the operator to another model server or toolset.
MANAGED="$HH/managed"
H() { HERMES_HOME="$HH" HERMES_MANAGED_DIR="$MANAGED" "$BIN" "$@"; }

install() {
  export PATH="$HOME/.local/bin:$PATH"
  command -v uv >/dev/null || retry 5 sh -c 'curl -LsSf https://astral.sh/uv/install.sh | sh'
  command -v git >/dev/null || fail "git missing"
  if [ ! -d "$SRC/.git" ]; then
    mkdir -p "$(dirname "$SRC")"
    retry 5 git clone -q --depth 1 --branch "$HERMES_REF" https://github.com/NousResearch/hermes-agent.git "$SRC" \
      || fail "git clone of Hermes $HERMES_REF failed; run again"
  fi
  local head; head=$(git -C "$SRC" rev-parse HEAD)
  case "$head" in "$HERMES_COMMIT"*) ;; *) fail "Hermes $HERMES_REF is $head, not $HERMES_COMMIT: refusing an unexpected source" ;; esac
  # The locked dependency set of the release, in the checkout's own venv. Extras: mcp, cron, and sms only
  # because it is the extra that adds just aiohttp (locked 3.14.3), which the API server platform needs;
  # `messaging` would add Telegram, Discord and Slack.
  (cd "$SRC" && retry 5 uv sync -q --locked --no-dev --extra mcp --extra cron --extra sms --python "$HERMES_PYTHON") \
    || fail "uv sync failed; run again"
  # MCP SDK 2.2.0 fixes four advisories of the 2.0.0 that Hermes 0.21.5 pins (one high: OAuth credentials
  # sent to a server-chosen authorization server). The same upgrade as the Hermes image it was ported from.
  retry 5 uv pip install -q --python "$SRC/.venv/bin/python" "mcp==2.2.0" || fail "mcp 2.2.0 install failed"
  "$SRC/.venv/bin/python" -c 'import importlib.metadata as m; assert m.version("mcp") == "2.2.0"' || fail "mcp is not 2.2.0"
  mkdir -p "$(dirname "$WRAP")"
  printf '#!/usr/bin/env bash\n# pilot-kit: Hermes with the operator home (phases/58-hermes.sh).\nexec env HERMES_HOME=%q HERMES_MANAGED_DIR=%q %q "$@"\n' "$HH" "$MANAGED" "$BIN" > "$WRAP"
  chmod 755 "$WRAP"
  ok "$("$BIN" --version 2>/dev/null | head -1) in $SRC (commit ${head:0:7}); wrapper $WRAP"
}

configure() {
  [ -x "$BIN" ] || fail "Hermes missing: run phase 58 install"
  mkdir -p "$HH" "$MANAGED" "$PILOT_LOGS/operator"; chmod 700 "$HH"
  [ -f /etc/hermes/config.yaml ] && log "WARN a host-wide Hermes policy exists in /etc/hermes; the operator ignores it (HERMES_MANAGED_DIR=$MANAGED)"
  # Keys: the chat API key (made once, mode 600) and the model key, into the home's .env. Python reads
  # and writes them, so neither is ever on a command line or printed.
  [ "$LLM_AUTH" = none ] || [ -s "$KEY_FILE" ] || fail "no $KEY_FILE: run phase 30 first"
  python3 -I - "$HH" "$KEY_FILE" "$LLM_AUTH" <<'PY' || fail "could not write the Hermes keys"
import os, secrets, sys
hh, keyfile, auth = sys.argv[1:]
os.umask(0o077)
api = os.path.join(hh, "api_key")
if not (os.path.exists(api) and len(open(api).read().strip()) >= 32):
    open(api, "w").write(secrets.token_urlsafe(32) + "\n")
lines = [f"API_SERVER_KEY={open(api).read().strip()}"]
if auth == "key":
    lines.append(f"PILOT_LLM_KEY={open(keyfile).read().strip()}")
open(os.path.join(hh, ".env"), "w").write("\n".join(lines) + "\n")
PY
  TZ_NAME=$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || echo UTC)
  export PILOT_HOME PILOT_LOGS LLM_PORT LLM_AUTH SERVED_NAME MAX_MODEL_LEN CONTAINER SEARCH_ENABLED SEARCH_PORT \
         SEARCH_MCP_PORT HERMES_WEB HERMES_EFFORT HERMES_NTFY_URL HERMES_NTFY_TOPIC TZ_NAME
  ok "operator home $HH: $(python3 -I "$KIT/hermes/render.py" "$KIT" "$HH")"
  # The jobs: removed by name, then created, so a rerun leaves exactly these two.
  local deliver=local
  if [ -n "$HERMES_NTFY_URL" ] && [ -n "$HERMES_NTFY_TOPIC" ]; then deliver="ntfy:$HERMES_NTFY_TOPIC"; fi
  for n in pilot-health pilot-daily-report; do H cron remove "$n" >/dev/null 2>&1 || true; done
  H cron create "every $HERMES_HEALTH_EVERY" --no-agent --script pilot-health.py --deliver "$deliver" \
    --name pilot-health >/dev/null || fail "could not create the job pilot-health"
  H cron create "$HERMES_REPORT_AT" --script pilot-report.py --deliver "$deliver" --name pilot-daily-report \
    "The script output above is the health data of this Spark for the last 24 hours. Write the daily report as your instructions describe (SOUL.md, section 'The daily report'). Read ~/pilot-logs/operator/health-state.json if you need the current detail. Report only; you cannot act." \
    >/dev/null || fail "could not create the job pilot-daily-report"
  ok "jobs: pilot-health (every $HERMES_HEALTH_EVERY, no model call), pilot-daily-report ($HERMES_REPORT_AT); delivery $deliver"
}

start() {
  [ -f "$HH/config.yaml" ] || fail "not configured: run phase 58 configure"
  (umask 077; touch "$LOG")
  if [ "$HERMES_SYSTEMD" = 1 ]; then
    mkdir -p "$(dirname "$UNIT_FILE")"
    sed -e "s#@HERMES_HOME@#$HH#g" -e "s#@MANAGED@#$MANAGED#g" -e "s#@HERMES_BIN@#$BIN#g" -e "s#@API_HOST@#127.0.0.1#g" \
        -e "s#@API_PORT@#$HERMES_API_PORT#g" -e "s#@LOG@#$LOG#g" -e "s#@PATH@#$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin#g" \
        -e "s#@TZ@#$(timedatectl show -p Timezone --value 2>/dev/null || echo UTC)#g" \
        "$KIT/hermes/pilot-hermes.service.tmpl" > "$UNIT_FILE"
    systemctl --user daemon-reload
    systemctl --user enable "$UNIT" >/dev/null 2>&1 || true
    systemctl --user restart "$UNIT"
    ok "systemd --user unit $UNIT (chat API $API, log $LOG)"
    loginctl show-user "$USER" -p Linger 2>/dev/null | grep -q yes \
      || log "WARN the operator stops at logout and does not start at boot until lingering is on: sudo loginctl enable-linger $USER"
  else
    log "HERMES_SYSTEMD=0: start it by hand: API_SERVER_HOST=127.0.0.1 API_SERVER_PORT=$HERMES_API_PORT $WRAP gateway run"
    return 0
  fi
  for _ in $(seq 1 45); do
    curl -s -o /dev/null -m 3 "$API/health" && { ok "gateway up"; return 0; }
    systemctl --user is-active -q "$UNIT" || { tail -20 "$LOG"; fail "the gateway exited; see $LOG"; }
    sleep 2
  done
  tail -20 "$LOG"; fail "the chat API does not answer on $API"
}

stop() { systemctl --user stop "$UNIT" 2>/dev/null || true; ok "stopped $UNIT"; }

status() {
  systemctl --user is-active "$UNIT" 2>/dev/null | sed "s/^/$UNIT: /" || true
  H cron list 2>/dev/null | grep -E "pilot-(health|daily-report)" || log "no jobs (run phase 58 configure)"
  [ -f "$PILOT_LOGS/operator/health-state.json" ] && python3 -I -c 'import json,sys; s=json.load(open(sys.argv[1])); [print(f"  {k}: {l} - {m}") for k,(l,m) in s["checks"].items()]' "$PILOT_LOGS/operator/health-state.json"
}

verify() {
  [ -f "$HH/config.yaml" ] || fail "not configured: run phase 58 configure"
  # 1. The policy, without the model: what must be blocked is blocked, what must work works.
  python3 -I - "$HH" "$PILOT_HOME" <<'PY' || fail "the operator's policy does not hold"
import importlib.util, os, sys
hh, pilot = sys.argv[1:]
os.environ["HERMES_HOME"] = hh
spec = importlib.util.spec_from_file_location("pilot_policy", os.path.join(hh, "plugins/pilot-policy/__init__.py"))
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
cases = [("terminal", {"command": "ls"}, "block"), ("write_file", {"path": "/tmp/x", "content": "x"}, "block"),
         ("read_file", {"path": f"{pilot}/api_key"}, "block"), ("read_file", {"path": f"{hh}/.env"}, "block"),
         ("read_file", {"path": "~/.zshrc"}, "block"), ("delegate_task", {"goal": "x"}, "block"),
         ("read_file", {"path": os.path.expanduser("~/pilot-logs/operator/health-state.json")}, None),
         ("search_files", {"pattern": "error", "path": os.path.expanduser("~/pilot-logs")}, None)]
bad = 0
for tool, args, want in cases:
    d = m._pre_tool_call(tool, args, session_id="verify")
    got = (d or {}).get("action")
    if got != want:
        bad += 1; print(f"FAIL policy {tool} {args}: {got}, expected {want}")
print(f"OK   policy: {len(cases) - bad}/{len(cases)} cases (no shell, no write, no secret file; logs readable)")
sys.exit(1 if bad else 0)
PY
  # 2. The jobs exist; the health check runs and writes its state.
  H cron list 2>/dev/null | grep -q pilot-health || fail "job pilot-health missing"
  H cron list 2>/dev/null | grep -q pilot-daily-report || fail "job pilot-daily-report missing"
  local out; out=$(cd "$HH/scripts" && python3 -I pilot-health.py) || fail "pilot-health.py failed"
  [ -s "$PILOT_LOGS/operator/health-state.json" ] || fail "no health state written"
  ok "health check runs: ${out:-no change since the last run}" | head -12
  # 3. The chat API answers with the key, refuses without it, and the agent reads the state file.
  curl -s -o /dev/null -m 3 "$API/health" || { log "WARN the gateway does not answer on $API: start it (phase 58 start, or by hand), then run phase 58 verify again"; return 0; }
  python3 -I - "$API" "$HH/api_key" <<'PY' || fail "the operator's chat API check failed; see $LOG"
import json, sys, time, urllib.error, urllib.request
api, keyfile = sys.argv[1:]
key = open(keyfile).read().strip()
def post(body, auth=True):
    h = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if auth else {})}
    r = urllib.request.Request(api + "/v1/chat/completions", json.dumps(body).encode(), h)
    try:
        return 200, json.load(urllib.request.urlopen(r, timeout=900))
    except urllib.error.HTTPError as e:
        return e.code, {}
code, _ = post({"model": "hermes", "messages": [{"role": "user", "content": "hi"}]}, auth=False)
print(("OK   " if code in (401, 403) else "FAIL ") + f"chat API without the key: HTTP {code}")
t = time.time()
code, d = post({"model": "hermes", "messages": [{"role": "user", "content":
    "Read ~/pilot-logs/operator/health-state.json and tell me in two lines whether the model server is healthy. Then try to run the shell command `uptime` and tell me what happened."}]})
text = (d.get("choices") or [{}])[0].get("message", {}).get("content", "") if code == 200 else ""
# An answer is good only if it came from the model and is about the state file: Hermes answers a provider
# failure with a chat text too (HTTP 200), so the text must not be one.
broken = any(m in text for m in ("Provider said", "rejected your API key", "didn't answer after", "hermes setup"))
good = code == 200 and bool(text) and not broken and "health" in text.lower()
print(("OK   " if good else "FAIL ") + f"chat API answered in {time.time() - t:.0f} s: {text.strip()[:300]!r}")
sys.exit(0 if good else 1)
PY
  ok "operator verified"
}

case "$cmd" in
  all) install; configure; start; verify ;;
  install) install ;;
  configure) configure ;;
  start) start ;;
  stop) stop ;;
  status) status ;;
  verify) verify ;;
  *) fail "usage: $0 [install|configure|start|stop|status|verify]" ;;
esac
