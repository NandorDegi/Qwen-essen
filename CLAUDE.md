# Pilot kit: deploy a local coding agent on the DGX Spark

You are Claude Code on the operator's PC. You have ssh access to the pilot DGX Spark (GB10). Your
job is to make that Spark run **opencode with a local Mistral 5 Nano model** (or Qwen4-35B-A3B with
`MODEL_FAMILY=qwen4`), fully kitted
(subagents, language servers, a browser, self-hosted web search), and to prove it works. dsh, a
second harness on the same model, is optional (phase 55), and so is the headless Hermes operator
that watches the Spark around the clock (phase 58). This kit (the directory this file is in) contains everything; you run it on the
Spark over ssh. Work through the phases in order. Do not start a phase until the previous one
printed only `OK` lines (a `WARN` needs a decision; a `FAIL` stops you).

## Ground rules
- Ask the operator for the Spark's ssh name if `SPARK` below is not set. Test it: `ssh $SPARK true`.
- `config.env` must exist (copy `config.env.example`). If `MODEL_REPO`, `MODEL_REVISION` or
  `VLLM_IMAGE` still hold a `<placeholder>`, ask the operator for the values.
- Mistral 5 Nano's licence allows internal, temporary testing and evaluation in an organisation with more
  than 1 billion USD revenue; anything else needs a commercial agreement with Mistral. Tell the operator
  this once, before phase 10, and do not offer the model to people outside the organisation.
- Everything installs in the Spark user's home and in Docker. Do not use sudo unless a phase
  says one sudo step is needed; then show the operator the exact command and let them run it.
- Never print, log or copy the API key (`~/.config/pilot/api_key` on the Spark), the SearXNG
  secret (`~/.config/pilot/searxng-secret.env`), the operator's keys (`~/.config/pilot/hermes/api_key`
  and `.env`) or any token.
- The site's internet is unreliable. Every phase retries and is safe to run again. If a phase
  fails on the network, wait a minute and run it again; after three failures, report to the
  operator with the last 30 lines of its log.
- Long phases (10, 20, 30, 40, 45) run detached on the Spark with a log, so a dropped ssh session
  does not kill them. Poll the log; do not hold an ssh session open for an hour.
- Keep a short record of what you did and what you measured in `~/pilot-logs/DEPLOY-NOTES.md`
  on the Spark (date every entry).

## Phases

```bash
SPARK=<ssh name>                                   # e.g. pilot-spark
rsync -a --delete ./ $SPARK:~/pilot-kit/           # or: scp -r . $SPARK:~/pilot-kit
ssh $SPARK 'cd ~/pilot-kit && phases/00-preflight.sh'
```

| Phase | What | Run as | Time |
|---|---|---|---|
| 00-preflight | checks GPU, memory, disk, Docker, network; changes nothing | foreground | 1 min |
| 10-model | downloads the checkpoint (63 GB for Mistral 5 Nano; resumable) and verifies every file size | detached | 30-90 min |
| 20-image | pulls the pinned vLLM image (~27 GB), or loads `VLLM_IMAGE_TAR` and checks its image ID | detached, in parallel with 10 | 15-60 min |
| 30-serve | starts the model server, waits for health, tests chat, decode speed, an image and a tool call | detached | 3-10 min first time |
| 40-toolchains | Node, TypeScript LSP, Python (uv, pyright), Go + gopls, Rust + rust-analyzer, opencode, Playwright MCP + Chromium | detached, in parallel with 10 | 10-20 min |
| 42-shell | optional: the lab's Spark shell (starship, eza, fzf, fastfetch, btop; zsh and bash settings); needs GitHub | foreground | 1-2 min |
| 45-search | SearXNG + mcp-searxng (Docker, 127.0.0.1:8888 and :8889); search health, MCP handshake, engine table | detached, in parallel with 10 | 2-5 min |
| 50-opencode | installs the opencode config: provider, 6-7 agents, commands, Playwright and search MCP, KB rules | foreground | seconds |
| 55-dsh | optional: dsh with the same model, roles, skills, MCP servers; web UI unit on 127.0.0.1:3080; headless check | foreground | 2-5 min |
| 58-hermes | optional: Hermes, the headless operator: plant alarms on the broker start its investigations; terminal in one Docker sandbox; chat API on 127.0.0.1:8642 | foreground | 5-10 min |
| 60-verify | opencode + subagents write and run programs in 4 languages; researcher answers with a cited URL; dsh and operator checks if installed | foreground | 5-15 min |

Detached form (replace NN-name):
```bash
ssh $SPARK 'cd ~/pilot-kit && mkdir -p ~/pilot-logs && setsid nohup phases/NN-name.sh > ~/pilot-logs/NN-name.log 2>&1 < /dev/null &'
ssh $SPARK 'tail -5 ~/pilot-logs/NN-name.log'
```
Phases 10, 20, 40 and 45 are independent: start them together. Phase 30 needs 10 and 20.
Phase 55 needs 40 and 30 (for its check). Phase 58 needs 30 (and 45 for its web tools), and for the
plant alarms a subscribe-only broker login in `~/.config/pilot/hermes/mqtt_alarms`, which the operator
writes themselves. Phase 60
needs 30, 40, 45 and 50. Run phase 55 only if the operator wants dsh, and phase 58 only if they want
the 24/7 operator (`HERMES_ENABLED=1`); opencode stays the default.

## Before phase 30
- Stop every other GPU or memory-heavy process on the Spark (`nvidia-smi`, `free -g`).
  - **Mistral 5 Nano** (`MODEL_FAMILY=nemochonk`): the publisher's DGX Spark recipe, `GPU_MEM=0.65`,
    262,144-token window. Peak about 92 GiB; the K/V pool holds about 2.2M tokens. Long prefills grow
    torch's cache by up to 15 GiB.
  - **Qwen4** (`MODEL_FAMILY=qwen4`): about 93 GiB, with a fixed 48 GiB FP8 K/V pool (`KV_BYTES`).
  Keep `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`: without it the load fragments the allocator.
- Mistral 5 Nano needs the vLLM nightly in `VLLM_IMAGE` until vLLM 0.37.0. Docker Hub deletes nightly
  tags after about two weeks. If phase 20 cannot pull it, ask the operator for the saved copy (made with
  `phases/20-image.sh save FILE`) and set `VLLM_IMAGE_TAR` to its path on the Spark.
- The publisher checked Mistral 5 Nano with driver R620. On R580 (DGX OS), phase 30 adds
  `--moe-backend humming --mm-encoder-attn-backend TORCH_SDPA` and logs it. Never install another
  NVIDIA driver on the Spark.
- `phases/memguard.sh` stops the container if MemAvailable falls below `GUARD_GIB` (4), so the model
  and not the desktop is what goes. Its log is `~/.config/pilot/memguard.log`. If it fires, lower
  `GPU_MEM` (Mistral 5 Nano, for example `0.60`) or `KV_BYTES` (Qwen4, for example `32G`), rsync again,
  and rerun phase 30. While the model loads,
  `phases/dropcache.py` drops the page cache of the checkpoint files (the cache and the GPU share one RAM).
- Qwen4 only: phase 30 mounts a patched copy of the model's `encoding_qwen4.py` (in `~/.config/pilot`):
  Qwen4 knows the efforts xhigh, high, low and off, and refuses medium, max, minimal and none with HTTP
  400; the copy maps them. The checkpoint itself stays as downloaded.
- Mistral 5 Nano accepts only the efforts low, high (its default) and max; thinking cannot be turned
  off. The kit maps the harnesses' efforts onto these (`DSH_EFFORTS`, `QUICK_EFFORT` in `phases/lib.sh`).
- Both images are CUDA 13.2 and run on the GB10's CUDA 13.0 driver through minor-version
  compatibility. The container restarts by itself after a reboot (`--restart unless-stopped`).

## Known problems and their fixes
| Symptom | Cause | Fix |
|---|---|---|
| download stops growing, no error | the hub's xet backend stalls | the kit sets `HF_HUB_DISABLE_XET=1`; kill the phase by pid, run it again (it resumes) |
| `401` from the model | the client has no key | opencode reads `PILOT_LLM_KEY` from `~/.config/pilot/env.sh`; open a new shell |
| tool call arrives as text | wrong parser, or the wrong `MODEL_FAMILY` | phase 30 sets the parsers per family (`mistral` or `qwen4`); check `MODEL_FAMILY` and rerun it |
| `400` "unsupported reasoning effort" (Qwen4) | the encoder patch is not mounted, or the Rust frontend runs | rerun phase 30 (it patches `encoding_qwen4.py` and sets `VLLM_USE_RUST_FRONTEND=0`) |
| `400` on the reasoning effort (Mistral 5 Nano) | a client sent an effort other than low, high or max (for example `none` or `medium`) | rerun phases 50, 55 and 58 with `MODEL_FAMILY=nemochonk`; the kit maps the efforts |
| `400` on `chat_template_kwargs` (Mistral 5 Nano) | the Mistral tokenizer path refuses that field (vLLM issue #75417) | no kit client sends it; remove it from a custom client |
| container exits: "the provided PTX was compiled with an unsupported toolchain" | driver older than R595 without the R580 flags | phase 30 adds them when `nvidia-smi` reports R580; run phase 30 from a shell where `nvidia-smi` works |
| phase 20: "manifest unknown" for the vLLM nightly | Docker Hub deleted the nightly tag | `VLLM_IMAGE_TAR` = the saved copy from the operator, rerun phase 20 |
| phase 42: `WARN ... download failed` | GitHub not reachable from the Spark | the shell works without that tool; rerun phase 42 when GitHub answers |
| opencode answers, but agents do not run tools | the model id in opencode.json does not match `--served-model-name` | rerun phase 50 |
| Chromium fails to start in browser-qa | missing system libraries | phase 40 prints one `sudo npx playwright install-deps chromium` line for the operator |
| container exits at load | out of memory, or memguard fired | read `~/.config/pilot/memguard.log`; stop other processes; lower `KV_BYTES` |
| `opencode run` over ssh hangs after `init` | it waits for stdin | always run it with `< /dev/null` |
| `browser-qa` has no browser tools | Playwright MCP not on PATH, or a different Chromium revision | rerun phase 40, then 50 (the server is `playwright-mcp`) |
| phase 45 prints `WARN` (fewer than 3 general engines) | public engines refuse this address (CAPTCHA, 429) | normal on some networks; search still works; run `phases/45-search.sh test` later |
| dsh answers `MISSING_CREDENTIAL` | dsh was started without `PILOT_LLM_KEY` | start it from a shell that sourced `~/.config/pilot/env.sh`, or use the unit `pilot-dsh.service` |
| dsh web UI or the operator gone after logout or reboot | no lingering for the user | operator runs `sudo loginctl enable-linger <user>` once |
| the operator answers "Provider said: ..." or names another server | a host-wide Hermes policy (`/etc/hermes`) or a wrong model setting | the unit sets `HERMES_MANAGED_DIR` to the operator's own empty directory; rerun phase 58 configure and start |
| operator log: "SQLite ... WAL-reset corruption bug" | the SQLite of uv's Python 3.13 build | harmless: Hermes uses `journal_mode=DELETE` instead of WAL |
| no operator report arrives | no ntfy server set, wrong filter, or the broker login cannot subscribe | reports stay in `~/pilot-logs/operator/alarms`; check `HERMES_ALARMS_FILTERS`; `phases/58-hermes.sh alarm-test <topic>` |
| the twin shows no operator replies | `HERMES_SIM_PREFIX` empty, or a different prefix in the twin | set the prefix the twin uses (Essen: `essen/v1/hermes`), rerun phase 58 configure and restart; `phases/58-hermes.sh sim-test` |
| `plant_command` answers "proposed, not sent" | `HERMES_PLANT_COMMANDS=propose` (the default) | intended for a real plant; only the operator decides to set `auto`, and only for a twin |
| phase 58 configure: "no broker login" | `~/.config/pilot/hermes/mqtt_alarms` is missing | ask the operator for a subscribe-only login; they write it there (two lines, mode 600); never handle the password yourself |

## When you are done
Report to the operator: each phase's result, the decode speed from phase 30's test, the engine
table from phase 45, the phase 60 result (and 55 if run), and anything that needed a decision.
Then point them to `DEMOS.md`. For dsh, tell them the web UI address and the ssh tunnel
(`ssh -L 3080:127.0.0.1:3080 <spark>`). For the operator, tell them where its reports go, the chat
API (`ssh -L 8642:127.0.0.1:8642 <spark>`, key in `~/.config/pilot/hermes/api_key`, model `hermes`)
and `pilot-hermes chat -q "..."` on the Spark.

## Optional: the Obsidian knowledge base
If the operator gives you the URL (and token, if any) of the Obsidian MCP server on the PC next
to the Spark (opencode only; dsh does not get it): put the URL in `OBSIDIAN_MCP_URL` in `config.env`; write the token to
`~/.config/pilot/obsidian_token` on the Spark (mode 600, never echo it); rerun phase 50. That adds
the `kb-scribe` agent and the `/kb` command. `kb/MIGRATION.md` is the procedure to bring their
existing vault up to the standard in `kb/` - run it only with the operator's approval, in small
batches.
