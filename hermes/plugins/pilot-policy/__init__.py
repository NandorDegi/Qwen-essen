"""pilot-policy: the operator's tool policy for Hermes on the pilot Spark, enforced in pre_tool_call.

Ported by hand from rde-agent-kit (render/targets/hermes_policy, the rde-policy plugin) on 2026-12-16.
The rules are in policy.json beside this file; phases/58-hermes.sh writes it. In order:

  * Any error inside this hook BLOCKS the call. Hermes isolates hook exceptions and would otherwise
    run the tool unchecked; a timeout already fails closed.
  * A tool not named in the policy is blocked (allowlist).
  * A secret file or secret location is blocked for every tool. Since 2026-12-22 this follows
    rde-agent-kit D-133 (kit 35d661a, secret_policy.py Checker.check_args): only a real path is
    checked. That is a path argument (not the search arguments pattern, include, glob, file_glob), a
    file named in a V4A patch, and a file operand of a terminal command. Not the pattern of grep, rg,
    ag or git grep, not the script of sed, and not a quoted string given to a command that takes no
    file. A location (the literal secret_paths, and the regexes for rc files, ~/.ssh keys and
    /proc/*/environ) is blocked anywhere, and in every word of a command except a search pattern or
    a sed script. A file name (*.token, *.key, .env) is blocked, but a *.key or *.token file inside
    the task folder (the call's workdir or cwd; without one there is none) is a fixture, and
    .env.example, .env.sample, .env.template are templates. An MCP
    argument is checked against the literal secret_paths only. A terminal command that prints the
    environment is blocked. Arguments that touch a protected path (Hermes' own config, plugins, the
    kit, the user units) are blocked for every tool that can write or execute.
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


# ── Secret paths (rde-agent-kit D-133, kit 35d661a: render/lib/secret_policy.py) ──────────────────
# The arguments that name a file or run a command (kit PATH_KEYS, COMMAND_KEYS). A search argument is
# a regex or a glob, not a file. Other text (write_file content, a message, a reason) is not checked.
_PATH_KEYS = {"path", "file_path", "filePath", "filename", "file", "paths", "files", "notebook_path",
              "directory", "dir", "cwd", "workdir", "pattern", "include", "glob", "target_path", "source", "src"}
_SEARCH_KEYS = {"pattern", "include", "glob", "file_glob"}
_COMMAND_KEYS = ("command", "cmd", "script", "code")
_TEMPLATES = {".env.example", ".env.sample", ".env.template"}
# A secret_path_res regex that matches one of these bare names is a file-name pattern (the kit's
# GENERIC_SECRET_GLOBS); every other one is a location (rc files, ~/.ssh keys, /proc/*/environ).
_NAME_SAMPLES = ("x.token", "x.key", ".env", ".env.local", "x.env")
_FILE_COMMANDS = {
    "cat", "head", "tail", "less", "more", "source", ".", "ls", "cp", "mv", "rm", "tar",
    "gzip", "gunzip", "zip", "unzip", "chmod", "chown", "ln", "readlink", "realpath", "stat",
    "file", "wc", "diff", "patch",
}
_SEARCH_OPTION_ARGS = {
    "-e", "--regexp", "-f", "--file", "-m", "--max-count", "-A", "--after-context",
    "-B", "--before-context", "-C", "--context", "--include", "--exclude", "--exclude-dir",
    "--glob", "-g", "--ignore-file", "--max-columns", "--max-depth", "--max-filesize",
}
_URL = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_HOME_WORD = re.compile(r"(?<![\w/~$])(?:~|\$HOME|\$\{HOME\})(?=/)")
_V4A_FILE = re.compile(r"^\*\*\* (?:Add|Update|Delete|Move) File:\s*(.+?)\s*$|^\*\*\* Move to:\s*(.+?)\s*$", re.M)


def _lex_command(command: str):
    """Shell words as (raw, unquoted text, was quoted, operator), split at separators (kit _lex_command)."""
    segments = [[]]
    raw, text = [], []
    quote = None
    escaped = quoted = has = False

    def end_token():
        nonlocal raw, text, quoted, has
        if has:
            segments[-1].append(("".join(raw), "".join(text), quoted, False))
        raw, text = [], []
        quoted = has = False

    for ch in command:
        if escaped:
            raw.append(ch)
            text.append(ch)
            escaped = False
            has = True
            continue
        if ch == "\\" and quote != "'":
            raw.append(ch)
            escaped = has = True
            continue
        if quote is not None:
            raw.append(ch)
            if ch == quote:
                quote = None
            else:
                text.append(ch)
            has = True
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            raw.append(ch)
            quoted = has = True
            continue
        if ch in ";|&\n":
            end_token()
            if segments[-1]:
                segments.append([])
            continue
        if ch.isspace():
            end_token()
            continue
        if ch in "<>":
            end_token()
            segments[-1].append((ch, ch, False, True))
            continue
        raw.append(ch)
        text.append(ch)
        has = True
    end_token()
    return [segment for segment in segments if segment]


def _command_index(words) -> int | None:
    for i, token in enumerate(words):
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", token[1]):
            return i
    return None


def _option_value(token):
    raw, text, quoted, op = token
    return raw, text.split("=", 1)[1], quoted, op


def _command_operands(words, index: int):
    """(file operands, check quoted operands, indexes of the search pattern or sed script) of a segment.

    The kit's _command_operands; in addition, -e and -f give grep its pattern (so the first free word is
    then a file), and the --file=X and --expression=X forms count."""
    cmd = os.path.basename(words[index][1])
    is_git_grep = cmd == "git" and index + 1 < len(words) and words[index + 1][1] == "grep"
    out, script = [], set()
    if cmd in {"grep", "rg", "ag"} or is_git_grep:
        i = index + (2 if is_git_grep else 1)
        pattern = False
        while i < len(words):
            text = words[i][1]
            if text == "--":
                i += 1
                if not pattern and i < len(words):
                    script.add(i)
                    i += 1
                    pattern = True
                continue
            if text.startswith("-") and text != "-":
                name = text.split("=", 1)[0]
                is_file = name in {"-f", "--file"}
                if is_file or name in {"-e", "--regexp"}:
                    pattern = True
                if "=" in text:
                    if is_file:
                        out.append(_option_value(words[i]))
                    elif name in {"-e", "--regexp"}:
                        script.add(i)
                    i += 1
                elif name in _SEARCH_OPTION_ARGS and i + 1 < len(words):
                    if is_file:
                        out.append(words[i + 1])
                    else:
                        script.add(i + 1)
                    i += 2
                else:
                    i += 1
                continue
            if not pattern:
                pattern = True       # the regex or literal is not a path
                script.add(i)
                i += 1
                continue
            out.append(words[i])
            i += 1
        return out, True, script
    if cmd == "sed":
        i = index + 1
        have_script = False
        while i < len(words):
            text = words[i][1]
            name = text.split("=", 1)[0]
            if name in {"-e", "--expression"}:
                have_script = True
                if "=" in text:
                    script.add(i)
                    i += 1
                elif i + 1 < len(words):
                    script.add(i + 1)
                    i += 2
                else:
                    i += 1
                continue
            if name in {"-f", "--file"}:
                have_script = True   # the script file is a path, not a pattern
                if "=" in text:
                    out.append(_option_value(words[i]))
                    i += 1
                elif i + 1 < len(words):
                    out.append(words[i + 1])
                    i += 2
                else:
                    i += 1
                continue
            if text.startswith("-") and text != "-":
                i += 1
                continue
            if not have_script:
                have_script = True   # sed's /x/ or s/// script is not a path
                script.add(i)
                i += 1
                continue
            out.append(words[i])
            i += 1
        return out, True, script
    for word in words[index + 1:]:
        text = word[1]
        if text == "--" or (text.startswith("-") and text != "-"):
            continue
        out.append(word)
    return out, cmd in _FILE_COMMANDS, script


class _Secrets:
    """The secret checks of one policy: literal secret_paths and the secret_path_res regexes."""

    def __init__(self, policy: dict, args: dict):
        self.literals = [p for p in _expand(policy.get("secret_paths", [])) if p]
        self.real_literals = [os.path.realpath(p) for p in self.literals if p.startswith("/")]
        self.allow = [re.compile(r) for r in policy.get("secret_allow_res", [])]
        self.res = []
        for r in policy.get("secret_path_res", []):
            rx = re.compile(r)
            self.res.append((rx, any(rx.search(s) for s in _NAME_SAMPLES)))
        self.home = os.path.expanduser("~")
        self.cwd = next((args[k] for k in ("cwd", "workdir", "dir") if isinstance(args.get(k), str) and args[k]), None)
        root = next((args[k] for k in ("task_root", "taskFolder") if isinstance(args.get(k), str) and args[k]), None)
        root = root or self.cwd or policy.get("task_root")
        # The kit falls back to the process's directory. Hermes runs in the home directory (the unit's
        # WorkingDirectory=%h), so without a folder from the call or the policy there is no task folder:
        # every *.key and *.token file stays blocked, as before D-133.
        self.task_root = os.path.realpath(root) if isinstance(root, str) and root else None
        self.base = os.path.realpath(self.cwd) if self.cwd else (self.task_root or os.getcwd())

    def _regex(self, text: str, locations_only: bool = False):
        """(pattern, is a file-name pattern) of the first secret regex that `text` matches, or None."""
        for rx, is_name in self.res:
            if locations_only and is_name:
                continue
            for m in rx.finditer(text):
                if not any(a.search(m.group(0)) for a in self.allow):
                    return rx.pattern, is_name
        return None

    def location(self, text: str) -> str | None:
        """A secret location named anywhere in `text` (a command word, a path)."""
        expanded = _HOME_WORD.sub(lambda _m: self.home, text)   # ~/x, $HOME/x, ${HOME}/x in any word
        for p in self.literals:
            if p in text or p in expanded:
                return p
        hit = self._regex(text, locations_only=True)
        return hit[0] if hit else None

    def _resolve(self, value: str) -> str:
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"`":
            value = value[1:-1]
        value = value.replace("\\ ", " ")
        if value == "~" or value.startswith("~/"):
            value = self.home + value[1:]
        else:
            for prefix in ("${HOME}", "$HOME"):
                if value == prefix:
                    value = self.home
                    break
                if value.startswith(prefix + "/"):
                    value = self.home + value[len(prefix):]
                    break
        if not os.path.isabs(value):
            value = os.path.join(self.base, value)
        return os.path.realpath(os.path.abspath(value))

    def _inside_task(self, resolved: str) -> bool:
        if not self.task_root:
            return False
        try:
            return os.path.commonpath((self.task_root, resolved)) == self.task_root
        except ValueError:
            return False

    def path(self, text) -> str | None:
        """One path argument or file operand (kit check_path): a template passes; a location is blocked
        anywhere; a *.key or *.token file inside the task folder passes; another secret file name is blocked."""
        if not isinstance(text, str) or not text.strip():
            return None
        value = text.strip()
        if _URL.match(value):
            if not value.lower().startswith("file://"):
                return None          # a remote URL is not a file on this host
            value = value[len("file://"):]
        resolved = self._resolve(value)
        name = os.path.basename(resolved.rstrip(os.sep))
        if name in _TEMPLATES:
            return None
        hit = self.location(value) or self.location(resolved)
        if hit:
            return hit
        for lit in self.real_literals:
            if resolved == lit or resolved.startswith(lit.rstrip(os.sep) + os.sep):
                return lit
        hits = [h for h in (self._regex(value), self._regex(resolved)) if h]
        if name.endswith((".key", ".token")) and self._inside_task(resolved):
            return None              # a test fixture in the task folder
        if hits:
            return hits[0][0]
        if name == ".env" or name.startswith(".env.") or name.endswith((".env", ".key", ".token")):
            return "secret file name"
        return None

    def command(self, command: str) -> str | None:
        for segment in _lex_command(command):
            words = [token for token in segment if not token[3]]
            index = _command_index(words)
            script = set()
            if index is not None:
                operands, check_quoted, script = _command_operands(words, index)
                for _raw, text, quoted, _op in operands:
                    if quoted and not check_quoted:
                        continue     # text, not a file (echo ".env")
                    hit = self.path(text)
                    if hit:
                        return hit
            # A location stays blocked in every other word too (bash -c "cat ~/.ssh/id_rsa"), but not
            # in a search pattern or a sed script.
            for i, (_raw, text, _quoted, _op) in enumerate(words):
                if i not in script:
                    hit = self.location(text)
                    if hit:
                        return hit
        return None


def _secret_hit(policy: dict, tool_name: str, args: dict) -> str | None:
    """The secret path or location that a call of a host tool touches, or None (kit check_args)."""
    s = _Secrets(policy, args)

    def walk(value):
        if isinstance(value, (list, tuple)):
            for item in value:
                hit = walk(item)
                if hit:
                    return hit
            return None
        if not isinstance(value, dict):
            return None
        for key, item in value.items():
            # process_manage write/submit sends `data` to a running process, which can be a shell.
            if key in _COMMAND_KEYS or (key == "data" and tool_name == "process_manage"):
                for command in _strings(item):
                    hit = s.command(command)
                    if hit:
                        return hit
            elif key == "patch" and isinstance(item, str):
                for m in _V4A_FILE.finditer(item):   # the patch tool's V4A mode names its files in headers
                    for target in (m.group(1) or m.group(2) or "").split(" -> "):
                        hit = s.path(target)
                        if hit:
                            return hit
            elif key in _PATH_KEYS and key not in _SEARCH_KEYS:
                if isinstance(item, str):
                    hit = s.path(item)
                elif isinstance(item, (list, tuple)):
                    hit = None
                    for entry in item:
                        hit = s.path(entry) if isinstance(entry, str) else walk(entry)
                        if hit:
                            break
                else:
                    hit = walk(item)
                if hit:
                    return hit
            elif isinstance(item, (dict, list, tuple)):
                hit = walk(item)
                if hit:
                    return hit
        return None

    return walk(args)


def _env_dump(policy: dict, command: str) -> str | None:
    for segment in [command, *_SEGMENT_SPLIT.split(command)]:
        for r in policy.get("env_dump_res", []):
            if re.search(r, segment):
                return r
    return None


def _decide(policy: dict, tool_name: str, args: dict, session: str = ""):
    # The path checks are for the host's own tools; an MCP argument (a tag path, a topic) is not a file
    # here, so it is matched against the literal secret_paths only.
    if tool_name.startswith("mcp__"):
        hit = _touches(args, _expand(policy.get("secret_paths", [])))
    else:
        hit = _secret_hit(policy, tool_name, args)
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
