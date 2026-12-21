"""Render the Hermes operator's home from the kit. Standard library only (no YAML module: JSON is YAML).

  python3 -I hermes/render.py KIT HERMES_HOME

Values come from the environment (phase 58 exports them from config.env). Writes, in HERMES_HOME:
  config.yaml                       the profile: local model, tools, hardening, platforms
  SOUL.md                           the operator's instructions
  .no-bundled-skills                Hermes seeds only its essential skill
  plugins/pilot-policy/             the tool policy (policy.json written here) - fails closed
  plugins/pilot-web/                web_search and web_extract on SearXNG (HERMES_WEB=1 and phase 45)
  plugins/pilot-alarms/             the plant link (HERMES_ALARMS_HOST): alarms start operator turns; the sim chat
                                    (HERMES_SIM_PREFIX); tools plant_state, plant_command (HERMES_PLANT_COMMANDS
                                    off|propose|auto), plant_say; ranges.json = HERMES_PLANT_RANGES
  scripts/pilot-health.py, pilot-report.py, pilot-ops.json   the scheduled checks and their settings
Keys never go here: the model key and the API key are in HERMES_HOME/.env, which phase 58 writes.

The hardening keys are the ones rde-agent-kit sets for its Hermes operator profile (ported by hand on
2026-12-16): no memory, no curator, no self-scheduling, no lazy installs, no telemetry, no update check,
no model catalogue, no free third-party web search, approvals manual and denied when headless.
"""
import json
import os
import shutil
import sys
from pathlib import Path


def env(name, default=None):
    v = os.environ.get(name, default)
    if v is None:
        sys.exit(f"hermes/render.py: {name} is not set")
    return v


def write(path: Path, text: str, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.chmod(mode)
    tmp.replace(path)


def copy_dir(src: Path, dst: Path):
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


# Commands that print the environment or a resolved config (rde-agent-kit secrets_policy command_res).
ENV_DUMP_RES = [
    r"^\s*(?:/usr/bin/)?(?:env|printenv|set|export|declare|typeset)\s*$",
    r"^\s*(?:/usr/bin/)?env(?:\s+(?:-0|--null|-i|--ignore-environment))+\s*$",
    r"\bprintenv\b",
    r"^\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)+(?:/usr/bin/)?env\s*$",
    r"^\s*export\s+-p\b",
    r"^\s*(?:declare|typeset)\s+-[a-zA-Z]*[xp]",
    r"/proc/[^/\s]+/environ",
    r"\bos\.environ\s*\)",
    r"\bprocess\.env\s*\)",
    r"\bopencode\s+debug\s+config\b",
    r"\bdsh\b.*--dump-config\b",
    r"\bhermes\b.*\bconfig\s+show\b",
]
_B = r"(?:^|(?<=[\s'\"`=:(<>|;&,/\[{]))"
_E = r"(?=$|[\s'\"`):;,|&<>\]}])"
_H = r"(?:~|\$HOME|\$\{HOME\}|/home/[^/\s'\"`]+|/root)"
SECRET_PATH_RES = [
    _B + r"[^/\s'\"`]*\.token" + _E,
    _B + r"[^/\s'\"`]*\.key" + _E,
    _B + r"\.env(?:\.[^/\s'\"`]*)?" + _E,
    _B + r"[^/\s'\"`]*\.env" + _E,
    _H + r"/\.(?:bashrc|zshrc|zshenv|profile|bash_profile|zprofile|netrc|git-credentials)" + _E,
    _H + r"/\.ssh/(?:id_[^/\s'\"`]*|[^/\s'\"`]*\.pem)" + _E,
    r"/proc/[^/\s'\"`]*/environ",
]
SECRET_ALLOW_RES = [_B + r"\.env\.(?:example|sample|template)" + _E]
TERMINAL_DENY = ["*--safe-mode*", "*HERMES_SAFE_MODE*", "*HERMES_MANAGED_DIR*", "*HERMES_HOME=*",
                 "*--ignore-user-config*", "*--ignore-rules*", "rm -rf /*", "rm -rf ~*", "*--no-verify*"]


def main(kit: Path, home: Path):
    pilot_home = env("PILOT_HOME")
    web = env("HERMES_WEB", "0") == "1" and env("SEARCH_ENABLED", "0") == "1"
    auth = env("LLM_AUTH") == "key"
    base_url = f"http://127.0.0.1:{env('LLM_PORT')}/v1"
    api_key = "${PILOT_LLM_KEY}" if auth else "none"
    model = env("SERVED_NAME")
    window = int(env("MAX_MODEL_LEN"))
    if window < 64000:
        sys.exit("hermes/render.py: Hermes needs a model window of at least 64,000 tokens")
    sandbox = env("HERMES_SANDBOX", "docker") == "docker"
    alarms_on = bool(env("HERMES_ALARMS_HOST", ""))
    spb = env("HERMES_ALARMS_SPARKPLUG", "")
    toolsets = ["file"] + (["terminal", "todo"] if sandbox else []) + (["web"] if web else []) \
        + ["skills", "clarify", "session_search"]
    # The plant link (pilot-alarms): its tools are the plugin toolset pilot-plant.
    plant_mode = env("HERMES_PLANT_COMMANDS", "propose")
    if plant_mode not in ("off", "propose", "auto"):
        sys.exit(f"hermes/render.py: HERMES_PLANT_COMMANDS is {plant_mode!r}, not off, propose or auto")
    plant_allow = [c.strip() for c in env("HERMES_PLANT_ALLOW", "reset,hold,release,enable,disable,rebirth").split(",") if c.strip()]
    known_cmds = {"reset", "hold", "release", "enable", "disable", "trigger", "new_material", "mode", "rebirth"}
    if set(plant_allow) - known_cmds:
        sys.exit(f"hermes/render.py: HERMES_PLANT_ALLOW names unknown commands {sorted(set(plant_allow) - known_cmds)}")
    sim_prefix = env("HERMES_SIM_PREFIX", "").strip().rstrip("/")
    ranges_src = env("HERMES_PLANT_RANGES", "")
    ops_mcp = env("HERMES_OPS_MCP_URL", "").strip()
    turn_toolsets = toolsets + (["pilot-plant"] if alarms_on else [])
    plugins = ["pilot-policy"] + (["pilot-web"] if web else []) + (["pilot-alarms"] if alarms_on else [])
    # Mistral 5 Nano refuses the thinking-off effort ("none") that Hermes' quick auxiliary lanes send; Hermes
    # would retry at "low" after one HTTP 400. Give them the operator's effort from the start.
    aux_extra = {"reasoning_effort": env("HERMES_EFFORT")} if env("MODEL_FAMILY", "qwen4") == "nemochonk" else {}
    aux = {t: {"provider": "custom", "base_url": base_url, "api_key": api_key, "model": model, **aux_extra}
           for t in ["vision", "compression", "approval", "review", "mcp", "title_generation", "triage_specifier",
                     "profile_describer", "goal_judge", "monitor"]}
    config = {
        "_config_version": 46,   # Hermes v0.21.5: stamped, so Hermes does not migrate (rewrite) this file
        "model": {"provider": "custom", "base_url": base_url, "api_key": api_key, "default": model,
                  "context_length": window},
        "custom_providers": [{"name": "pilot", "base_url": base_url, "extra_body": {"max_tokens": 16384}}],
        # Hermes reads the effort here, not under model: (unset, it sends "medium" on every request).
        "agent": {"reasoning_effort": env("HERMES_EFFORT")},
        "toolsets": toolsets,
        # The API server ignores `toolsets`; without this a chat turn would get Hermes' full default set.
        # The alarms platform likewise (its default would be the composite hermes-alarms).
        "platform_toolsets": {"api_server": turn_toolsets, **({"alarms": turn_toolsets} if alarms_on else {})},
        # essen-ops (the Essen business systems: ERP, MES, QMS, CMMS, EMS, WMS) over streamable HTTP, if set.
        # The key has no hyphen: Hermes names the tools mcp__<server>__<tool> with "-" made "_", and the policy
        # plugin looks the server up by that name.
        "mcp_servers": ({"essen_ops": {"url": ops_mcp, "timeout": 120, "connect_timeout": 15,
                                       "sampling": {"enabled": False}}} if ops_mcp else {}),
        "tools": {"tool_search": {"enabled": "off"}, "connectors": {"enabled": False}},
        # Sandboxed: Hermes' own command prompts are off, because nobody answers them on an alarm and the
        # commands run in the container (Hermes keeps the prompts on for any Docker sandbox with host mounts,
        # even read-only ones). Its hard-line guards and the pilot-policy plugin still apply. Read only: manual.
        "approvals": {"mode": "off" if sandbox else "manual", "cron_mode": "deny", "single_query_mode": "deny",
                      "unattended_mode": "deny", "deny": TERMINAL_DENY},
        "hooks_auto_accept": False,
        "auth": {"adopt_external_logins": False},
        # A message that arrives while its chat is busy (a second sim question on the same asset, a person on the
        # API) waits for the current turn: it must not redirect an alarm investigation. Hermes' default is interrupt.
        "display": {"busy_input_mode": "queue", "busy_ack_detail": False},
        # No first-touch tips or profile-building offer: nobody reads them on the sim panel or an alarm chat.
        "onboarding": {"profile_build": "off",
                       "seen": {"busy_input_prompt": True, "tool_progress_prompt": True,
                                "openclaw_residue_cleanup": True, "profile_build_offered": True}},
        "security": {"redact_secrets": True, "allow_lazy_installs": False,
                     "allow_data_training_tiers_noninteractive": False, "protected_instruction_files": True,
                     "tirith_enabled": False},
        "memory": {"memory_enabled": False, "user_profile_enabled": False},
        "skills": {"write_approval": True, "guard_agent_created": True, "inline_shell": False, "creation_nudge_interval": 0},
        "curator": {"enabled": False},
        "cron": {"allow_agent_scheduling": False},
        "delegation": {"max_spawn_depth": 1, "orchestrator_enabled": False, "subagent_auto_approve": False,
                       "max_concurrent_children": 1, "child_timeout_seconds": 900,
                       "provider": "custom", "base_url": base_url, "api_key": api_key, "model": model},
        "auxiliary": aux,
        "updates": {"check": False},
        "telemetry": {"shared_metrics": {"enabled": False, "send": False}},
        "nous": {"guest": False},
        "model_catalog": {"enabled": False},
        # Hermes refreshes https://models.dev every 4 h on its own; a loopback port with no listener refuses at once.
        "models_dev": {"url": "http://127.0.0.1:9/api.json"},
        "lsp": {"install_strategy": "manual"},
        "web": ({"keyless_fallback": False, "backend": "pilot-web", "search_backend": "pilot-web", "extract_backend": "pilot-web"}
                if web else {"keyless_fallback": False}),
        "timezone": env("TZ_NAME", "UTC"),
        "plugins": {"hook_callback_timeout": 10, "enabled": plugins, "disabled": []},
        "context_file_max_chars": 65536,
    }
    if sandbox:
        # The terminal and the file tools run in ONE container for this profile (container_persistent:
        # every session and both users share it). No host directory but the two read-only mounts; the
        # network stays on, so the operator can reach the plant's broker and historian to diagnose.
        config["terminal"] = {
            "backend": "docker", "docker_image": env("HERMES_SANDBOX_IMAGE"), "container_persistent": True,
            "container_cpu": int(env("HERMES_SANDBOX_CPU", "2")), "container_memory": int(env("HERMES_SANDBOX_MEMORY_MB", "4096")),
            "container_disk": 20480, "docker_network": True, "docker_mount_cwd_to_workspace": False,
            "docker_volumes": [f"{env('PILOT_LOGS')}:/pilot-logs:ro", f"{env('KIT_DIR')}:/pilot-kit:ro"],
            "docker_forward_env": [], "docker_env": {}, "timeout": 180}
    platforms = {}
    if env("HERMES_NTFY_URL", "") and env("HERMES_NTFY_TOPIC", ""):
        t = env("HERMES_NTFY_TOPIC")
        platforms["ntfy"] = {"enabled": True, "extra": {"server": env("HERMES_NTFY_URL"), "topic": t,
                                                        "publish_topic": t, "markdown": True}}
    if alarms_on:
        # The trigger: plant alarms on an MQTT broker (no poll). The login file has two lines, user and
        # password; the operator's broker user only needs to subscribe.
        platforms["alarms"] = {"enabled": True, "extra": {
            "host": env("HERMES_ALARMS_HOST"), "port": int(env("HERMES_ALARMS_PORT", "1883")),
            "cred_file": env("HERMES_ALARMS_CRED_FILE"),
            "watches": [{"filter": f.strip()} for f in env("HERMES_ALARMS_FILTERS", "").split(",") if f.strip()],
            # Sparkplug B: a device is in alarm while a metric has one of the given values (twin: state_code 2).
            "sparkplug": ({"filter": spb, "metric": env("HERMES_ALARMS_SPARKPLUG_METRIC", "state_code"),
                           "active": [int(v) for v in env("HERMES_ALARMS_SPARKPLUG_ACTIVE", "2").split(",") if v.strip()],
                           "alarm": env("HERMES_ALARMS_SPARKPLUG_ALARM", "FAULT")} if spb else None),
            "state_file": f"{home}/alarms-state.json", "cooldown_s": int(env("HERMES_ALARMS_COOLDOWN_S", "1800")),
            "max_per_hour": int(env("HERMES_ALARMS_MAX_PER_HOUR", "6")),
            "ntfy_url": env("HERMES_NTFY_URL", ""), "ntfy_topic": env("HERMES_NTFY_TOPIC", ""),
            "reply_dir": f"{env('PILOT_LOGS')}/operator/alarms", "allowed_users": ["plant"],
            # The sim chat (essen-demo docs/OPS-LAYER.md section 4): <prefix>/ask in; say, state, actions out.
            "sim_prefix": sim_prefix, "max_asks_per_min": int(env("HERMES_SIM_MAX_ASKS_PER_MIN", "6")),
            "ranges_file": str(home / "plugins" / "pilot-alarms" / "ranges.json") if ranges_src else "",
            # Plant commands (section 6): off, propose (recorded for a person, not sent) or auto (sent).
            "plant": {"mode": plant_mode, "allow": plant_allow, "interval_s": int(env("HERMES_PLANT_INTERVAL_S", "20")),
                      "max_per_hour": int(env("HERMES_PLANT_MAX_PER_HOUR", "20")),
                      "actions_file": f"{env('PILOT_LOGS')}/operator/plant-actions.jsonl"}},
            # A home channel, so Hermes does not open each alarm chat with its "No home channel" notice.
            "home_channel": {"platform": "alarms", "chat_id": "operator-reports", "name": "Operator reports"}}
    if platforms:
        config["platforms"] = platforms
    write(home / "config.yaml", "# Written by pilot-kit phases/58-hermes.sh (hermes/render.py). Edit the kit and rerun.\n"
          + json.dumps(config, indent=2) + "\n", 0o600)
    write(home / "SOUL.md", (kit / "hermes" / "SOUL.md").read_text())
    write(home / ".no-bundled-skills", "pilot-kit: only Hermes' essential skill\n")

    level = lambda on: "allow" if on else "deny"
    # Relaxed when the sandbox is on (2026-12-16): the terminal and file writes run inside the operator's
    # container, which sees no host directory but the read-only mounts. Without the sandbox: read only.
    tools = {"read_file": "allow", "search_files": "allow", "web_search": level(web), "web_extract": level(web),
             "write_file": level(sandbox), "patch": level(sandbox), "terminal": level(sandbox),
             "process_manage": level(sandbox), "todo_list": level(sandbox),
             "delegate_task": "deny", "skill_manage": "ask",
             "clarify": "allow", "skills_list": "allow", "skill_view": "allow", "session_search": "allow",
             "tool_search": "allow", "tool_describe": "allow", "tool_call": "allow"}
    if alarms_on:
        # plant_command is an OT write: allowed by the site's mode and allow list (ot_write below, and the
        # plugin's own guard: rate limit, a device that exists, a reason, the record).
        tools.update({"plant_state": "allow", "plant_say": "allow", "plant_command": level(plant_mode != "off")})
    policy = {
        "profile": "pilot-operator", "posture": "sandboxed" if sandbox else "read-only", "tools": dict(sorted(tools.items())),
        "mcp": ({"essen_ops": "allow"} if ops_mcp else {}), "mcp_tools": {},
        "ot_write": ({"plant_command": {"mode": plant_mode, "allow": plant_allow}} if alarms_on else {}),
        "terminal_deny": TERMINAL_DENY, "remote_commands": ["ssh", "scp", "sftp", "rsync"], "remote_policy": "deny",
        "secret_paths": [f"{pilot_home}/api_key", f"{pilot_home}/env.sh", f"{pilot_home}/vllm.env",
                         f"{pilot_home}/searxng-secret.env", f"{pilot_home}/obsidian_token", f"{home}/.env",
                         f"{home}/auth.json", f"{home}/api_key", f"{home}/mqtt_alarms", "~/.ssh", "~/.dsh/.credentials.yaml",
                         "~/.local/share/opencode/auth.json", "~/.docker/config.json"],
        "secret_path_res": SECRET_PATH_RES, "secret_allow_res": SECRET_ALLOW_RES, "env_dump_res": ENV_DUMP_RES,
        "protected_paths": [str(home), "~/pilot-kit", "~/.config/systemd/user", "~/.local/share/pilot-hermes",
                            "~/.config/opencode", "~/.dsh"],
        # A session that read outside content needs approval to send a message. The terminal is not a
        # sink here when it runs in the sandbox: what it can reach is the container and the network.
        "taint": {"sources": ["web_*", "read_file", "search_files", "mcp__*"],
                  "sinks": ["send_message"] + ([] if sandbox else ["terminal", "process_manage"])},
    }
    copy_dir(kit / "hermes" / "plugins" / "pilot-policy", home / "plugins" / "pilot-policy")
    if alarms_on:
        copy_dir(kit / "hermes" / "plugins" / "pilot-alarms", home / "plugins" / "pilot-alarms")
        if ranges_src:
            rp = Path(ranges_src).expanduser()
            rp = rp if rp.is_absolute() else kit / rp
            if not rp.is_file():
                sys.exit(f"hermes/render.py: HERMES_PLANT_RANGES {ranges_src} is not a file")
            json.loads(rp.read_text())
            shutil.copyfile(rp, home / "plugins" / "pilot-alarms" / "ranges.json")
    elif (home / "plugins" / "pilot-alarms").exists():
        shutil.rmtree(home / "plugins" / "pilot-alarms")
    write(home / "plugins" / "pilot-policy" / "policy.json", json.dumps(policy, indent=2) + "\n")
    if web:
        copy_dir(kit / "hermes" / "plugins" / "pilot-web", home / "plugins" / "pilot-web")
        write(home / "plugins" / "pilot-web" / "config.json", json.dumps({
            "_source": "pilot-kit phases/58-hermes.sh from config.env; rerun the phase, do not edit",
            "searxng_url": f"http://127.0.0.1:{env('SEARCH_PORT')}",
            "reader_url": f"http://127.0.0.1:{env('SEARCH_MCP_PORT')}/mcp", "reader_tool": "web_url_read"}, indent=2) + "\n")
    elif (home / "plugins" / "pilot-web").exists():
        shutil.rmtree(home / "plugins" / "pilot-web")

    for name in ("pilot-health.py", "pilot-report.py"):
        write(home / "scripts" / name, (kit / "hermes" / "scripts" / name).read_text(), 0o755)
    dsh_unit = "pilot-dsh.service" if (Path.home() / ".config/systemd/user/pilot-dsh.service").exists() else ""
    write(home / "scripts" / "pilot-ops.json", json.dumps({
        "llm_url": f"http://127.0.0.1:{env('LLM_PORT')}", "served_name": model, "container": env("CONTAINER"),
        "auth": "key" if auth else "none", "key_file": f"{pilot_home}/api_key",
        "search": {"enabled": env("SEARCH_ENABLED", "0") == "1", "searxng": f"http://127.0.0.1:{env('SEARCH_PORT')}",
                   "mcp": f"http://127.0.0.1:{env('SEARCH_MCP_PORT')}/mcp"},
        "dsh_unit": dsh_unit, "memguard_log": f"{pilot_home}/memguard.log",
        "state_dir": f"{env('PILOT_LOGS')}/operator",
        "mem_warn_gib": 8, "mem_crit_gib": 5, "disk_warn_pct": 85, "disk_crit_pct": 95}, indent=2) + "\n")
    print(f"toolsets {', '.join(toolsets)}; plugins {', '.join(plugins)}; web {'on' if web else 'off'}; "
          f"sandbox {'docker' if sandbox else 'off'}; alarms {'on' if alarms_on else 'off'}"
          f"{f'; sim chat {sim_prefix}; plant commands {plant_mode}' if alarms_on else ''}"
          f"{'; essen-ops MCP' if ops_mcp else ''}; effort {env('HERMES_EFFORT')}; "
          f"delivery {'ntfy' if 'ntfy' in (config.get('platforms') or {}) else 'local'}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
