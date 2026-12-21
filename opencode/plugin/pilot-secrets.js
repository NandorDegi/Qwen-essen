// pilot-secrets: secret hygiene for opencode on the pilot Spark (the twin of dsh/plugins/dsh-pilot-secrets).
//   shell.env            empties every secret-named variable for the bash tool and the PTY, so a command
//                        cannot print the model key (opencode reads PILOT_LLM_KEY from its own environment)
//   tool.execute.before  refuses a call whose path or command names a secret file, or that would print the
//                        environment or a resolved harness configuration
//   tool.execute.after   replaces the model key, the Hermes API key and common secret shapes in the result
// A guard against mistakes and injected instructions, not a sandbox. Installed by phases/50-opencode.sh;
// opencode loads every file in ~/.config/opencode/plugin/ at start, and calls EVERY exported function as a
// plugin: export only the plugin itself.
import fs from "node:fs";
import os from "node:os";

const HOME = os.homedir();
const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const H = `(?:~|\\$HOME|\\$\\{HOME\\}|${esc(HOME)})`;
// Files that hold a secret. A path in a path argument, or in a command, that matches is refused.
const SECRET_PATHS = [
  [`${H}/\\.config/pilot/(?:api_key|env\\.sh|vllm\\.env|[^\\s'"]*\\.env|[^\\s'"]*_token|[^\\s'"]*_key|hermes/(?:\\.env|auth\\.json))`, "~/.config/pilot secrets"],
  [`${H}/\\.ssh/(?:id_[^\\s'"]*|[^\\s'"]*\\.pem)`, "~/.ssh keys"],
  [`${H}/\\.(?:bashrc|zshrc|zshenv|profile|bash_profile|zprofile|netrc|git-credentials)\\b`, "shell rc and credential files"],
  [`${H}/\\.dsh/\\.(?:credentials\\.yaml|env)\\b`, "dsh credentials"],
  [`${H}/\\.local/share/opencode/(?:mcp-)?auth\\.json`, "opencode credentials"],
  [`${H}/\\.docker/config\\.json`, "docker credentials"],
  [`[^\\s'"]*\\.(?:token|key)(?=$|[\\s'"):;,|&<>])`, "*.token, *.key"],
  [`(?:^|[\\s'"=:/(])\\.env(?:\\.(?!example\\b|sample\\b|template\\b)[A-Za-z0-9_-]+)?(?=$|[\\s'"):;,|&<>])`, ".env files"],
  [`/proc/[^/\\s]+/environ`, "/proc/*/environ"],
].map(([re, why]) => [new RegExp(re), why]);
// Commands that print the environment or a resolved harness configuration (it can hold keys).
const ENV_DUMPS = [
  /^\s*(?:\/usr\/bin\/)?(?:env|printenv|set|export|declare|typeset)\s*$/,
  /\bprintenv\b/,
  /^\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*(?:\/usr\/bin\/)?env(?:\s+-[0i]|\s+--null|\s+--ignore-environment)*\s*$/,
  /^\s*export\s+-p\b/, /^\s*(?:declare|typeset)\s+-[a-zA-Z]*[xp]/,
  /\bos\.environ\s*\)/, /\bprocess\.env\s*\)/,
  /\bopencode\s+debug\s+config\b/, /\bdsh\b.*--dump-config\b/, /\bhermes\b.*\bconfig\s+show\b/,
];
const PATH_KEYS = new Set(["path", "file_path", "filePath", "filename", "file", "paths", "files", "directory",
  "dir", "cwd", "workdir", "pattern", "include", "glob", "target_path", "source", "src", "url"]);
const COMMAND_KEYS = ["command", "cmd", "script", "code"];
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

function* strings(x, keyed) {
  if (typeof x === "string") { if (keyed) yield x; return; }
  if (Array.isArray(x)) { for (const v of x) yield* strings(v, keyed); return; }
  if (x && typeof x === "object") for (const [k, v] of Object.entries(x)) yield* strings(v, keyed || PATH_KEYS.has(k) || COMMAND_KEYS.includes(k));
}

function check(tool, args) {
  for (const s of strings(args, false)) for (const [re, why] of SECRET_PATHS) if (re.test(s)) return `${tool} names a secret file (${why})`;
  if (args && typeof args === "object") {
    for (const k of COMMAND_KEYS) {
      const c = args[k];
      if (typeof c !== "string") continue;
      for (const seg of [c, ...c.split(/&&|\|\||;|\n|\|/)]) for (const re of ENV_DUMPS) if (re.test(seg)) return `${tool} would print the environment or a resolved config`;
    }
  }
  return null;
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

export const PilotSecrets = async () => {
  const values = knownValues();
  return {
    "shell.env": async (_input, output) => {
      for (const n of Object.keys(process.env)) if (SECRET_NAME.test(n)) output.env[n] = "";
    },
    "tool.execute.before": async (input, output) => {
      const why = check(input.tool, output.args);
      if (why) throw new Error(`pilot-secrets: ${why}. Keys stay in their files; ask the operator.`);
    },
    "tool.execute.after": async (_input, output) => {
      if (typeof output.output === "string") output.output = redact(output.output, values);
      if (typeof output.title === "string") output.title = redact(output.title, values);
      if (output.metadata && typeof output.metadata === "object") output.metadata = redactDeep(output.metadata, values);
    },
  };
};
