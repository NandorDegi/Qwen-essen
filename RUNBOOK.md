# Runbook: install the kit on a DGX Spark by hand

This is the step-by-step install, without Claude Code. With Claude Code, open this directory and
say "deploy the pilot kit"; it follows `CLAUDE.md`, which runs the same steps.

`<spark>` is the ssh name of the Spark. `<user>` is the user on the Spark.

## 0. Before you start

1. On the Spark, check that the user is in the `docker` group: `ssh <spark> 'docker ps'` works
   with no sudo.
2. Make sure that about 150 GB is free in the home directory: `ssh <spark> 'df -h ~'`.
3. Stop other GPU or memory-heavy work on the Spark: `ssh <spark> 'nvidia-smi; free -g'`.

## 1. Make `config.env`

`config.env` holds the pins. It is not in git. Make it from the example on your PC:

```bash
cp config.env.example config.env
```

The example holds tested values (2026-12-16): Qwen4-35B-A3B in FP8 and the upstream vLLM Qwen4 image
for arm64, both pinned. Check these three only if you change the model or the image:

| Value | Tested value | How to find another |
|---|---|---|
| `MODEL_REPO` | `Qwen/Qwen4-35B-A3B-FP8` | the model card of the checkpoint you use |
| `MODEL_REVISION` | `4d35041fcd017a5608bd83bb65388757919d029c` (pin it; do not use `main`) | `git ls-remote https://huggingface.co/<MODEL_REPO> HEAD` |
| `VLLM_IMAGE` | `vllm/vllm-openai@sha256:d835af2c…` (tag `qwen4-arm64-cu132`) | `docker buildx imagetools inspect <registry/image:tag>` shows the digest |

> [!warning] The image must be one that the site can pull. A locally built image on another
> machine does not work at the site. If the image is in a private registry, run `docker login`
> on the Spark before phase 20.

Check the ports and the bind address:

- `LLM_BIND=127.0.0.1` keeps the model on the Spark. Set `0.0.0.0` only if the operator's PC must
  use the model; the API key still applies (`LLM_AUTH=key`).
- `LLM_PORT=8000`, `SEARCH_PORT=8888`, `SEARCH_MCP_PORT=8889`, `DSH_WEB_PORT=3080`, `HERMES_API_PORT=8642`. Change a port
  if something on the Spark already uses it: `ssh <spark> 'ss -ltn'`.
- Site-only changes can go in `config.local.sh` instead (git ignores it too).

Do not put a key or a password in `config.env`. The kit makes its keys in `~/.config/pilot/`.

## 2. Copy the kit and run the preflight

```bash
rsync -a --delete ./ <spark>:~/pilot-kit/
ssh <spark> 'cd ~/pilot-kit && phases/00-preflight.sh'
```

Continue only when every line is `OK`. A `WARN` needs a decision. A `FAIL` stops the install.

## 3. Start the long phases (at the same time)

Phases 10, 20, 40 and 45 do not depend on each other. Start them detached, so a dropped ssh
session does not stop them:

```bash
for p in 10-model 20-image 40-toolchains 45-search; do
  ssh <spark> "cd ~/pilot-kit && mkdir -p ~/pilot-logs && setsid nohup phases/$p.sh > ~/pilot-logs/$p.log 2>&1 < /dev/null &"
done
```

Check them from time to time (do not keep an ssh session open for hours):

```bash
ssh <spark> 'tail -3 ~/pilot-logs/10-model.log ~/pilot-logs/20-image.log ~/pilot-logs/40-toolchains.log ~/pilot-logs/45-search.log'
```

| Phase | Time | Done when |
|---|---|---|
| `10-model` | 1-3 h | every file size checked, `OK` |
| `20-image` | 15-60 min | image pulled, digest matches, `OK` |
| `40-toolchains` | 10-20 min | `OK`; it can print one sudo line (step 6) |
| `45-search` | 2-5 min | a search returns results, the MCP server lists 4 tools, the engine table |

If a phase stops on the network, run it again. Every phase resumes. After three failures, keep
the last 30 lines of its log and stop.

## 4. Start the model server

Phase 30 needs phases 10 and 20. It uses about 93 GiB of the 121 GiB: the FP8 weights (the n-gram
table stays in the checkpoint files), a fixed 48 GiB FP8 K/V pool for 16 sessions and the runtime.

```bash
ssh <spark> 'cd ~/pilot-kit && setsid nohup phases/30-serve.sh > ~/pilot-logs/30-serve.log 2>&1 < /dev/null &'
ssh <spark> 'tail -5 ~/pilot-logs/30-serve.log'
```

The first start loads the model and captures CUDA graphs: about 3 to 10 minutes (2.5 minutes on a
warm cache). Done when the log shows the chat test, the decode speed (about 45 to 50 tokens/s for one
stream), the image test and the tool-call test as `OK`. The container restarts by itself after a reboot.

> [!warning] If the container stops during the load, read `~/.config/pilot/memguard.log` on the
> Spark. If memguard fired, set `KV_BYTES=32G` in `config.env`, copy the kit again (step 2) and run
> phase 30 again.

## 5. Configure the harnesses

```bash
ssh <spark> 'cd ~/pilot-kit && phases/50-opencode.sh'   # opencode (default)
ssh <spark> 'cd ~/pilot-kit && phases/55-dsh.sh'        # dsh (optional)
ssh <spark> 'cd ~/pilot-kit && phases/58-hermes.sh'     # the Hermes operator (optional)
```

Phase 58 installs Hermes Agent 0.21.5 from its release tag (the commit is checked) into
`~/.local/share/pilot-hermes`, pulls the sandbox image, writes the operator's home in
`~/.config/pilot/hermes` and starts the user unit `pilot-hermes.service`. Before you run it, for the
plant alarms:

1. Get a login on the plant broker that may **subscribe** to the alarm topics (no publish needed).
2. On the Spark, write it to `~/.config/pilot/hermes/mqtt_alarms`: line 1 the user, line 2 the
   password; `chmod 600`. Never paste it into a chat or a ticket.
3. In `config.env`: `HERMES_ALARMS_HOST`, `HERMES_ALARMS_PORT` and `HERMES_ALARMS_FILTERS` (comma-
   separated MQTT filters; the first `+` is the asset, the second the alarm, for example
   `alarms/factory-twin/+/+` or `alarms/augur/#`).

Optional: `HERMES_NTFY_URL` and `HERMES_NTFY_TOPIC` send the reports to an ntfy server; empty, they stay
in `~/pilot-logs/operator/alarms`. `HERMES_WEB=0` takes web search away from the operator.
`HERMES_SANDBOX=off` takes its terminal away (read only). Test the alarm path with
`phases/58-hermes.sh alarm-test <topic>` (it needs a login that may publish on that topic:
`HERMES_ALARMS_TEST_CRED_FILE`).

## 6. The sudo steps (one time, the operator runs them)

The kit uses no sudo. Two optional steps need it:

1. If phase 40 printed a line with `playwright install-deps`, run that line on the Spark. Without
   it, the browser agent cannot start Chromium.
2. For the dsh web UI and the Hermes operator to start at boot and keep running after logout:
   `sudo loginctl enable-linger <user>`.

## 7. Verify

```bash
ssh <spark> 'cd ~/pilot-kit && phases/60-verify.sh'
```

Done when every line is `OK`: opencode with parallel subagents writes and runs programs in four
languages (Go, Rust, TypeScript, Python), the researcher answers a question with a cited URL, the
dsh check passes if dsh is installed, and the operator check passes if Hermes is installed (policy,
jobs, health check, chat API).

## 8. Use it

- opencode: on the Spark, `cd ~/demo && opencode`. Over ssh: `opencode run "..." < /dev/null`.
- dsh web UI: `ssh -L 3080:127.0.0.1:3080 <spark>`, then open the login URL from
  `ssh <spark> "grep 'dsh web:' ~/pilot-logs/dsh-web.log | tail -1"` (the token changes at each
  start).
- The operator: it reports each plant alarm by itself (see step 5). To ask it something, use its chat API on the
  Spark: `pilot-hermes chat -q "how is the model server?"`, or from the operator's PC through
  `ssh -L 8642:127.0.0.1:8642 <spark>` with the key in `~/.config/pilot/hermes/api_key` (an
  OpenAI-compatible endpoint, model name `hermes`).
- Demos: `DEMOS.md`.

## Operate

| Task | Command (on the Spark) |
|---|---|
| Model server status | `docker ps --filter name=pilot-llm`; `curl -s 127.0.0.1:8000/health` |
| Model server log | `docker logs --tail 50 pilot-llm` |
| Restart the model | `docker restart pilot-llm` (a few minutes after the first start) |
| Search engines that answer now | `cd ~/pilot-kit && phases/45-search.sh test` |
| dsh web UI | `systemctl --user status pilot-dsh.service`; `systemctl --user restart pilot-dsh.service` |
| Memory guard log | `tail ~/.config/pilot/memguard.log` |
| Operator: state and reports | `cd ~/pilot-kit && phases/58-hermes.sh status`; `ls -t ~/pilot-logs/operator/alarms` |
| Operator: test the alarm path | `cd ~/pilot-kit && phases/58-hermes.sh alarm-test alarms/test-station/test-alarm` |
| Operator: its sandbox | `docker ps --filter ancestor=python:3.12-slim`; it keeps its state in `~/.config/pilot/hermes/sandboxes` |
| Operator: restart, log | `systemctl --user restart pilot-hermes.service`; `tail ~/pilot-logs/hermes-gateway.log` |
| Update a pin | change `config.env`, copy the kit (step 2), run that phase again |

The keys are in `~/.config/pilot/` (mode 600): `api_key` (model server),
`searxng-secret.env` (search), and `hermes/api_key` and `hermes/.env` (the operator). Never print them, and never copy them into a ticket or a chat.

For other problems, see "Known problems and their fixes" in `CLAUDE.md`.
