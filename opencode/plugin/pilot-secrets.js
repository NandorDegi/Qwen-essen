// pilot-secrets: secret hygiene for opencode on the pilot Spark (the twin of dsh/plugins/dsh-pilot-secrets).
//   shell.env            empties every secret-named variable for the bash tool and the PTY, so a command
//                        cannot print the model key (opencode reads PILOT_LLM_KEY from its own environment)
//   tool.execute.before  refuses a call that reads a secret file or a secret location, or that would print
//                        the environment or a resolved harness configuration
//   tool.execute.after   replaces the model key, the Hermes API key and common secret shapes in the result
// The refusal follows rde-agent-kit D-133 (kit 35d661a, the dsh-rde-secrets check): a command is split into
// shell words and segments, and only the real file operands of each command are checked; not the pattern of
// grep, rg, ag or git grep, not the script of sed, and not a quoted string given to a command that takes no
// file. A *.key or *.token file inside the task folder (opencode's project directory) is a test fixture; a
// secret location (~/.config/pilot keys, ~/.ssh keys, rc files, dsh and opencode credentials,
// /proc/*/environ) stays refused anywhere, and in every word of a command except a search pattern or a sed
// script. .env.example, .env.sample and .env.template are templates. The search arguments of grep and glob
// (pattern, include, glob) are not paths. The environment-print ban is unchanged.
// A guard against mistakes and injected instructions, not a sandbox. Installed by phases/50-opencode.sh;
// opencode loads every file in ~/.config/opencode/plugin/ at start, and calls EVERY exported function as a
// plugin: export only the plugin itself.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const HOME = os.homedir();
const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const H = `(?:~|\\$HOME|\\$\\{HOME\\}|${esc(HOME)})`;
// Files that hold a secret. A path operand or path argument that matches is refused.
const SECRET_PATHS = [
  [`${H}/\\.config/pilot/(?:api_key|env\\.sh|vllm\\.env|[^\\s'"]*\\.env|[^\\s'"]*_token|[^\\s'"]*_key|hermes/(?:\\.env|auth\\.json|mqtt_[^\\s'"]*))`, "~/.config/pilot secrets"],
  [`${H}/\\.ssh/(?:id_[^\\s'"]*|[^\\s'"]*\\.pem)`, "~/.ssh keys"],
  [`${H}/\\.(?:bashrc|zshrc|zshenv|profile|bash_profile|zprofile|netrc|git-credentials)\\b`, "shell rc and credential files"],
  [`${H}/\\.dsh/\\.(?:credentials\\.yaml|env)\\b`, "dsh credentials"],
  [`${H}/\\.local/share/opencode/(?:mcp-)?auth\\.json`, "opencode credentials"],
  [`${H}/\\.docker/config\\.json`, "docker credentials"],
  [`[^\\s'"]*\\.(?:token|key)(?=$|[\\s'"):;,|&<>])`, "*.token, *.key"],
  [`(?:^|[\\s'"=:/(])\\.env(?:\\.(?!example\\b|sample\\b|template\\b)[A-Za-z0-9_-]+)?(?=$|[\\s'"):;,|&<>])`, ".env files"],
  [`/proc/[^/\\s]+/environ`, "/proc/*/environ"],
].map(([re, why]) => [new RegExp(re), why]);
// The file-name entries of SECRET_PATHS (the kit's GENERIC_SECRET_GLOBS); every other entry is a location.
const SECRET_NAMES = new Set(["*.token, *.key", ".env files", "secret file name"]);
// Commands that print the environment or a resolved harness configuration (it can hold keys).
const ENV_DUMPS = [
  /^\s*(?:\/usr\/bin\/)?(?:env|printenv|set|export|declare|typeset)\s*$/,
  /\bprintenv\b/,
  /^\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*(?:\/usr\/bin\/)?env(?:\s+-[0i]|\s+--null|\s+--ignore-environment)*\s*$/,
  /^\s*export\s+-p\b/, /^\s*(?:declare|typeset)\s+-[a-zA-Z]*[xp]/,
  /\bos\.environ\s*\)/, /\bprocess\.env\s*\)/,
  /\bopencode\s+debug\s+config\b/, /\bdsh\b.*--dump-config\b/, /\bhermes\b.*\bconfig\s+show\b/,
  /\/proc\/[^/\s]+\/environ/,
];
const PATH_KEYS = new Set(["path", "file_path", "filePath", "filename", "file", "paths", "files", "directory",
  "dir", "cwd", "workdir", "pattern", "include", "glob", "target_path", "source", "src", "url"]);
const COMMAND_KEYS = ["command", "cmd", "script", "code"];
// A search argument is a regex or a glob, not a file (D-133): `**/*.env` finds files, it reads none.
const SEARCH_KEYS = new Set(["pattern", "include", "glob"]);
const TEMPLATES = new Set([".env.example", ".env.sample", ".env.template"]);
// Commands whose quoted operands are files too; a quoted word given to any other command is text.
const FILE_COMMANDS = new Set([
  "cat", "head", "tail", "less", "more", "source", ".", "ls", "cp", "mv", "rm", "tar",
  "gzip", "gunzip", "zip", "unzip", "chmod", "chown", "ln", "readlink", "realpath", "stat",
  "file", "wc", "diff", "patch",
]);
// Options of grep, rg, ag and git grep that take the next word as their value.
const SEARCH_OPTION_ARGS = new Set([
  "-e", "--regexp", "-f", "--file", "-m", "--max-count", "-A", "--after-context",
  "-B", "--before-context", "-C", "--context", "--include", "--exclude", "--exclude-dir",
  "--glob", "-g", "--ignore-file", "--max-columns", "--max-depth", "--max-filesize",
]);
const URL_RE = /^[A-Za-z][A-Za-z0-9+.-]*:\/\//;
const SHAPES = [/sk-[A-Za-z0-9]{16,}/g, /ghp_[A-Za-z0-9]{20,}/g, /eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_.-]*/g,
  /\b(?:password|passwd|secret|token|api[_-]?key)\s*[:=]\s*["']?[^\s"'{$]{8,}/gi,
  /:\/\/[A-Za-z0-9._-]{2,}:[^@\s/]{6,}@/g];
const SECRET_NAME = /KEY|TOKEN|SECRET|PASSW|CREDENTIAL|BEARER/i;

// Known secret values, longest first: the key files of the kit and the secret-named variables of
// opencode's own environment. Read once; never logged or returned.
function knownValues() {
  const byValue = new Map();
  const add = (v, n) => { if (typeof v === "string" && v.trim().length >= 8 && !byValue.has(v.trim())) byValue.set(v.trim(), n); };
  for (const [file, name] of [["api_key", "PILOT_LLM_KEY"], ["hermes/api_key", "HERMES_API_KEY"]]) {
    try { add(fs.readFileSync(`${HOME}/.config/pilot/${file}`, "utf8"), name); } catch { /* no such file */ }
  }
  for (const [n, v] of Object.entries(process.env)) if (SECRET_NAME.test(n)) add(v, n);
  return [...byValue.entries()].sort((a, b) => b[0].length - a[0].length);
}

function* strings(x) {
  if (typeof x === "string") yield x;
  else if (Array.isArray(x)) for (const v of x) yield* strings(v);
  else if (x && typeof x === "object") for (const v of Object.values(x)) yield* strings(v);
}

// Shell words {raw, text, quoted, operator}, in segments split at ; | & and newlines (kit lexCommand).
function lexCommand(command) {
  const segments = [[]];
  let raw = "", text = "", quote = null, escaped = false, quoted = false, has = false;
  const endToken = () => {
    if (has) segments[segments.length - 1].push({ raw, text, quoted, operator: false });
    raw = ""; text = ""; quoted = false; has = false;
  };
  for (const ch of command) {
    if (escaped) { raw += ch; text += ch; escaped = false; has = true; continue; }
    if (ch === "\\" && quote !== "'") { raw += ch; escaped = true; has = true; continue; }
    if (quote !== null) {
      raw += ch;
      if (ch === quote) quote = null;
      else text += ch;
      has = true;
      continue;
    }
    if (ch === "'" || ch === '"' || ch === "`") { quote = ch; raw += ch; quoted = true; has = true; continue; }
    if (";|&\n".includes(ch)) {
      endToken();
      if (segments[segments.length - 1].length) segments.push([]);
      continue;
    }
    if (/\s/.test(ch)) { endToken(); continue; }
    if (ch === "<" || ch === ">") {
      endToken();
      segments[segments.length - 1].push({ raw: ch, text: ch, quoted: false, operator: true });
      continue;
    }
    raw += ch; text += ch; has = true;
  }
  endToken();
  return segments.filter((segment) => segment.length);
}

// The first word that is not a VAR=value assignment, or -1.
function commandIndex(words) {
  for (let i = 0; i < words.length; i++) if (!/^[A-Za-z_][A-Za-z0-9_]*=/.test(words[i].text)) return i;
  return -1;
}

const optionValue = (word) => ({ ...word, text: word.text.slice(word.text.indexOf("=") + 1) });

// One segment: its file operands, whether a quoted operand is a file, and the words that are a search
// pattern or a sed script (kit commandOperands; in addition, -e and -f give grep its pattern, so the
// first free word is then a file, and the --file=X and --expression=X forms count).
function commandOperands(words, index) {
  const cmd = path.basename(words[index].text);
  const isGitGrep = cmd === "git" && index + 1 < words.length && words[index + 1].text === "grep";
  const operands = [];
  const script = new Set();
  if (["grep", "rg", "ag"].includes(cmd) || isGitGrep) {
    let i = index + (isGitGrep ? 2 : 1);
    let pattern = false;
    while (i < words.length) {
      const text = words[i].text;
      if (text === "--") {
        i++;
        if (!pattern && i < words.length) { script.add(words[i]); i++; pattern = true; }
        continue;
      }
      if (text.startsWith("-") && text !== "-") {
        const option = text.split("=")[0];
        const isFile = option === "-f" || option === "--file";
        if (isFile || option === "-e" || option === "--regexp") pattern = true;
        if (text.includes("=")) {
          if (isFile) operands.push(optionValue(words[i]));
          else if (option === "-e" || option === "--regexp") script.add(words[i]);
          i++;
        } else if (SEARCH_OPTION_ARGS.has(option) && i + 1 < words.length) {
          if (isFile) operands.push(words[i + 1]);
          else script.add(words[i + 1]);
          i += 2;
        } else i++;
        continue;
      }
      if (!pattern) { script.add(words[i]); pattern = true; i++; continue; } // the regex is not a path
      operands.push(words[i++]);
    }
    return { operands, checkQuoted: true, script };
  }
  if (cmd === "sed") {
    let i = index + 1, haveScript = false;
    while (i < words.length) {
      const text = words[i].text;
      const option = text.split("=")[0];
      if (option === "-e" || option === "--expression") {
        haveScript = true;
        if (text.includes("=")) { script.add(words[i]); i++; }
        else if (i + 1 < words.length) { script.add(words[i + 1]); i += 2; }
        else i++;
        continue;
      }
      if (option === "-f" || option === "--file") {
        haveScript = true;                                          // the script file is a path
        if (text.includes("=")) { operands.push(optionValue(words[i])); i++; }
        else if (i + 1 < words.length) { operands.push(words[i + 1]); i += 2; }
        else i++;
        continue;
      }
      if (text.startsWith("-") && text !== "-") { i++; continue; }
      if (!haveScript) { script.add(words[i]); haveScript = true; i++; continue; } // s/// or /x/p
      operands.push(words[i++]);
    }
    return { operands, checkQuoted: true, script };
  }
  for (const word of words.slice(index + 1)) {
    if (word.text === "--" || (word.text.startsWith("-") && word.text !== "-")) continue;
    operands.push(word);
  }
  return { operands, checkQuoted: FILE_COMMANDS.has(cmd), script };
}

function secretPath(text) {
  for (const [re, why] of SECRET_PATHS) if (re.test(text)) return why;
  return null;
}

function secretLocation(text) {
  for (const [re, why] of SECRET_PATHS) if (!SECRET_NAMES.has(why) && re.test(text)) return why;
  return null;
}

function resolvePath(text, cwd, taskRoot) {
  let value = text.trim();
  if (value.length >= 2 && value[0] === value[value.length - 1] && ["'", '"', "`"].includes(value[0])) value = value.slice(1, -1);
  value = value.replace(/\\ /g, " ");
  if (value === "~" || value.startsWith("~/")) value = HOME + value.slice(1);
  else {
    for (const prefix of ["${HOME}", "$HOME"]) {
      if (value === prefix) { value = HOME; break; }
      if (value.startsWith(prefix + "/")) { value = HOME + value.slice(prefix.length); break; }
    }
  }
  if (!path.isAbsolute(value)) value = path.join(cwd || taskRoot, value);
  value = path.resolve(value);
  try { return fs.realpathSync(value); } catch { return value; }
}

function insideTask(resolved, taskRoot) {
  const relative = path.relative(taskRoot, resolved);
  return relative === "" || (relative !== ".." && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative));
}

// One path operand or path argument (kit checkPath): a template passes; a secret location is refused
// anywhere; a *.key or *.token file inside the task folder passes; any other secret file name is refused.
function checkPath(text, cwd, taskRoot) {
  if (typeof text !== "string" || !text.trim()) return null;
  let value = text.trim();
  if (URL_RE.test(value)) {
    if (!/^file:\/\//i.test(value)) return null;                 // a remote URL is not a file on this host
    value = value.replace(/^file:\/\//i, "");
  }
  const resolved = resolvePath(value, cwd, taskRoot);
  const base = path.basename(resolved.replace(/[\\/]+$/, ""));
  if (TEMPLATES.has(base)) return null;
  const hits = [value, resolved].map(secretPath).filter(Boolean);
  const location = hits.find((why) => !SECRET_NAMES.has(why));
  if (location) return location;
  if ((base.endsWith(".key") || base.endsWith(".token")) && insideTask(resolved, taskRoot)) return null;
  if (hits.length) return hits[0];
  if (base === ".env" || base.startsWith(".env.") || base.endsWith(".env") ||
      base.endsWith(".key") || base.endsWith(".token")) return "secret file name";
  return null;
}

function commandSecret(command, cwd, taskRoot) {
  for (const segment of lexCommand(command)) {
    const words = segment.filter((token) => !token.operator);
    const index = commandIndex(words);
    let script = new Set();
    if (index >= 0) {
      const found = commandOperands(words, index);
      script = found.script;
      for (const token of found.operands) {
        if (token.quoted && !found.checkQuoted) continue;           // text, not a file (echo ".env")
        const hit = checkPath(token.text, cwd, taskRoot);
        if (hit) return hit;
      }
    }
    // A secret location stays refused in every other word too (bash -c "cat ~/.ssh/id_rsa",
    // --password-file=...), but not in a search pattern or a sed script.
    for (const token of words) {
      if (script.has(token)) continue;
      const hit = secretLocation(token.text);
      if (hit) return hit;
    }
  }
  return null;
}

function envDump(command) {
  for (const seg of [command, ...command.split(/&&|\|\||;|\n|\|/)]) for (const re of ENV_DUMPS) if (re.test(seg)) return true;
  return false;
}

// Why a call must be refused, or null. The task folder is opencode's project directory; without it, the
// call's own cwd/workdir, then the process's working directory (kit makeSecretCheck).
function check(tool, args, taskDir) {
  const obj = args && typeof args === "object" && !Array.isArray(args) ? args : {};
  const str = (v) => (typeof v === "string" && v ? v : null);
  const cwd = str(obj.cwd) || str(obj.workdir) || str(obj.dir);
  const taskRoot = path.resolve(str(obj.task_root) || str(obj.taskFolder) || taskDir || cwd || process.cwd());
  const secret = (why) => `${tool} names a secret file (${why})`;
  const walk = (value) => {
    if (Array.isArray(value)) {
      for (const item of value) { const hit = walk(item); if (hit) return hit; }
      return null;
    }
    if (!value || typeof value !== "object") return null;
    for (const [key, item] of Object.entries(value)) {
      if (COMMAND_KEYS.includes(key)) {
        for (const command of strings(item)) {
          if (envDump(command)) return `${tool} would print the environment or a resolved config`;
          const hit = commandSecret(command, cwd, taskRoot);
          if (hit) return secret(hit);
        }
      } else if (PATH_KEYS.has(key) && !SEARCH_KEYS.has(key)) {
        if (typeof item === "string") {
          const hit = checkPath(item, cwd, taskRoot);
          if (hit) return secret(hit);
        } else if (Array.isArray(item)) {
          for (const entry of item) {
            const hit = typeof entry === "string" ? checkPath(entry, cwd, taskRoot) : walk(entry);
            if (hit) return typeof entry === "string" ? secret(hit) : hit;
          }
        } else {
          const hit = walk(item);
          if (hit) return hit;
        }
      } else if (item && typeof item === "object") {
        const hit = walk(item);
        if (hit) return hit;
      }
    }
    return null;
  };
  return walk(args);
}

function redact(text, values) {
  if (typeof text !== "string" || text === "") return text;
  let out = text;
  for (const [v, n] of values) if (out.includes(v)) out = out.split(v).join(`<redacted:${n}>`);
  for (const re of SHAPES) out = out.replace(re, (m) => (m.includes("<redacted:") ? m : "<redacted:shape>"));
  return out;
}

function redactDeep(x, values) {
  if (typeof x === "string") return redact(x, values);
  if (Array.isArray(x)) return x.map((v) => redactDeep(v, values));
  if (x && typeof x === "object") return Object.fromEntries(Object.entries(x).map(([k, v]) => [k, redactDeep(v, values)]));
  return x;
}

export const PilotSecrets = async (input) => {
  const values = knownValues();
  // opencode's PluginInput: `directory` is the project directory of this session (the task folder).
  // Not `worktree`: outside a git repository that is "/".
  const taskDir = input && typeof input.directory === "string" && input.directory ? input.directory : null;
  return {
    "shell.env": async (_input, output) => {
      for (const n of Object.keys(process.env)) if (SECRET_NAME.test(n)) output.env[n] = "";
    },
    "tool.execute.before": async (input, output) => {
      let why;
      try { why = check(input.tool, output.args, taskDir); } catch (err) {
        why = `${input.tool}: the secret check failed (${err?.name || "error"}), so the call is refused`; // fail closed
      }
      if (why) throw new Error(`pilot-secrets: ${why}. Keys stay in their files; ask the operator.`);
    },
    "tool.execute.after": async (_input, output) => {
      if (typeof output.output === "string") output.output = redact(output.output, values);
      if (typeof output.title === "string") output.title = redact(output.title, values);
      if (output.metadata && typeof output.metadata === "object") output.metadata = redactDeep(output.metadata, values);
    },
  };
};
