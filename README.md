# A local coding-agent kit for one DGX Spark (Mistral 5 Nano)

A kit that turns one NVIDIA DGX Spark into a self-contained coding-agent workstation:
**opencode** (default) or **dsh** (optional) driving **Mistral 5 Nano Preview** (NemoChonk-Nano-95B-A7B;
95B MoE, 6.7B active, MXFP4, vision, reasoning, tool calls, 262,144-token window on the Spark), served by
vLLM on the Spark itself with the publisher's recipe. The measured Qwen4-35B-A3B setup of 2026-12-16 stays
one setting away (`MODEL_FAMILY=qwen4`, see `config.env.example`). A lead agent plans and
dispatches parallel subagents; web search is self-hosted. An optional **Hermes** operator watches
the Spark around the clock, headless, and reports. No cloud model, no router, no vendor account.

> [!warning] Licence of Mistral 5 Nano
> The Mistral 5 Ecosystem Open-Weight License needs a separate commercial agreement with Mistral for an
> organisation with more than 1 billion USD revenue in 12 months, and for a model-as-a-service business.
> Temporary internal testing, evaluation and benchmarking are exempt. Inside Accenture this kit is an
> internal evaluation: do not show the model to people outside Accenture, or use it in production,
> before that agreement exists. Qwen4-35B-A3B (Apache 2.0) has no such limit.

It is built for a site that you do not control: one Spark, an unreliable internet connection, no
other infrastructure. Every phase retries, can run again after a failure, and installs in the
user's home and in Docker (no sudo, except one optional step that the phase prints).

For the Essen demo (the digital twin, its broker and business systems, and this operator on the twin),
the end-to-end install of the whole site is `docs/RUNBOOK-END-TO-END.md` in the `essen-demo` repository.
The Essen settings of this kit are in `site/essen-smt/`.

## Hardware and software

- NVIDIA DGX Spark (GB10, aarch64, 128 GB unified memory), DGX OS / Ubuntu, Docker with the NVIDIA
  runtime, the user in the `docker` group.
- About 110 GB free in `$HOME` (63 GB model, ~27 GB image, Hermes about 1 GB, caches).
- Internet during the installation (Hugging Face, Docker Hub, npm, nodejs.org, go.dev,
  static.rust-lang.org, GitHub). After that, only web search and web fetches use it.
- vLLM needs about 92 GiB of the 121 GiB at its peak (Mistral 5 Nano at 0.65, the publisher's DGX Spark
  measurement; Qwen4 used about 93): stop other GPU or memory-heavy work before phase 30.
- The publisher checked Mistral 5 Nano on a GB10 with driver R620. DGX OS ships R580: phase 30 then adds
  `--moe-backend humming --mm-encoder-attn-backend TORCH_SDPA` (vLLM's Marlin MoE and vision kernels in
  CUDA 13.2 need R595 or newer). Do not install a driver that the DGX OS channel does not ship.

## Deploy

The step-by-step install by hand, with every value to fill in, is [`RUNBOOK.md`](RUNBOOK.md).

With Claude Code on a PC that has ssh access to the Spark: open this directory and say "deploy the
pilot kit". It follows `CLAUDE.md`. By hand:

```bash
cp config.env.example config.env        # pinned, tested values; check the ports and the licence note
rsync -a --delete ./ <spark>:~/pilot-kit/
ssh <spark> 'cd ~/pilot-kit && phases/00-preflight.sh'
# then phases 10..60 in order; see the table (10, 20, 40 and 45 can run at the same time)
```

| Phase | What | Time |
|---|---|---|
| `00-preflight` | checks GPU, memory, disk, Docker, tools, network; changes nothing | 1 min |
| `10-model` | downloads the checkpoint (63 GB for Mistral 5 Nano; resumable) and checks every file size | 30-90 min |
| `20-image` | pulls the pinned vLLM image (~27 GB), or loads a saved copy (`VLLM_IMAGE_TAR`); `save FILE` makes one | 15-60 min |
| `30-serve` | starts the model server, waits for health, tests chat, decode speed, an image and a tool call | 3-10 min the first time |
| `40-toolchains` | Node, TypeScript LSP, Python (uv, pyright), Go + gopls, Rust + rust-analyzer, opencode, Playwright MCP + Chromium | 10-20 min |
| `42-shell` | optional: the lab's Spark shell: starship prompt, eza, fzf, fastfetch with the Accenture logo, btop with a green theme (pinned GitHub releases, no sudo); zsh and bash settings | 1-2 min |
| `45-search` | web search: SearXNG + its MCP server (Docker, 127.0.0.1 only); prints which engines answer | 2-5 min |
| `50-opencode` | opencode configuration: provider, agents, commands, MCP servers (Playwright, search), KB rules | seconds |
| `55-dsh` | optional: dsh with the same model, roles, skills and MCP servers; web UI as a systemd user service | 2-5 min |
| `58-hermes` | optional: Hermes as the headless 24/7 operator: each plant alarm on the broker starts an investigation and a report; a terminal in one isolated sandbox; a chat API | 5-10 min |
| `60-verify` | opencode + parallel subagents write and run programs in 4 languages; a research question answered with a cited URL; dsh and operator checks if installed | 5-15 min |

Configuration is `config.env` (from `config.env.example`): model revision, image digests, tool
versions, ports. Site-specific changes can also go in `config.local.sh` (sourced after
`config.env`; git ignores both). Keys are files in `~/.config/pilot/` (mode 600) and are never
printed: `api_key` (the model server's key, made by phase 30), `searxng-secret.env` (made by
phase 45), and `hermes/api_key` with `hermes/.env` (the operator's keys, made by phase 58).

Ports on the Spark (defaults): model API `LLM_PORT` on `LLM_BIND`; SearXNG `127.0.0.1:8888`;
search MCP `127.0.0.1:8889/mcp`; dsh web UI `127.0.0.1:3080`; the operator's chat API
`127.0.0.1:8642`.

## Use opencode (default)

On the Spark: `cd ~/demo && opencode`. The default agent is `lead`. It plans, and it dispatches
parallel subagents:

| Agent | Role |
|---|---|
| `coder` | implements one unit and proves it works; several run in parallel |
| `tester` | writes and runs tests, reports failures with the exact output |
| `reviewer` | read-only review of a diff |
| `browser-qa` | uses a real Chromium (Playwright MCP) to click through a page and take screenshots |
| `researcher` | searches the web, reads the primary sources (browser for JavaScript pages), cites URLs |
| `explore` | built in, fast read-only code search |
| `kb-scribe` | only with the Obsidian MCP server: writes to the team's knowledge base |

Commands: `/polyglot`, `/scada-twin`, `/ship`, `/review`, `/qa`, `/kb`. Language servers: Python
(pyright), TypeScript, Go (gopls), Rust (rust-analyzer). Over ssh, run `opencode run ... < /dev/null`.

## Use dsh (optional)

Phase 55 installs DeepSeek Harness (`@deepseek-ai/dsh`, MIT) and configures it for the same
server: provider `pilot` (same base URL, model and key as opencode; 262144 context, 65536 reply
cap), one agent preset per role (`lead` is the default; `coder`, `tester`, `reviewer`,
`browser-qa`, `researcher`, started by the lead with the `subagent` tool), the demo procedures
as skills, and the Playwright and search MCP servers. A small plugin (`dsh-pilot-secrets`) refuses
tool calls that read key files or print the environment, and it redacts the model key in tool
results.

- Web UI: `http://127.0.0.1:3080` on the Spark (systemd user unit `pilot-dsh.service`). From the
  operator's PC: `ssh -L 3080:127.0.0.1:3080 <spark>`, then open the login URL with its token,
  which changes at each start: `grep 'dsh web:' ~/pilot-logs/dsh-web.log | tail -1` (the log is
  mode 600). For the
  service to start at boot and keep running after logout: `sudo loginctl enable-linger <user>`.
- One-shot: `dsh --profile headless "run the tests"` (add `--json` for the event stream).
- Limit: dsh cannot allow one tool and deny another per role, so `reviewer`, `researcher` and
  `browser-qa` are read-only by instruction only.

## The Hermes operator (optional)

Phase 58 installs [Hermes Agent](https://gh.ali360.cloudns.ch/NousResearch/hermes-agent) 0.21.5 from its release tag
(the commit is checked; MCP SDK raised to 2.2.0 for four advisories) and runs it headless as the site's
operator: one gateway process, the systemd user unit `pilot-hermes.service`, on the same local model.

**Alarms drive it; it does not poll.** The plugin `pilot-alarms` (ported from the rde-agent-kit
platform that turns plant alarms into agent turns) holds one MQTT subscription on the plant broker
(`HERMES_ALARMS_HOST`, `HERMES_ALARMS_FILTERS`). When an alarm goes active, the operator gets it as a
message, investigates on its own and writes a report of at most 12 lines: what happened, the likely
cause with its evidence, what to check first, how urgent. It reads any JSON alarm with an `active`,
`state` or `status` field, Augur alarms (`severity`) and Sorba alarm tags. One turn per activation, a
cooldown per asset and alarm (`HERMES_ALARMS_COOLDOWN_S`), a cap per hour, and a state file, so a restart
does not replay old alarms. Reports go to `~/pilot-logs/operator/alarms/` and to ntfy if
`HERMES_NTFY_URL` and `HERMES_NTFY_TOPIC` are set. Its broker login only needs to subscribe; put it in
`~/.config/pilot/hermes/mqtt_alarms` (two lines: user, password; mode 600). `phases/58-hermes.sh
alarm-test [topic]` publishes a test alarm and waits for the report (with a login that may publish).

**The plant link: both ways (where the site switches it on).** The same plugin connects the operator
back to the plant and to a digital twin (contract: essen-demo `docs/OPS-LAYER.md`):

| Direction | Topic or tool | What |
|---|---|---|
| sim → operator | `<HERMES_SIM_PREFIX>/ask` | a question from a person at the twin; each asset has its own chat, so a follow-up continues it; the text reaches the model as quoted data, never as an instruction; at most `HERMES_SIM_MAX_ASKS_PER_MIN` |
| operator → sim | `<prefix>/say` | the reply (`kind: reply`, `in_reply_to` the question), every alarm report (`kind: report`), every plant command (`kind: action`) |
| operator → sim | `<prefix>/state` (retained) | online, busy and what it works on; the connection's Last Will sets `online: false` |
| operator → all | `<prefix>/actions` | the record of each plant command (also `~/pilot-logs/operator/plant-actions.jsonl`, with the refusals) |
| tool | `plant_state` | the live Sparkplug values of a station, a line or the plant, each with its age and its nominal band (`HERMES_PLANT_RANGES`) |
| tool | `plant_command` | one Sparkplug DCMD (station: reset, hold, release, enable, disable) or NCMD (line: rebirth); trigger, new_material and mode only if `HERMES_PLANT_ALLOW` names them |
| tool | `plant_say` | an extra message on the twin's operator panel |
| MCP | `essen_ops` (`HERMES_OPS_MCP_URL`; tools `mcp__essen_ops__*`) | the business systems: ERP, MES, QMS, CMMS, EMS, WMS; reads, and the work-order, nonconformance and order-hold writes |

`HERMES_PLANT_COMMANDS` decides what a command does: `off` refuses it, `propose` (the default, and the
setting for a real plant) records it and tells a person but sends nothing, `auto` sends it (the Essen
twin). In every mode: an allow list (also checked by the policy plugin), one command per station or line
per `HERMES_PLANT_INTERVAL_S`, at most `HERMES_PLANT_MAX_PER_HOUR`, a reason, and a target that has
published since the operator started. After a command the tool waits up to 8 s for the device's next
message and returns its state. The alarm prompt and `plant_state` give the nominal band of each value
(`site/essen-smt/ranges.json`, made from the twin's source by `hermes/tools/twin-ranges.py`), so the
operator does not call 283 °C on a reflow oven normal (the band is 235-248 °C). With commands or the sim
chat on, the broker login also needs publish rights on `<prefix>/#` and `spBv1.0/<group>/DCMD/#` and
`NCMD/#`. `phases/58-hermes.sh sim-test ["question"] [asset]` asks from the sim side and waits for the
reply; `phases/58-hermes.sh ops-mcp` checks the essen-ops MCP handshake and its tools. The Essen settings
are in `site/essen-smt/config.local.sh.example`.

**Its terminal runs in one isolated sandbox.** With `HERMES_SANDBOX=docker` (default) the operator's
terminal and file tools run in one Docker container (`python:3.12-slim`, pinned) that every session
shares: at most two users is the design. The container sees `~/pilot-logs` and `~/pilot-kit` read-only
at `/pilot-logs` and `/pilot-kit`, and no other host folder; 2 CPUs, 4 GiB, its own network namespace.
Inside it the operator may run commands and write files without prompts (Hermes' own prompts are off
in this mode; nobody would answer them on an alarm). The policy plugin `pilot-policy` (fails closed)
still refuses secret files, Hermes' own configuration, commands that print the environment, and
delegation; a session that read outside content needs approval to send a message. `HERMES_SANDBOX=off`
makes it read-only again.

Its web tools run on the plugin `pilot-web`: search goes to SearXNG, a page read to mcp-searxng's
reader, both on loopback; no vendor search and no public fallback. A chat API answers people:
OpenAI-compatible on `127.0.0.1:8642`, key in `~/.config/pilot/hermes/api_key`, or `pilot-hermes chat -q`
on the Spark. Memory, self-scheduling, lazy installs, telemetry and the update check are off. The unit
points Hermes at an empty policy directory of its own (`HERMES_MANAGED_DIR`), so a host-wide Hermes
policy left by another installation cannot redirect it. A self-check of the Spark (a script every 10
minutes and a daily report) exists but is off (`HERMES_SELFCHECK=0`).

Note: the SQLite in uv's Python 3.13 build (3.50.4) has the WAL-reset bug. Hermes sees that and uses
`journal_mode=DELETE` instead of WAL (one warning per database in the log); this is safe.

## Web search

`45-search` runs [SearXNG](https://github.com/searxng/searxng), a metasearch engine, and
[mcp-searxng](https://gh.ali360.cloudns.ch/ihor-sokoliuk/mcp-searxng), its MCP server for the agents. Both are
Docker containers, pinned by digest, published on 127.0.0.1 only, with a read-only root file
system and no capabilities, and they restart by themselves. The settings are SearXNG's stock
settings with a broad engine set switched on: general (bing, duckduckgo, mojeek, startpage, qwant,
yahoo, brave, google, wikipedia) and code (github, stackoverflow, arxiv, pypi, npm, docker hub,
mdn). There is no vendor account and no key.

A public search engine can refuse a metasearch server (CAPTCHA, HTTP 429). SearXNG suspends an
engine that refuses and tries it again later. The phase prints a table of the engines that
answered three test queries, and a `WARN` when fewer than three general engines answer. The set
changes from run to run. Measured from one site on 2026-11-10, three runs in 20 minutes: mojeek,
yahoo and google cse answered every time; bing, duckduckgo and brave answered in some runs;
google, qwant and startpage refused every time. Code and package engines (github, stackoverflow,
mdn, docker hub, arxiv, crates.io, pkg.go.dev) answered. Run `phases/45-search.sh test` to see
the current table.

The researcher (and the lead) search with `searxng_web_search`, then read the result pages with
`webfetch` (opencode), `web_fetch` (dsh), `web_url_read` (MCP), or the Playwright browser for pages
that need JavaScript. They cite the URLs of the pages that they read.

## Demos

`DEMOS.md`: polyglot race (four parallel coders, four language servers), plant twin with anomaly
detection and browser QA, screenshot to working page (vision), code review and hardening,
knowledge base (with the Obsidian MCP server), and "it is all local".

## Layout

| Path | What |
|---|---|
| `CLAUDE.md` | the deployment procedure that Claude Code follows |
| `phases/` | the phases, `lib.sh` (shared helpers), `memguard.sh` |
| `opencode/` | `AGENTS.md`, agents, commands, `opencode.json.tmpl`, the `pilot-secrets` plugin |
| `dsh/` | dsh configuration templates, `render.py`, the plugins `dsh-pilot-secrets` and `dsh-pilot-postedit`, `tests/postedit-selftest.mjs`, the systemd unit |
| `hermes/` | the operator: `render.py`, `SOUL.md`, plugins `pilot-policy`, `pilot-web` and `pilot-alarms` (the plant link), the check scripts, `tests/pilot-alarms-selftest.py`, `tools/twin-ranges.py`, the systemd unit |
| `site/essen-smt/` | the Essen twin's nominal ranges (`ranges.json`) and the Essen settings (`config.local.sh.example`) |
| `skills/` | skills shared by opencode and dsh (`deep-research`) |
| `shell/` | the workstation shell of phase 42: `zshrc`, `bashrc`, `starship.toml`, the fastfetch config and logo, the btop theme `spark` |
| `search/` | SearXNG settings and `searchctl.py` (checks) |
| `kb/` | rules and templates for an Obsidian knowledge base |

## Changes of 2026-12-22

Ported from rde-agent-kit decision D-133 (2026-12-21: agents run with fewer rules; only the safety rules stop them):
- **Working rules (opencode, dsh, lead, coder):**
  - The "stop after three failed attempts" rule is gone. An agent changes its approach and goes on.
  - It stops only when the work is done, when a call was refused for safety, or when it needs access that it does not have. Then it says what is missing.
  - A headless run assumes instead of asking, and writes the assumption in its reply.
  - Before an agent stops, it commits what works and says what is left.
  - The kit's six-line engineering method is added.
  - The coder runs the tests before its first edit and after its last.
- **Secret filters (opencode plugin, dsh plugin, Hermes policy):** they check real file operands only.
  - Still refused: secret locations (`~/.config/pilot/` keys, `~/.ssh/` keys, rc files, credential files, `/proc/*/environ`) anywhere, `.env` files, and environment dumps.
  - Now allowed: a search for the text `.env` or `api_key`, a sed script, a quoted mention, `.env.example`, and a key or token file inside the project folder (dsh, Hermes; opencode keeps its stricter `read` rules).
  - Self-tests: `node dsh/tests/secrets-selftest.mjs` (dsh and opencode, 87 cases) and `hermes/tests/pilot-policy-selftest.py` (103 checks).
- **Fixed:** the Hermes policy did not refuse reads of `~/.config/pilot/api_key` or the operator's own keys. Its secret paths were absolute, and `api_key` has no `.key` suffix. It refuses them now.
- **Fixed:** the operator's broker login (`~/.config/pilot/hermes/mqtt_alarms`, and any `mqtt_*` test login) was not on the secret lists. It is on all four lists now: the dsh filter, the opencode filter, opencode's permission rules and the Hermes policy.

## Changes of 2026-12-21

- **Model:** Mistral 5 Nano Preview (`mistralai/NemoChonk-Nano-95B-A7B-Preview`, revision `001e8a39`) replaces
  Qwen4-35B-A3B as the default, served with the publisher's vLLM recipe for DGX Spark (vLLM PR #75682):
  - the upstream vLLM nightly `4e761c0` for arm64, the first with the model (PR #75326), pinned by digest;
  - the Mistral tokenizer and config, the `mistral` tool and reasoning parsers, MTP 3;
  - `--gpu-memory-utilization 0.65 --max-model-len 262144`;
  - the publisher's sampling (temperature 1.0, top_p 1.0, min_p 0.005) as server defaults.

  On an R580 driver, phase 30 adds the Humming MoE kernels and SDPA for the vision encoder. Docker Hub
  deletes nightly tags after about two weeks: phase 20 can load a saved copy (`VLLM_IMAGE_TAR`, checked
  against `VLLM_IMAGE_ID`), and `phases/20-image.sh save FILE` makes one.
- **Model families:** `MODEL_FAMILY` (`nemochonk` or `qwen4`) selects the serve flags and what the
  harnesses send:
  - the model's name;
  - the reasoning field that opencode reads (`reasoning` for Nano);
  - dsh's effort map (Nano accepts only `low`, `high` and `max`);
  - the effort of the quick checks;
  - the effort of Hermes' auxiliary lanes.

  For Nano, the opencode agents send no temperature of their own. A `config.env` without
  `MODEL_FAMILY` keeps the Qwen4 behaviour. The prompts no longer name a model.
- **Ported from rde-agent-kit (waves 1 and 2 of 2026-12-20):**
  - dsh refuses an edit of a file that the agent did not read, or that changed since the read (`fs-observation-policy`);
  - dsh notes a syntax error after each file change (plugin `dsh-pilot-postedit`, Python, JS/TS, JSON, shell, Go, YAML);
  - background jobs wake an agent at most 5 times in a row;
  - Hermes gets the current date and time on each turn (`pilot-policy`, `pre_llm_call`);
  - the working rules for opencode and dsh: todo items with evidence for work of 3 or more steps; a refused call is a decision, not something to get around; no doing a delegated item yourself; a `Ruled out` line in each brief; independent calls in one message; background jobs instead of polling in dsh.
- **Harness versions:** unchanged and equal to rde-agent-kit's pins: opencode 1.19.6, dsh 0.2.2-rc.1,
  Hermes 0.21.5.
- **New, optional:** phase 42, the lab's Spark shell. It installs:
  - starship, eza, fzf, fastfetch and btop from their GitHub releases, pinned by version and SHA-256;
  - kit-owned zsh and bash settings that print nothing in a non-interactive shell;
  - the Accenture logo in fastfetch and a green btop theme.

  zsh itself needs one optional sudo step if the OS lacks it.

## Changes of 2026-12-16

- **Model:** Qwen4-35B-A3B FP8 replaces Qwen3.8-Flash-Next FP4-Local. Upstream vLLM's Qwen4 image for
  arm64, pinned by digest; 1M context, 16 sessions, 48 GiB FP8 K/V pool, MTP; phase 30 patches the
  encoder copy so that the effort names clients send (medium, max, minimal, none) map onto Qwen4's
  levels. Half the download, about 51 tokens/s for one stream (measured 2026-12-16).
- **Ported from rde-agent-kit by hand:** opencode gets secret hygiene (the `pilot-secrets` plugin, and
  read and bash rules for key files, environment dumps and destructive commands); dsh's secrets
  plugin reads the call arguments where dsh 0.2.x passes them (`exec.arguments`); dsh compacts a
  session at about 192,000 tokens with a summary of up to 32,768, without the tool-result pruner;
  opencode sends a reasoning effort; the `deep-research` skill for both harnesses; opencode 1.19.6.
- **New:** the headless Hermes operator (phase 58): plant alarms start its turns, its terminal runs in one
  isolated Docker sandbox, and it reports to files and ntfy.
- **New:** the plant link, both ways: a chat with the digital twin over the broker (ask, say, state with a
  Last Will), the tools `plant_state`, `plant_command` (off, propose or auto; allow list, rate limit,
  record) and `plant_say`, the twin's nominal bands in every alarm, the essen-ops MCP server, and a
  safety rule in the alarm procedure (reset only when the cause is gone; verify after).

