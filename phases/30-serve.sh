#!/usr/bin/env bash
# Starts the model server and proves it: health, a chat answer, decode speed, an image, a tool call.
# MODEL_FAMILY picks the flags: nemochonk (Mistral 5 Nano, the publisher's vLLM recipe for DGX Spark) or
# qwen4 (Qwen4-35B-A3B, the measured kit of 2026-12-16). The first start takes about 3-10 min (load, JIT
# and CUDA graph capture); later starts reuse the caches.
# Usage: phases/30-serve.sh [start|stop|restart|status|test]
source "$(dirname "$0")/lib.sh"
CACHE="$HOME/.cache/pilot-llm"
cmd="${1:-start}"

ensure_key() {
  [ -s "$PILOT_HOME/api_key" ] || { umask 077; head -c 32 /dev/urandom | base64 | tr -dc A-Za-z0-9 | head -c 40 > "$PILOT_HOME/api_key"; }
  umask 077; printf 'VLLM_API_KEY=%s\n' "$(api_key)" > "$PILOT_HOME/vllm.env"
}

# Qwen4's encoder (encoding_qwen4.py, trust-remote-code) knows the efforts xhigh, high, low and off, and
# refuses medium, max, minimal and none with HTTP 400. opencode, dsh and Hermes send those names. This
# maps them (medium->high, max->xhigh, minimal->low, none->off) in a copy that is mounted over the
# original; the checkpoint stays as downloaded. Same patch as the GB10 serve it was measured on.
patch_encoder() {
  python3 - "$MODEL_DIR/encoding_qwen4.py" "$PILOT_HOME/encoding_qwen4.py" <<'PY' || fail "encoder patch failed"
import sys
src, dst = sys.argv[1], sys.argv[2]
t = open(src, newline="").read().replace("\r\n", "\n")
anchor = '        """Validate and normalize the thinking control values."""\n'
if t.count(anchor) != 1:
    sys.exit(f"anchor found {t.count(anchor)} times in {src} (expected once): the checkpoint changed")
patch = (
    "        # pilot-kit patch: map the effort names that clients send onto Qwen4's four levels.\n"
    "        _aliases = {\"none\": \"off\", \"minimal\": \"low\", \"medium\": \"high\", \"max\": \"xhigh\"}\n"
    "        if isinstance(reasoning_effort, str):\n"
    "            reasoning_effort = _aliases.get(reasoning_effort, reasoning_effort)\n"
    "        if reasoning_effort in cls.SUPPORTED_REASONING_EFFORTS and enable_thinking is not None:\n"
    "            if (enable_thinking, reasoning_effort) not in cls.THINKING_MAPPING or cls.THINKING_MAPPING[(enable_thinking, reasoning_effort)] is None:\n"
    "                enable_thinking = None\n")
open(dst, "w").write(t.replace(anchor, anchor + patch, 1))
PY
}

run_qwen4() {
  [ -f "$MODEL_DIR/config.json" ] || fail "model missing: run phase 10"
  patch_encoder
  # Flags of the GB10 serve this kit was measured on (2026-12-06): FP8 weights and K/V cache, a fixed
  # K/V pool (KV_BYTES) instead of letting GPU_MEM fill the host, MTP with an FP8 draft head (lossless:
  # the target keeps its BF16 head), and the n-gram (Engram) table read from the checkpoint files
  # (disk_offload) instead of a 20 GB host copy. VLLM_USE_RUST_FRONTEND=0: only the Python frontend
  # loads the patched encoder. expandable_segments stops the load from fragmenting the allocator.
  local spec="{\"method\":\"mtp\",\"num_speculative_tokens\":$MTP_TOKENS,\"index_share_for_mtp_iteration\":true,\"draft_lm_head_quantization\":\"fp8\"}"
  docker run -d --pull never --name "$CONTAINER" --init --restart unless-stopped \
    --gpus all --ipc host --network host --shm-size=16g \
    --ulimit memlock=-1:-1 --ulimit stack=67108864:67108864 \
    --env-file "$PILOT_HOME/vllm.env" \
    -e HF_HUB_OFFLINE=1 -e VLLM_USE_RUST_FRONTEND=0 -e VLLM_ENGINE_READY_TIMEOUT_S=3600 \
    -e PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True \
    -v "$MODEL_DIR:/model:ro" \
    -v "$PILOT_HOME/encoding_qwen4.py:/model/encoding_qwen4.py:ro" \
    -v "$CACHE/vllm:/root/.cache/vllm" -v "$CACHE/flashinfer:/root/.cache/flashinfer" \
    -v "$CACHE/triton:/root/.triton" \
    "$IMAGE" \
    /model --host "$LLM_BIND" --port "$LLM_PORT" --served-model-name "$SERVED_NAME" \
    --trust-remote-code --enable-prefix-caching \
    --max-model-len "$MAX_MODEL_LEN" --max-num-seqs "$MAX_SEQS" \
    --kv-cache-dtype fp8 --attention-config.indexer_kv_dtype fp8 \
    --kv-cache-memory-bytes "$KV_BYTES" --gpu-memory-utilization "$GPU_MEM" \
    --disable-flashinfer-autotune \
    --enable-auto-tool-choice --tool-call-parser qwen4 --reasoning-parser qwen4 \
    --engram-config '{"disk_offload": true}' \
    --speculative-config "$spec" >/dev/null
}

# Mistral 5 Nano Preview: the publisher's recipe (vLLM recipes/models/mistralai/
# NemoChonk-Nano-95B-A7B-Preview.yaml; DGX Spark checked in vLLM PR #75682 at commit ca8a384c54):
# Mistral tokenizer and config, the mistral tool and reasoning parsers, MTP 3, and for DGX Spark
# --gpu-memory-utilization 0.65 --max-model-len 262144. No K/V dtype: the checkpoint sets FP8 K/V.
run_nemochonk() {
  [ -f "$MODEL_DIR/params.json" ] || fail "model missing (no params.json in $MODEL_DIR): run phase 10"
  local drv major kv=() r580=() gen=()
  drv=$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -1)
  major=${drv%%.*}
  # The recipe was checked on driver 620.73.04. vLLM's CUDA 13.2 builds ship their Marlin MoE kernels and
  # the vision encoder's FlashAttention as PTX that an R580 driver cannot load (DGX OS ships R580). On an
  # older driver: the Humming MoE kernels (they support this model's activation) and SDPA for the encoder.
  if [ "${major:-0}" -lt 595 ] 2>/dev/null; then
    r580=(--moe-backend humming --mm-encoder-attn-backend TORCH_SDPA)
    log "driver $drv is older than R595: adding ${r580[*]} (the recipe's Marlin kernels need R595+)"
  fi
  [ "$KV_BYTES" = auto ] || kv=(--kv-cache-memory-bytes "$KV_BYTES")
  # The publisher's sampling (temperature 1.0, top_p 1.0, min_p 0.005) as server defaults: a request that
  # sends its own value keeps it; min_p is applied only because of this line.
  [ -z "$SAMPLING_DEFAULTS" ] || gen=(--override-generation-config "$SAMPLING_DEFAULTS")
  docker run -d --pull never --name "$CONTAINER" --init --restart unless-stopped \
    --gpus all --ipc host --network host --shm-size=16g \
    --ulimit memlock=-1:-1 --ulimit stack=67108864:67108864 \
    --env-file "$PILOT_HOME/vllm.env" \
    -e HF_HUB_OFFLINE=1 -e VLLM_ENGINE_READY_TIMEOUT_S=3600 \
    -e PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True \
    -v "$MODEL_DIR:/model:ro" \
    -v "$CACHE/vllm:/root/.cache/vllm" -v "$CACHE/flashinfer:/root/.cache/flashinfer" \
    -v "$CACHE/triton:/root/.triton" \
    "$IMAGE" \
    /model --host "$LLM_BIND" --port "$LLM_PORT" --served-model-name "$SERVED_NAME" \
    --tokenizer-mode mistral --config-format mistral --load-format mistral \
    --tensor-parallel-size 1 \
    --max-model-len "$MAX_MODEL_LEN" --max-num-seqs "$MAX_SEQS" \
    --gpu-memory-utilization "$GPU_MEM" "${kv[@]}" \
    --enable-auto-tool-choice --tool-call-parser mistral --reasoning-parser mistral \
    --speculative-config "{\"method\":\"mtp\",\"num_speculative_tokens\":$MTP_TOKENS}" \
    "${gen[@]}" "${r580[@]}" >/dev/null
}

start() {
  IMAGE=$(llm_image); [ -n "$IMAGE" ] || fail "image missing: run phase 20"
  ensure_key
  [ "$LLM_AUTH" = none ] && : > "$PILOT_HOME/vllm.env"
  mkdir -p "$CACHE"/{vllm,flashinfer,triton}
  docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
  "run_$MODEL_FAMILY"
  # On a GB10 the page cache of the checkpoint (57-63 GB) and the GPU copy of the weights share one RAM.
  # While the model loads, drop the cache of its weight files (our own files: no sudo).
  setsid nohup python3 "$(dirname "$0")/dropcache.py" "$MODEL_DIR" 900 >/dev/null 2>&1 < /dev/null &
  if [ "$GUARD_GIB" != 0 ]; then
    setsid nohup "$(dirname "$0")/memguard.sh" "$CONTAINER" "$GUARD_GIB" >> "$PILOT_HOME/memguard.log" 2>&1 < /dev/null &
    log "memguard on: stops $CONTAINER below $GUARD_GIB GiB MemAvailable ($PILOT_HOME/memguard.log)"
  fi
  log "started $CONTAINER; waiting for /health (up to 60 min)"
  for i in $(seq 1 360); do
    curl -sf -m 5 "http://127.0.0.1:$LLM_PORT/health" >/dev/null && { ok "server healthy after $((i*10)) s"; return 0; }
    docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null | grep -q true || { docker logs --tail 40 "$CONTAINER"; tail -3 "$PILOT_HOME/memguard.log" 2>/dev/null; fail "container exited"; }
    sleep 10
  done
  docker logs --tail 40 "$CONTAINER"; fail "not healthy after 60 min"
}

test_server() {
  # The key stays in its file: Python reads it, so it is never on a command line (ps shows those).
  python3 - "http://127.0.0.1:$LLM_PORT/v1" "$KEY_FILE" "$SERVED_NAME" "$QUICK_EFFORT" <<'PY'
import json, os, sys, time, urllib.request
u, keyfile, name, quick = sys.argv[1:]
key = open(keyfile).read().strip() if os.path.exists(keyfile) else ""
hdr = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
def call(path, body=None, timeout=600):
    r = urllib.request.Request(u + path, json.dumps(body).encode() if body else None, hdr)
    t = time.time(); d = json.load(urllib.request.urlopen(r, timeout=timeout)); return d, time.time() - t
def post(body):
    return call("/chat/completions", body)
ids = [m["id"] for m in call("/models", timeout=10)[0]["data"]]
if name not in ids:
    sys.exit(f"FAIL /v1/models lists {ids}, not {name}")
print(f"OK   /v1/models lists {name}")
d, s = post({"model": name, "max_tokens": 600, "reasoning_effort": quick,
             "messages": [{"role": "user", "content": "Write a haiku about a GPU. Then stop."}]})
print(f"OK   chat: {d['choices'][0]['message']['content'].strip()[:80]!r}")
# Decode speed: a long, predictable reply, so the prefill is a small part of the time.
d, s = post({"model": name, "max_tokens": 2500, "temperature": 0, "reasoning_effort": quick,
             "messages": [{"role": "user", "content": "Count from 1 to 300 in English words, comma separated. Nothing else."}]})
n = d["usage"]["completion_tokens"]
print(f"OK   decode: {n} tokens in {s:.1f} s = {n/s:.1f} tok/s (one stream, prefill included)")
# Vision: a solid red 64x64 PNG, made here (no file, no download).
import base64, struct, zlib
def png(w, h, rgb):
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    ch = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + ch(b"IDAT", zlib.compress(raw)) + ch(b"IEND", b"")
url = "data:image/png;base64," + base64.b64encode(png(64, 64, (220, 20, 20))).decode()
d, s = post({"model": name, "max_tokens": 800, "reasoning_effort": "low", "messages": [{"role": "user", "content": [
    {"type": "text", "text": "What colour fills this image? One word."}, {"type": "image_url", "image_url": {"url": url}}]}]})
said = (d["choices"][0]["message"].get("content") or "").strip()
print(("OK   " if "red" in said.lower() else "WARN ") + f"image: {said[:40]!r}")
tool = {"type": "function", "function": {"name": "get_tank_level", "description": "Level of a tank in percent",
        "parameters": {"type": "object", "properties": {"tank": {"type": "string"}}, "required": ["tank"]}}}
d, s = post({"model": name, "max_tokens": 4000, "tools": [tool],
             "messages": [{"role": "user", "content": "What is the level of tank T-101?"}]})
calls = d["choices"][0]["message"].get("tool_calls") or []
ok = calls and calls[0]["function"]["name"] == "get_tank_level" and "T-101" in calls[0]["function"]["arguments"]
print(("OK   " if ok else "FAIL ") + f"tool call: {calls[0]['function'] if calls else d['choices'][0]['message']}")
sys.exit(0 if ok else 1)
PY
}

case "$cmd" in
  start) start; test_server ;;
  restart) start; test_server ;;
  stop) docker rm -f "$CONTAINER" >/dev/null && ok "stopped" ;;
  status) docker ps --filter name="$CONTAINER" --format '{{.Names}} {{.Status}}'; curl -s -m 5 "http://127.0.0.1:$LLM_PORT/health" -o /dev/null -w 'health %{http_code}\n' ;;
  test) test_server ;;
  *) fail "usage: $0 start|stop|restart|status|test" ;;
esac
