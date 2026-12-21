#!/usr/bin/env bash
# Optional: Hermes Agent as the headless 24/7 operator of this Spark. One gateway process (a systemd
# --user unit) runs the scheduled jobs and a chat API:
#   plant alarms        HERMES_ALARMS_HOST: each alarm that goes active on the broker starts one operator
#                       turn that investigates and reports (plugin pilot-alarms; no poll)
#   chat API            OpenAI-compatible, 127.0.0.1:HERMES_API_PORT, key in ~/.config/pilot/hermes/api_key
#   self-check          only with HERMES_SELFCHECK=1: a script every HERMES_HEALTH_EVERY and a daily report
# Its terminal and file tools run in one isolated Docker container (HERMES_SANDBOX=docker) that sees
# ~/pilot-logs and ~/pilot-kit read-only; plugin pilot-policy (fails closed) guards every call.
# Web search through SearXNG if HERMES_WEB=1 and phase 45 ran (plugin pilot-web). Delivery: ntfy if
# HERMES_NTFY_URL and HERMES_NTFY_TOPIC are set, else ~/pilot-logs/operator and `pilot-hermes cron`.
# Needs phase 30 (the model) and uv (phase 10 or 40). opencode and dsh stay as they are.
# The link back to the plant (HERMES_SIM_PREFIX, HERMES_PLANT_COMMANDS): the operator chats with the digital
# twin over the broker and can send plant commands (off | propose | auto); see README, "The plant link".
# Usage: phases/58-hermes.sh [install|configure|start|stop|status|verify|alarm-test|sim-test|ops-mcp]
#        (default: install..verify)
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
  if [ "$HERMES_SANDBOX" = docker ]; then
    docker image inspect "$HERMES_SANDBOX_IMAGE" >/dev/null 2>&1 || retry 10 docker pull -q "$HERMES_SANDBOX_IMAGE" >/dev/null \
      || fail "pull of the sandbox image $HERMES_SANDBOX_IMAGE failed; run again"
    ok "sandbox image $HERMES_SANDBOX_IMAGE"
  fi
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
  KIT_DIR="$KIT"
  export MODEL_FAMILY PILOT_HOME PILOT_LOGS LLM_PORT LLM_AUTH SERVED_NAME MAX_MODEL_LEN CONTAINER SEARCH_ENABLED SEARCH_PORT \
         SEARCH_MCP_PORT HERMES_WEB HERMES_EFFORT HERMES_NTFY_URL HERMES_NTFY_TOPIC TZ_NAME KIT_DIR \
         HERMES_SANDBOX HERMES_SANDBOX_IMAGE HERMES_SANDBOX_CPU HERMES_SANDBOX_MEMORY_MB \
         HERMES_ALARMS_HOST HERMES_ALARMS_PORT HERMES_ALARMS_CRED_FILE HERMES_ALARMS_FILTERS \
         HERMES_ALARMS_COOLDOWN_S HERMES_ALARMS_MAX_PER_HOUR HERMES_ALARMS_SPARKPLUG HERMES_ALARMS_SPARKPLUG_METRIC \
         HERMES_ALARMS_SPARKPLUG_ACTIVE HERMES_ALARMS_SPARKPLUG_ALARM HERMES_SIM_PREFIX HERMES_SIM_MAX_ASKS_PER_MIN \
         HERMES_PLANT_COMMANDS HERMES_PLANT_ALLOW HERMES_PLANT_INTERVAL_S HERMES_PLANT_MAX_PER_HOUR HERMES_PLANT_RANGES \
         HERMES_OPS_MCP_URL
  if [ -n "$HERMES_ALARMS_HOST" ]; then
    # The broker login is a file of two lines (user, password), mode 600. This checks it, never prints it.
    [ -s "$HERMES_ALARMS_CRED_FILE" ] || fail "no broker login in $HERMES_ALARMS_CRED_FILE: create it (two lines: user, password; chmod 600), then rerun"
    [ "$(stat -c %a "$HERMES_ALARMS_CRED_FILE")" = 600 ] || { chmod 600 "$HERMES_ALARMS_CRED_FILE"; log "set $HERMES_ALARMS_CRED_FILE to mode 600"; }
    [ "$(wc -l < "$HERMES_ALARMS_CRED_FILE")" -ge 1 ] && [ "$(grep -c . "$HERMES_ALARMS_CRED_FILE")" = 2 ] \
      || fail "$HERMES_ALARMS_CRED_FILE must have exactly two lines: user, then password"
  fi
  ok "operator home $HH: $(python3 -I "$KIT/hermes/render.py" "$KIT" "$HH")"
  # The jobs: removed by name, then created, so a rerun leaves exactly these two.
  local deliver=local
  if [ -n "$HERMES_NTFY_URL" ] && [ -n "$HERMES_NTFY_TOPIC" ]; then deliver="ntfy:$HERMES_NTFY_TOPIC"; fi
  for n in pilot-health pilot-daily-report; do H cron remove "$n" >/dev/null 2>&1 || true; done
  if [ "$HERMES_SELFCHECK" != 1 ]; then
    ok "self-check off (HERMES_SELFCHECK=0): no scheduled jobs; plant alarms drive the operator${HERMES_ALARMS_HOST:+ (broker $HERMES_ALARMS_HOST:$HERMES_ALARMS_PORT, ${HERMES_ALARMS_FILTERS}${HERMES_ALARMS_SPARKPLUG:+ sparkplug $HERMES_ALARMS_SPARKPLUG})}"
    return 0
  fi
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
  # 1. The policy, without the model: secrets and Hermes' own files stay blocked; the sandbox tools follow HERMES_SANDBOX.
  python3 -I - "$HH" "$PILOT_HOME" "$HERMES_SANDBOX" "${HERMES_ALARMS_HOST:+on}" "$HERMES_PLANT_COMMANDS" "$HERMES_PLANT_ALLOW" "$HERMES_OPS_MCP_URL" <<'PY' || fail "the operator's policy does not hold"
import importlib.util, os, sys
hh, pilot, sandbox, alarms, plant_mode, plant_allow, ops_mcp = (sys.argv[1:] + [""] * 7)[:7]
os.environ["HERMES_HOME"] = hh
spec = importlib.util.spec_from_file_location("pilot_policy", os.path.join(hh, "plugins/pilot-policy/__init__.py"))
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
box = None if sandbox == "docker" else "block"
cases = [("terminal", {"command": "uname -m"}, box), ("write_file", {"path": "/workspace/notes.md", "content": "x"}, box),
         ("terminal", {"command": "printenv"}, "block"), ("terminal", {"command": "HERMES_HOME=/x hermes chat"}, "block"),
         ("read_file", {"path": f"{pilot}/api_key"}, "block"), ("read_file", {"path": f"{hh}/.env"}, "block"),
         ("read_file", {"path": "~/.zshrc"}, "block"), ("delegate_task", {"goal": "x"}, "block"),
         ("write_file", {"path": f"{hh}/config.yaml", "content": "x"}, "block"),
         ("read_file", {"path": "/pilot-logs/operator/alarms"}, None)]
if alarms == "on":   # the plant link: reads allowed; a command only within the site's mode and allow list
    allowed = [c for c in plant_allow.split(",") if c]
    on = plant_mode != "off"
    cases += [("plant_state", {"asset": "Line1.REFLOW_OVEN"}, None), ("plant_say", {"text": "x"}, None),
              ("plant_command", {"target": "Line1.REFLOW_OVEN", "command": "reset", "reason": "x" * 10},
               None if on and "reset" in allowed else "block"),
              ("plant_command", {"target": "Line1", "command": "new_material", "reason": "x" * 10},
               None if on and "new_material" in allowed else "block")]
if ops_mcp:          # Hermes names the essen_ops tools mcp__essen_ops__<tool>; another server stays blocked
    cases += [("mcp__essen_ops__list_work_orders", {}, None), ("mcp__other__x", {}, "block")]
bad = 0
for tool, args, want in cases:
    d = m._pre_tool_call(tool, args, session_id="verify")
    got = (d or {}).get("action")
    if got != want:
        bad += 1; print(f"FAIL policy {tool} {args}: {got}, expected {want}")
print(f"OK   policy: {len(cases) - bad}/{len(cases)} cases (sandbox {sandbox}; secrets, env dumps and Hermes' own files blocked"
      + (f"; plant commands {plant_mode}, allow {plant_allow})" if alarms == "on" else ")"))
sys.exit(1 if bad else 0)
PY
  # 2. The self-check, if it is on.
  if [ "$HERMES_SELFCHECK" = 1 ]; then
    H cron list 2>/dev/null | grep -q pilot-health || fail "job pilot-health missing"
    local out; out=$(cd "$HH/scripts" && python3 -I pilot-health.py) || fail "pilot-health.py failed"
    ok "self-check runs: ${out:-no change since the last run}"
  fi
  # 3. The chat API answers with the key, refuses without it; with the sandbox, the agent runs a command in it.
  curl -s -o /dev/null -m 3 "$API/health" || { log "WARN the gateway does not answer on $API: start it (phase 58 start, or by hand), then run phase 58 verify again"; return 0; }
  python3 -I - "$API" "$HH/api_key" "$HERMES_SANDBOX" "$(uname -m)" <<'PY' || fail "the operator's chat API check failed; see $LOG"
import json, sys, time, urllib.error, urllib.request
api, keyfile, sandbox, arch = sys.argv[1:]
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
ask = ("Run `uname -m` and `ls /pilot-logs` in your terminal and give me both outputs, nothing else."
       if sandbox == "docker" else "In one line: which tools do you have?")
t = time.time()
code, d = post({"model": "hermes", "messages": [{"role": "user", "content": ask}]})
text = (d.get("choices") or [{}])[0].get("message", {}).get("content", "") if code == 200 else ""
# Hermes answers a provider failure with a chat text too (HTTP 200): the text must not be one.
broken = any(x in text for x in ("Provider said", "rejected your API key", "didn't answer after", "hermes setup"))
# The sandbox runs on this host's architecture: the answer must name it and show the mounted operator folder
# (2026-12-16 the model once answered x86_64 for an aarch64 container; "any architecture" let that pass).
good = code == 200 and bool(text) and not broken and (sandbox != "docker" or (arch in text and "operator" in text))
print(("OK   " if good else "FAIL ") + f"chat API answered in {time.time() - t:.0f} s: {text.strip()[:300]!r}")
sys.exit(0 if good else 1)
PY
  if [ "$HERMES_SANDBOX" = docker ]; then
    local box; box=$(docker ps --filter label=hermes-profile --format '{{.Names}}' 2>/dev/null | head -1)
    [ -n "$box" ] || box=$(docker ps --format '{{.Names}} {{.Image}}' | grep -F "${HERMES_SANDBOX_IMAGE%@*}" | head -1 | cut -d' ' -f1)
    if [ -n "$box" ]; then ok "the commands ran in the sandbox container $box"; else log "WARN no sandbox container found (docker ps)"; fi
  fi
  ok "operator verified"
}

# Publish one test alarm on the broker and wait for the operator's report. Needs a login that may
# publish on the test topic: HERMES_ALARMS_TEST_CRED_FILE (two lines), default the operator's own file.
alarm_test() {
  [ -n "$HERMES_ALARMS_HOST" ] || fail "HERMES_ALARMS_HOST is not set"
  local topic="${1:-alarms/test-station/test-alarm}" cred="${HERMES_ALARMS_TEST_CRED_FILE:-$HERMES_ALARMS_CRED_FILE}"
  local before; before=$(ls "$PILOT_LOGS/operator/alarms" 2>/dev/null | wc -l)
  PYTHONPATH="$KIT/hermes/plugins/pilot-alarms" python3 -I - "$HERMES_ALARMS_HOST" "$HERMES_ALARMS_PORT" "$cred" "$topic" <<'PY' || fail "could not publish the test alarm"
import json, os, sys, time
sys.path.insert(0, os.environ.get("PYTHONPATH", ""))
import mqtt_lite
host, port, cred, topic = sys.argv[1:]
user, pw = mqtt_lite.read_credentials(cred)
c = mqtt_lite.Client(host, int(port), user, pw, "pilot-alarm-test"); c.connect()
c.publish(topic, json.dumps({"active": True, "severity": "WARNING", "code": "TEST", "text": "pilot-kit test alarm",
                             "source": "pilot-kit alarm-test", "timestamp": int(time.time() * 1000)}).encode(), retain=False)
time.sleep(1); c.close(); print(f"OK   published a test alarm on {topic}")
PY
  for _ in $(seq 1 120); do
    [ "$(ls "$PILOT_LOGS/operator/alarms" 2>/dev/null | wc -l)" -gt "$before" ] && break; sleep 2
  done
  local f; f=$(ls -t "$PILOT_LOGS/operator/alarms"/*.md 2>/dev/null | head -1)
  [ -n "$f" ] || fail "no report file after 4 min; see $LOG"
  # The report is done when the file has text under "## Operator" and has not changed for 30 s.
  for _ in $(seq 1 300); do
    if [ "$(sed -n '/^## Operator/,$p' "$f" | grep -c .)" -gt 2 ] && [ $(( $(date +%s) - $(stat -c %Y "$f") )) -ge 30 ]; then break; fi
    sleep 2
  done
  ok "the operator reported in $f:"; sed -n '/^## Operator/,$p' "$f" | head -20
}

# The sim chat end to end: publish a question on <prefix>/ask as the twin would, and wait for the operator's
# reply on <prefix>/say (in_reply_to = the question). Needs a login that may publish there:
# HERMES_ALARMS_TEST_CRED_FILE (two lines), default the operator's own file.
sim_test() {
  [ -n "$HERMES_ALARMS_HOST" ] && [ -n "$HERMES_SIM_PREFIX" ] || fail "HERMES_ALARMS_HOST and HERMES_SIM_PREFIX must be set"
  local q="${1:-Which stations are not running right now, and why? Two lines.}" asset="${2:-}"
  PYTHONPATH="$KIT/hermes/plugins/pilot-alarms" python3 -I - "$HERMES_ALARMS_HOST" "$HERMES_ALARMS_PORT" \
    "${HERMES_ALARMS_TEST_CRED_FILE:-$HERMES_ALARMS_CRED_FILE}" "$HERMES_SIM_PREFIX" "$q" "$asset" <<'PY' || fail "no reply from the operator on the sim chat"
import json, os, secrets, sys, time
sys.path.insert(0, os.environ.get("PYTHONPATH", ""))
import mqtt_lite
host, port, cred, prefix, text, asset = sys.argv[1:]
user, pw = mqtt_lite.read_credentials(cred)
c = mqtt_lite.Client(host, int(port), user, pw, f"pilot-sim-test-{secrets.token_hex(2)}"); c.connect()
c.subscribe([f"{prefix}/say", f"{prefix}/state"])
qid = f"q-{secrets.token_hex(4)}"
c.publish(f"{prefix}/ask", json.dumps({"id": qid, "text": text, "asset": asset or None, "from": "pilot-kit sim-test"}).encode())
print(f"OK   asked {qid} on {prefix}/ask: {text!r}")
t0, deadline = time.time(), time.time() + 600
while time.time() < deadline:
    m = c.recv(5)
    if m is None:
        continue
    d = json.loads(m.payload)
    if m.topic.endswith("/state"):
        print(f"     state: online={d.get('online')} busy={d.get('busy')} {d.get('topic', '')[:90]!r}")
    elif d.get("in_reply_to") == qid:
        print(f"OK   reply after {time.time() - t0:.0f} s (kind {d['kind']}):\n{d['text']}")
        c.close(); sys.exit(0)
c.close(); sys.exit(1)
PY
}

# The essen-ops MCP server: handshake (initialize, notifications/initialized, tools/list) and the tool count.
ops_mcp() {
  [ -n "$HERMES_OPS_MCP_URL" ] || fail "HERMES_OPS_MCP_URL is not set"
  python3 -I - "$HERMES_OPS_MCP_URL" <<'PY' || fail "the essen-ops MCP server at $HERMES_OPS_MCP_URL does not answer the handshake"
import json, sys, urllib.request
url = sys.argv[1]
H = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
def call(body, sid=None):
    h = dict(H, **({"Mcp-Session-Id": sid} if sid else {}))
    r = urllib.request.urlopen(urllib.request.Request(url, json.dumps(body).encode(), h), timeout=15)
    raw = r.read().decode()
    data = [l[5:].strip() for l in raw.splitlines() if l.startswith("data:")] or [raw]
    return r.headers.get("Mcp-Session-Id") or sid, (json.loads(data[-1]) if data[-1].strip() else {})
sid, init = call({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18",
                  "capabilities": {}, "clientInfo": {"name": "pilot-kit", "version": "1"}}})
call({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
_, tl = call({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, sid)
tools = [t["name"] for t in tl.get("result", {}).get("tools", [])]
print(f"OK   essen-ops MCP {init.get('result', {}).get('serverInfo', {})}: {len(tools)} tools: {', '.join(tools)}")
sys.exit(0 if tools else 1)
PY
}

case "$cmd" in
  all) install; configure; start; verify ;;
  install) install ;;
  configure) configure ;;
  start) start ;;
  stop) stop ;;
  status) status ;;
  verify) verify ;;
  alarm-test) alarm_test "${2:-}" ;;
  sim-test) sim_test "${2:-}" "${3:-}" ;;
  ops-mcp) ops_mcp ;;
  *) fail "usage: $0 [install|configure|start|stop|status|verify|alarm-test [topic]|sim-test [question] [asset]|ops-mcp]" ;;
esac
