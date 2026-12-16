# shellcheck shell=bash
# Shared helpers. Every phase is idempotent: run it again after a failure.
set -Eeuo pipefail
KIT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
log()  { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
ok()   { printf 'OK   %s\n' "$*"; }
fail() { printf 'FAIL %s\n' "$*" >&2; exit 1; }

[ -f "$KIT/config.env" ] || fail "$KIT/config.env missing: copy config.env.example to config.env and fill it in"
# shellcheck source=/dev/null
source "$KIT/config.env"
# Optional overrides, never committed: config.local.sh next to config.env (site changes), or the
# file PILOT_OVERRIDES names (for example a test against a model server that already runs).
# shellcheck source=/dev/null
if [ -f "$KIT/config.local.sh" ]; then source "$KIT/config.local.sh"; fi
# shellcheck source=/dev/null
if [ -n "${PILOT_OVERRIDES:-}" ]; then source "$PILOT_OVERRIDES"; fi

# Settings added after the first pilot. config.env can set each of them; these are the defaults.
: "${OBSIDIAN_MCP_URL:=}" "${OBSIDIAN_MCP_TOKEN_FILE:=$HOME/.config/pilot/obsidian_token}"
: "${PLAYWRIGHT_HEADED:=0}" "${GOPLS_VERSION:=v0.24.0}" "${RUST_TOOLCHAIN:=stable}"
: "${DSH_VERSION:=0.2.2-rc.1}" "${DSH_WEB_HOST:=127.0.0.1}" "${DSH_WEB_PORT:=3080}" "${DSH_SYSTEMD:=1}"
: "${OPENCODE_MAX_OUTPUT:=65536}"
# Hermes, the headless operator (phase 58).
: "${HERMES_ENABLED:=1}" "${HERMES_REF:=v2026.9.24}" "${HERMES_COMMIT:=f97608f}" "${HERMES_PYTHON:=3.13}"
: "${HERMES_API_PORT:=8642}" "${HERMES_EFFORT:=low}" "${HERMES_WEB:=1}" "${HERMES_HEALTH_EVERY:=10m}"
: "${HERMES_REPORT_AT:=0 7 * * *}" "${HERMES_NTFY_URL:=}" "${HERMES_NTFY_TOPIC:=}" "${HERMES_SYSTEMD:=1}"
: "${HERMES_ALARMS_HOST:=}" "${HERMES_ALARMS_PORT:=1883}" "${HERMES_ALARMS_CRED_FILE:=$HOME/.config/pilot/hermes/mqtt_alarms}"
: "${HERMES_ALARMS_FILTERS:=alarms/+/+}" "${HERMES_ALARMS_COOLDOWN_S:=1800}" "${HERMES_ALARMS_MAX_PER_HOUR:=6}"
: "${HERMES_ALARMS_SPARKPLUG:=}" "${HERMES_ALARMS_SPARKPLUG_METRIC:=state_code}" "${HERMES_ALARMS_SPARKPLUG_ACTIVE:=2}" "${HERMES_ALARMS_SPARKPLUG_ALARM:=FAULT}"
: "${HERMES_SIM_PREFIX:=}" "${HERMES_SIM_MAX_ASKS_PER_MIN:=6}" "${HERMES_PLANT_COMMANDS:=propose}" "${HERMES_OPS_MCP_URL:=}"
: "${HERMES_PLANT_ALLOW:=reset,hold,release,enable,disable,rebirth}" "${HERMES_PLANT_INTERVAL_S:=20}" "${HERMES_PLANT_MAX_PER_HOUR:=20}" "${HERMES_PLANT_RANGES:=}"
: "${HERMES_SANDBOX:=docker}" "${HERMES_SANDBOX_CPU:=2}" "${HERMES_SANDBOX_MEMORY_MB:=4096}" "${HERMES_SELFCHECK:=0}"
: "${HERMES_SANDBOX_IMAGE:=python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b}"
# Web search (phase 45): SearXNG and its MCP server, both on 127.0.0.1 only. Images pinned by digest.
: "${SEARCH_ENABLED:=1}" "${SEARCH_PORT:=8888}" "${SEARCH_MCP_PORT:=8889}"
: "${SEARXNG_IMAGE:=searxng/searxng:2026.11.6-ac11e14c5@sha256:c750ee1d859b26d3aeae51c07f6a48c3a0bfbaa9195d71a18b258862d88c4c3c}"
: "${MCP_SEARXNG_IMAGE:=isokoliuk/mcp-searxng:2.10.0@sha256:36984f151e3b575b17063eb222ce430dbb8b4bcf3f0abf0e86df18f20731d19b}"

for v in PILOT_HOME PILOT_LOGS MODEL_REPO MODEL_REVISION MODEL_DIR VLLM_IMAGE CONTAINER \
         LLM_BIND LLM_PORT LLM_AUTH SERVED_NAME MAX_MODEL_LEN MAX_SEQS KV_BYTES GPU_MEM MTP_TOKENS GUARD_GIB \
         NODE_VERSION GO_VERSION OPENCODE_VERSION TYPESCRIPT_VERSION TSLS_VERSION PYRIGHT_VERSION PLAYWRIGHT_MCP_VERSION; do
  [ -n "${!v:-}" ] || fail "config.env does not set $v (see config.env.example)"
done

mkdir -p "$PILOT_HOME" "$PILOT_LOGS"; chmod 700 "$PILOT_HOME"
# shellcheck source=/dev/null
if [ -f "$PILOT_HOME/env.sh" ]; then source "$PILOT_HOME/env.sh"; fi
# retry N CMD...: the site's internet drops; wait longer each time.
retry() { local n=$1; shift; local i=1; until "$@"; do [ "$i" -ge "$n" ] && return 1; log "retry $i/$n in $((i*15)) s: $*"; sleep $((i*15)); i=$((i+1)); done; }
KEY_FILE="$PILOT_HOME/api_key"
api_key() { cat "$KEY_FILE"; }
