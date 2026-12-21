"""pilot-policy: the operator's tool policy for Hermes on the pilot Spark, enforced in pre_tool_call.

Ported by hand from rde-agent-kit (render/targets/hermes_policy, the rde-policy plugin) on 2026-12-16.
The rules are in policy.json beside this file; phases/58-hermes.sh writes it. In order:

  * Any error inside this hook BLOCKS the call. Hermes isolates hook exceptions and would otherwise
    run the tool unchecked; a timeout already fails closed.
  * A tool not named in the policy is blocked (allowlist).
  * Arguments that touch a secret path are blocked for every tool (the literal secret_paths and the
    secret regexes: rc files, *.token, *.key, .env); a terminal command that prints the environment
    is blocked; arguments that touch a protected path (Hermes' own config, plugins, the kit, the user
    units) are blocked for every tool that can write or execute.
  * The stores behind Hermes' own approval gates (pending/, skills/, memories/) and its config are
    protected under the live HERMES_HOME too, and a file tool's path is resolved first (relative,
    `..`, symlink).
  * Terminal commands are checked segment by segment against the deny globs; remote commands (ssh,
    scp, ...) take the remote policy.
  * Policy `deny` blocks; `ask` requires approval, which no headless run has, so it blocks there.
  * Taint: a tool in taint.sources (web, files, every MCP result) marks its session. In a marked
    session a tool in taint.sinks (the shell, send_message) needs at least approval, with the reason
    in the message. An instruction hidden in content cannot run a sink alone.
  * OT writes (policy.json ot_write, e.g. plant_command): a command outside the site's allow list is
    blocked here too, before the plugin's own guard. Taint does not gate them: every alarm
    investigation reads outside content; the allow list holds only reversible commands, and a real
    plant runs them in propose mode (nothing is sent).
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
from pathlib import Path

_POLICY_FILE = Path(__file__).with_name("policy.json")
_SEGMENT_SPLIT = re.compile(r"&&|\|\||;|\n|\|")
_WRITE_TOOLS = {"write_file", "patch", "terminal", "process_manage", "skill_manage"}


def _load() -> dict:
    return json.loads(_POLICY_FILE.read_text())


# session key -> (source tool, time). In memory: a restart clears it, so a session that was
# marked before a restart starts unmarked. Bounded, oldest first out.
_TAINT: dict[str, tuple[str, float]] = {}
_TAINT_MAX = 5000


def _session_key(kwargs: dict) -> str:
    return str(kwargs.get("session_id") or kwargs.get("task_id") or "")


def _matches(name: str, patterns) -> bool:
    return any(fnmatch.fnmatchcase(name, p) for p in patterns or [])


def _mark(policy: dict, tool_name: str, key: str) -> None:
    taint = policy.get("taint") or {}
    if key in _TAINT or not _matches(tool_name, taint.get("sources")):
        return
    if len(_TAINT) >= _TAINT_MAX:
        _TAINT.pop(next(iter(_TAINT)))
    import time
    _TAINT[key] = (tool_name, time.time())


def _post_tool_call(tool_name: str = "", args: dict | None = None, result=None, **kwargs):
    """Observer: mark the session when a source tool returned (never raises, never blocks)."""
    try:
        _mark(_load(), str(tool_name), _session_key(kwargs))
    except Exception:  # noqa: BLE001 - an observer must not break the turn
        pass


def _expand(paths):
    out = []
    for p in paths:
        e = os.path.expanduser(p)
        out.append(e.rstrip("/"))
        if p.startswith("~"):
            out.append(p.rstrip("/"))
    return out


# Relative to HERMES_HOME (a profile dir, a sandbox), and to ~/.hermes.
_HOME_PROTECTED = ["config.yaml", "SOUL.md", ".env", "auth.json", "plugins", "scripts", "cron",
                   "hooks", "profiles", "skills", "memories", "pending", "state.db"]
_PATH_ARGS = ("path", "file_path", "target_path")


def _home_protected() -> list[str]:
    homes = {os.path.realpath(os.path.expanduser("~/.hermes"))}
    if os.environ.get("HERMES_HOME"):
        homes.add(os.path.realpath(os.environ["HERMES_HOME"]))
    return [os.path.join(h, p) for h in sorted(homes) for p in _HOME_PROTECTED]


def _resolves_under(args: dict, roots) -> str | None:
    for key in _PATH_ARGS:
        v = args.get(key)
        if isinstance(v, str) and v:
            real = os.path.realpath(os.path.expanduser(v))
            for r in roots:
                if real == r or real.startswith(r + os.sep):
                    return r
    return None


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def _touches(args: dict, paths) -> str | None:
    for s in _strings(args):
        for p in paths:
            if p and p in s:
                return p
    return None


def _block(msg: str) -> dict:
    return {"action": "block", "message": f"pilot-policy: {msg}"}


def _pre_llm_call(**kwargs):
    """A live clock on each turn (ported from rde-agent-kit rde-policy, kit 4f24cbe, 2026-12-20).

    Hermes has no clock in its prompt and tells the model to run `date` in a terminal. The hook adds the
    current date and time to the user message of each turn, not to the system prompt, so the prompt
    cache keeps working and no date is frozen into a long session."""
    try:
        from datetime import datetime

        now = datetime.now().astimezone()
        return {"context": f"pilot-policy: current date and time: {now.isoformat(timespec='seconds')}"}
    except Exception:  # noqa: BLE001 - prompt enrichment must not break a turn
        return None


def _secret_regex(policy: dict, args: dict) -> str | None:
    """The secret-path regexes (policy.json secret_path_res): rc files, *.token, *.key, .env."""
    allow = [re.compile(r) for r in policy.get("secret_allow_res", [])]
    for rx in (re.compile(r) for r in policy.get("secret_path_res", [])):
        for s in _strings(args):
            for m in rx.finditer(s):
                if not any(a.search(m.group(0)) for a in allow):
                    return rx.pattern
    return None


def _env_dump(policy: dict, command: str) -> str | None:
    for segment in [command, *_SEGMENT_SPLIT.split(command)]:
        for r in policy.get("env_dump_res", []):
            if re.search(r, segment):
                return r
    return None


def _decide(policy: dict, tool_name: str, args: dict, session: str = ""):
    # The regexes are for the host's own tools; an MCP argument (a tag path, a topic) is not a file here.
    hit = _touches(args, _expand(policy.get("secret_paths", []))) or (
        None if tool_name.startswith("mcp__") else _secret_regex(policy, args))
    if hit:
        return _block(f"{tool_name} touches a secret path ({hit})")
    if tool_name == "terminal":
        dump = _env_dump(policy, str(args.get("command", "")))
        if dump:
            return _block(f"command would print the environment or a resolved config ({dump})")
    if tool_name in _WRITE_TOOLS:
        # skill_manage is the gated way into skills/ (ALWAYS_ASK); its paths are skill-relative.
        home = [] if tool_name == "skill_manage" else _home_protected()
        prot = (_touches(args, _expand(policy.get("protected_paths", [])) + home)
                or _resolves_under(args, home + [os.path.realpath(p) for p in
                                                 _expand(policy.get("protected_paths", [])) if p.startswith("/")]))
        if prot:
            return _block(f"{tool_name} touches a protected path ({prot})")

    if tool_name.startswith("mcp__"):
        server = tool_name[len("mcp__"):].split("__", 1)[0]
        level = policy.get("mcp_tools", {}).get(tool_name) or policy.get("mcp", {}).get(server)
    else:
        level = policy.get("tools", {}).get(tool_name)
    if level is None:
        return _block(f"{tool_name} is not allowed in profile {policy.get('profile')!r}")

    ot = (policy.get("ot_write") or {}).get(tool_name)
    if ot is not None:
        cmd = str(args.get("command", "")).strip().lower()
        if ot.get("mode") == "off":
            return _block(f"{tool_name}: plant commands are off on this site")
        if cmd not in (ot.get("allow") or []):
            return _block(f"{tool_name}: command {cmd!r} is not in this site's allow list "
                          f"({', '.join(ot.get('allow') or [])})")

    if tool_name == "terminal":
        command = str(args.get("command", ""))
        for segment in [command, *_SEGMENT_SPLIT.split(command)]:
            seg = segment.strip()
            for pattern in policy.get("terminal_deny", []):
                if fnmatch.fnmatch(seg, pattern) or fnmatch.fnmatch(command, pattern):
                    return _block(f"command matches denied pattern {pattern!r}")
            first = seg.split()[0] if seg.split() else ""
            if os.path.basename(first) in policy.get("remote_commands", []):
                level = _stricter(level, policy.get("remote_policy", "deny"))

    tainted = ""
    if session in _TAINT and _matches(tool_name, (policy.get("taint") or {}).get("sinks")):
        src = _TAINT[session][0]
        tainted = f" (this session read outside content through {src}: taint rule)"
        level = _stricter(level, "ask")

    if level == "deny":
        return _block(f"{tool_name} is denied in profile {policy.get('profile')!r}")
    if level == "ask":
        # Hermes skips its approval prompt under --yolo, /yolo and approvals.mode: off
        # (tools/approval.py _run_approval_gate). An `ask` tool then gets no human at all, so
        # refuse it instead.
        if _approval_bypassed():
            return _block(f"{tool_name} requires approval{tainted}, and approvals are bypassed (yolo or "
                          "approvals.mode off) in this session. Turn yolo off to use it.")
        # A taint approval has its own rule key: approving it once must not also pre-approve the
        # same tool for untainted use, nor the reverse.
        key = f"pilot-policy:taint:{tool_name}" if tainted else f"pilot-policy:{tool_name}"
        return {"action": "approve", "message": f"pilot-policy: {tool_name} requires approval{tainted}",
                "rule_key": key}
    return None


def _approval_bypassed() -> bool:
    """True when Hermes would approve without asking. Unknown (an API change) counts as True."""
    try:
        from tools import approval, approval_context
        return bool(approval._yolo_active() or approval_context._get_approval_mode() == "off")
    except Exception:
        return True


_ORDER = {"allow": 0, "ask": 1, "deny": 2}


def _stricter(a: str, b: str) -> str:
    return a if _ORDER.get(a, 2) >= _ORDER.get(b, 2) else b


def _pre_tool_call(tool_name: str = "", args: dict | None = None, **kwargs):
    try:
        return _decide(_load(), str(tool_name), dict(args or {}), _session_key(kwargs))
    except Exception as exc:  # fail closed
        return _block(f"policy error ({type(exc).__name__}); call blocked")


def register(ctx):
    ctx.register_hook("pre_tool_call", _pre_tool_call)
    ctx.register_hook("post_tool_call", _post_tool_call)
    ctx.register_hook("pre_llm_call", _pre_llm_call)
