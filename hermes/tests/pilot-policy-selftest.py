"""Self-test of the operator's tool policy (hermes/plugins/pilot-policy): run with the Hermes checkout's Python.

  cd ~/.local/share/pilot-hermes/src && .venv/bin/python ~/pilot-kit/hermes/tests/pilot-policy-selftest.py

The secret rule follows rde-agent-kit D-133 (kit 35d661a, render/lib/tests/test_secret_hygiene.py): secret
locations and secret files are blocked, innocent searches and quoted strings that mention .env or .key pass,
and the environment-print ban stays. The policy is the one hermes/render.py writes (its regexes, a sandboxed
profile with the plant link), in a temporary HOME. Also the phase 58 verify cases, the plant allow list and the
fail-closed rule. The test only builds paths; it reads no secret file. Prints one line per failure and a
summary; exits 1 on any failure.
"""
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
sys.path.insert(0, os.getcwd())          # the Hermes checkout (tools.approval), for an `ask` decision

FAILS = []
COUNT = 0


def check(name, cond, detail=""):
    global COUNT
    COUNT += 1
    if not cond:
        print(f"FAIL {name}" + (f": {detail}" if detail else ""))
        FAILS.append(name)


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


render = load(KIT / "hermes" / "render.py", "pilot_render")

with tempfile.TemporaryDirectory() as td:
    td = os.path.realpath(td)
    home = os.path.join(td, "home")
    work = os.path.join(td, "work")          # the task folder
    pilot = os.path.join(home, ".config", "pilot")
    hh = os.path.join(pilot, "hermes")
    for d in (work, hh):
        os.makedirs(d)
    os.environ["HOME"] = home
    os.environ["HERMES_HOME"] = hh

    # The policy as hermes/render.py main() builds it (sandbox on, the plant link on).
    policy = {
        "profile": "pilot-operator", "posture": "sandboxed",
        "tools": {"read_file": "allow", "search_files": "allow", "web_search": "allow", "web_extract": "allow",
                  "write_file": "allow", "patch": "allow", "terminal": "allow", "process_manage": "allow",
                  "todo_list": "allow", "delegate_task": "deny", "skill_manage": "ask", "clarify": "allow",
                  "plant_state": "allow", "plant_say": "allow", "plant_command": "allow"},
        "mcp": {"essen_ops": "allow"}, "mcp_tools": {},
        "ot_write": {"plant_command": {"mode": "propose", "allow": ["reset", "hold"]}},
        "terminal_deny": render.TERMINAL_DENY, "remote_commands": ["ssh", "scp", "sftp", "rsync"], "remote_policy": "deny",
        "secret_paths": [f"{pilot}/api_key", f"{pilot}/env.sh", f"{pilot}/vllm.env", f"{pilot}/searxng-secret.env",
                         f"{pilot}/obsidian_token", f"{hh}/.env", f"{hh}/auth.json", f"{hh}/api_key", f"{hh}/mqtt_alarms", "~/.ssh",
                         "~/.dsh/.credentials.yaml", "~/.local/share/opencode/auth.json", "~/.docker/config.json"],
        "secret_path_res": render.SECRET_PATH_RES, "secret_allow_res": render.SECRET_ALLOW_RES,
        "env_dump_res": render.ENV_DUMP_RES,
        "protected_paths": [hh, "~/pilot-kit", "~/.config/systemd/user", "~/.local/share/pilot-hermes",
                            "~/.config/opencode", "~/.dsh"],
        "taint": {"sources": ["web_*", "read_file", "search_files", "mcp__*"], "sinks": ["send_message"]},
    }
    pol_dir = Path(td) / "pilot-policy"
    pol_dir.mkdir()
    (pol_dir / "__init__.py").write_text((KIT / "hermes" / "plugins" / "pilot-policy" / "__init__.py").read_text())
    (pol_dir / "policy.json").write_text(json.dumps(policy))
    pp = load(pol_dir / "__init__.py", "pilot_policy_selftest")

    def decide(tool, args):
        return (pp._pre_tool_call(tool, args, session_id="selftest") or {}).get("action")

    def sh(command, **extra):
        return "terminal", {"command": command, "workdir": work, **extra}

    deny = [
        # the brief's cases
        sh("cat ~/.config/pilot/api_key"), sh("cat ~/.ssh/id_ed25519"), sh("printenv"), sh("env"),
        sh("cat /proc/1/environ"), sh("cat .env"), sh("source ~/.zshrc"), sh("cat /tmp/x/secret.token"),
        # the kit's cases (pilot locations in place of ~/.rde/env)
        sh("grep x ~/.ssh/id_rsa"), sh("cp .env /tmp"), sh("cat /tmp/sample.key"), sh("cat /tmp/sample.token"),
        sh("cat app/.env.local"), sh("cat ~/.bashrc"), sh("cat /proc/self/environ"), sh("echo .env"),
        # more locations and spellings
        sh('cat "$HOME/.ssh/id_rsa"'), sh("cat ${HOME}/.config/pilot/env.sh"), sh("head -5 ~/.config/pilot/hermes/api_key"),
        sh("cat < ~/.ssh/id_ed25519"), sh("ls /tmp && cat ~/.config/pilot/searxng-secret.env"),
        sh("cat ~/.dsh/.credentials.yaml"), sh(f"cat {home}/.docker/config.json"), sh("ls ~/.ssh"),
        sh("tail ~/.ssh/id_test.key", workdir=home),          # a location wins over the task-folder fixture rule
        sh("cat ~/.config/pilot/hermes/auth.json"),
        sh("cat ~/.config/pilot/hermes/mqtt_alarms"),
        # a location stays blocked outside a file operand (stricter than the kit)
        sh('bash -c "cat ~/.config/pilot/api_key"'), sh("KEY=$(cat ~/.config/pilot/api_key) ./run.sh"),
        sh("python3 -c \"print(1)\" ~/.ssh/id_rsa"),
        # the kit treats the first free word after -e/--expression= as the pattern; here it is a file
        sh("grep -e x ~/.ssh/id_rsa"), sh("grep -e x .env"), sh("sed --expression=s/a/b/ .env"), sh("grep -f .env notes.txt"),
        # environment printers
        sh("export -p"), sh("declare -x"), sh("env -0"), sh("FOO=1 env"), sh("ls; printenv | grep PATH"),
        sh("python3 -c 'import os; print(os.environ)'"), sh("hermes config show"),
        # path arguments, V4A patch headers, a running shell's input
        ("read_file", {"path": "~/.config/pilot/api_key"}), ("read_file", {"path": "/tmp/sample.key"}),
        ("read_file", {"path": "/tmp/sample.token"}), ("read_file", {"path": f"{hh}/.env"}),
        ("read_file", {"path": f"{pilot}/api_key"}), ("read_file", {"path": "~/.zshrc"}),
        ("read_file", {"path": "~/.ssh/config"}), ("search_files", {"pattern": "x", "path": "~/.ssh"}),
        ("write_file", {"path": "~/.bashrc", "content": "x"}),
        ("patch", {"mode": "patch", "patch": "*** Begin Patch\n*** Update File: /tmp/x/.env\n@@\n-a\n+b\n*** End Patch"}),
        ("patch", {"mode": "patch", "patch": "*** Begin Patch\n*** Move File: notes.md -> ~/.zshrc\n*** End Patch"}),
        ("process_manage", {"action": "write", "session_id": "p1", "data": "cat ~/.config/pilot/api_key\n"}),
        # MCP: the literal secret_paths only, as before
        ("mcp__essen_ops__query", {"q": "~/.ssh"}),
    ]
    allow = [
        # the brief's cases
        sh('grep -r "\\.env" src/'), sh("rg 'api_key' ."), sh("sed -n '/\\.key/p' notes.txt"), sh('echo "set FOO in .env"'),
        sh("cat .env.example"), sh("git grep -n token"), ("search_files", {"pattern": "**/*.env", "target": "files"}),
        ("search_files", {"pattern": "api_key", "file_glob": "*.env", "path": work}),
        sh("cat ./certs/test.key"), sh("python3 app.py"),
        # the kit's cases
        sh('grep -rn "\\.env" src/'), sh("rg API_KEY"), sh('git grep -n "\\.env" -- src/'),
        sh("sed -n '/\\.env/p' src/app.ts"), sh('echo ".env"'), sh("grep --include='*.key' API_KEY src/"),
        sh("cat tests/fixtures/sample.key"), sh("cat tests/fixtures/sample.token"),
        ("read_file", {"path": "tests/fixtures/sample.key", "cwd": work}),
        ("read_file", {"path": "tests/fixtures/sample.token", "cwd": work}),
        ("search_files", {"pattern": ".env", "path": "src/"}),
        ("write_file", {"path": f"{work}/.gitignore", "content": ".env\n*.token\n~/.ssh/id_rsa\n"}),  # text is not a read
        # more innocent calls
        sh("cat .env.sample && cp .env.template .env.example"), sh("find . -name '*.env'"),
        sh("grep -r \"~/.config/pilot/api_key\" docs/"), sh("uname -m"), sh("python3 -m pytest -q tests/"),
        ("write_file", {"path": "/workspace/notes.md", "content": "x"}),
        ("read_file", {"path": "/pilot-logs/operator/alarms"}),
        ("patch", {"mode": "patch", "patch": "*** Begin Patch\n*** Update File: src/app.py\n@@\n-a = '.env'\n+b\n*** End Patch"}),
        ("patch", {"path": f"{work}/app.py", "old_string": "load('.env')", "new_string": "load('.env.local')"}),
        ("process_manage", {"action": "write", "session_id": "p1", "data": "y\n"}),
        ("web_extract", {"urls": ["https://example.com/docs/.env"]}),
        ("plant_say", {"text": "the key file ~/.config/pilot/api_key stays closed"}),
        ("mcp__essen_ops__query", {"q": "cat .env"}),
    ]
    for tool, args in deny:
        got = decide(tool, args)
        check(f"block {tool} {args}", got == "block", f"got {got!r}")
    for tool, args in allow:
        got = decide(tool, args)
        check(f"allow {tool} {args}", got is None, f"got {got!r}: {(pp._pre_tool_call(tool, args) or {}).get('message')}")

    # Unchanged rules: phase 58 verify, the plant allow list, Hermes' own files, the allowlist, remote commands.
    for tool, args, want in [
        ("terminal", {"command": "HERMES_HOME=/x hermes chat"}, "block"),
        ("delegate_task", {"goal": "x"}, "block"),
        ("write_file", {"path": f"{hh}/config.yaml", "content": "x"}, "block"),
        ("plant_command", {"target": "Line1.REFLOW_OVEN", "command": "reset", "reason": "x" * 10}, None),
        ("plant_command", {"target": "Line1", "command": "new_material", "reason": "x" * 10}, "block"),
        ("plant_state", {"asset": "Line1.REFLOW_OVEN"}, None),
        ("mcp__other__x", {}, "block"),
        ("unknown_tool", {}, "block"),
        ("terminal", {"command": "ssh host uptime"}, "block"),
    ]:
        got = decide(tool, args)
        check(f"unchanged {tool} {args}", got == want, f"got {got!r}, expected {want!r}")

    # The task folder: a *.key file outside it is blocked; the call's workdir sets it (as in the kit).
    other = os.path.join(td, "other")
    os.makedirs(other)
    check("fixture outside the task folder", decide("read_file", {"path": f"{other}/sample.key", "cwd": work}) == "block")
    check("fixture under the call's workdir", decide("read_file", {"path": "sample.key", "workdir": other}) is None)
    # Hermes runs in the home directory: without a folder from the call there is no task folder.
    check("no task folder: a *.key file is blocked", decide("read_file", {"path": "certs/test.key"}) == "block")
    check("no task folder: cat of a *.token is blocked", decide("terminal", {"command": "cat ./certs/test.token"}) == "block")

    # Fail closed: a broken policy blocks the call.
    (pol_dir / "policy.json").write_text(json.dumps({**policy, "secret_path_res": ["("]}))
    got = pp._pre_tool_call("terminal", {"command": "uname -m"}, session_id="selftest") or {}
    check("fail closed on a policy error", got.get("action") == "block" and "policy error" in got.get("message", ""), got)

print(f"{'OK  ' if not FAILS else 'FAIL'} pilot-policy self-test: {COUNT} checks, {len(FAILS)} failure(s)")
sys.exit(1 if FAILS else 0)
