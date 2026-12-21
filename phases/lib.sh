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
# The workstation shell (phase 42, optional): release binaries for aarch64, pinned by version and SHA-256
# (the projects' own checksum files or release notes, read 2026-12-21; btop publishes none, so this is
# GitHub's digest of the asset). The versions of the RDE lab's Sparks where they match.
: "${SHELL_ENABLED:=1}"
: "${STARSHIP_VERSION:=1.25.1}" "${STARSHIP_SHA256:=01517aab398959ea9ea73bdb4f032ea4dbb51dff5c8e5eb05b4a1b9b7ab872b8}"
: "${EZA_VERSION:=0.23.5}" "${EZA_SHA256:=40b87ae8628aa2ff0f0d2dc24ab52f689631366385c3da630bae745671fd71ec}"
: "${FZF_VERSION:=0.76.0}" "${FZF_SHA256:=1c392676742a34bbadbfd8d8b5223836016a6da9afdc35e6785e32d57d5e85b4}"
: "${FASTFETCH_VERSION:=2.63.1}" "${FASTFETCH_SHA256:=2f4fc07751d2cdf3d8cb41ef6598699a1a4da5e7c50a0ea67ea601077a3d6ac1}"
: "${BTOP_VERSION:=1.4.6}" "${BTOP_SHA256:=7902578c0439332573148caf6b3515df2b158d163baeeff046028e428ec3295a}"
# Web search (phase 45): SearXNG and its MCP server, both on 127.0.0.1 only. Images pinned by digest.
: "${SEARCH_ENABLED:=1}" "${SEARCH_PORT:=8888}" "${SEARCH_MCP_PORT:=8889}"
: "${SEARXNG_IMAGE:=searxng/searxng:2026.11.6-ac11e14c5@sha256:c750ee1d859b26d3aeae51c07f6a48c3a0bfbaa9195d71a18b258862d88c4c3c}"
: "${MCP_SEARXNG_IMAGE:=isokoliuk/mcp-searxng:2.10.0@sha256:36984f151e3b575b17063eb222ce430dbb8b4bcf3f0abf0e86df18f20731d19b}"

# The model family decides the serve flags of phase 30 and what the harnesses send. A config.env without
# MODEL_FAMILY is from the Qwen4 kit (2026-12-16) and keeps working as it was.
: "${MODEL_FAMILY:=qwen4}"
case "$MODEL_FAMILY" in
  nemochonk)   # Mistral 5 Nano Preview: efforts low, high, max; reasoning in the field `reasoning`
    [ -n "${MODEL_LABEL:-}" ] || MODEL_LABEL="Mistral 5 Nano Preview (MXFP4, on this Spark)"
    [ -n "${REASONING_FIELD:-}" ] || REASONING_FIELD=reasoning
    [ -n "${DSH_EFFORTS:-}" ] || DSH_EFFORTS="{minimal: low, low: low, medium: high, high: high, max: max}"
    [ -n "${QUICK_EFFORT:-}" ] || QUICK_EFFORT=low ;;
  qwen4)       # Qwen4-35B-A3B: phase 30's encoder patch maps minimal, medium and max onto its levels
    [ -n "${MODEL_LABEL:-}" ] || MODEL_LABEL="Qwen4-35B-A3B (FP8, on this Spark)"
    [ -n "${REASONING_FIELD:-}" ] || REASONING_FIELD=reasoning_content
    [ -n "${DSH_EFFORTS:-}" ] || DSH_EFFORTS="{minimal: minimal, low: low, medium: medium, high: high, max: max}"
    [ -n "${QUICK_EFFORT:-}" ] || QUICK_EFFORT=none ;;
  *) fail "MODEL_FAMILY=$MODEL_FAMILY: use nemochonk (Mistral 5 Nano) or qwen4 (Qwen4-35B-A3B)" ;;
esac
# The vLLM image: the digest reference, or the tag phase 20 gives a loaded tarball (VLLM_IMAGE_TAR) once
# its image ID matches VLLM_IMAGE_ID. A loaded image has no registry digest, so the tag stands in for it.
: "${VLLM_IMAGE_TAR:=}" "${VLLM_IMAGE_ID:=}" "${SAMPLING_DEFAULTS:=}"
LOCAL_IMAGE="pilot-llm:$MODEL_FAMILY"
image_id_ok() { [ -n "$VLLM_IMAGE_ID" ] && [ "$(docker image inspect -f '{{.Id}}' "$1" 2>/dev/null)" = "$VLLM_IMAGE_ID" ]; }
llm_image() {
  if docker image inspect "$VLLM_IMAGE" >/dev/null 2>&1; then echo "$VLLM_IMAGE"
  elif docker image inspect "$LOCAL_IMAGE" >/dev/null 2>&1 && image_id_ok "$LOCAL_IMAGE"; then echo "$LOCAL_IMAGE"; fi
}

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
