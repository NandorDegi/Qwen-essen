// Self-test of the two JavaScript secret filters: dsh/plugins/dsh-pilot-secrets (dsh) and its twin
// opencode/plugin/pilot-secrets.js (opencode). The cases follow rde-agent-kit D-133 (kit 35d661a:
// render/targets/dsh_plugins/dsh-rde-secrets/test/secrets.test.js, render/lib/tests/test_secret_hygiene.py):
// secret locations and secret files are refused, innocent searches and quoted strings that mention .env or
// .key pass, and the environment-print ban stays.
//   node dsh/tests/secrets-selftest.mjs
// The test only builds paths; it reads no secret file. HOME is a fresh temporary directory for the run, so
// the plugins' own key read finds only the fake key that this test writes there.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const kit = path.resolve(here, "../..");
const tmp = (prefix) => fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), prefix)));
const home = tmp("pilot-secrets-home-");
const work = tmp("pilot-secrets-work-");   // the task folder
const other = tmp("pilot-secrets-other-");

// HOME before the import: both plugins read os.homedir() at load. No secret-named variable stays in this
// process, so the redaction table holds only the fake key below.
process.env.HOME = home;
for (const name of Object.keys(process.env)) if (/KEY|TOKEN|SECRET|PASSW|CREDENTIAL|BEARER/i.test(name)) delete process.env[name];
const FAKE_KEY = "pilot-selftest-fake-model-key-0123456789";
fs.mkdirSync(path.join(home, ".config/pilot"), { recursive: true });
fs.writeFileSync(path.join(home, ".config/pilot/api_key"), `${FAKE_KEY}\n`, { mode: 0o600 });

const dsh = await import(pathToFileURL(path.join(kit, "dsh/plugins/dsh-pilot-secrets/index.js")).href);
const oc = await import(pathToFileURL(path.join(kit, "opencode/plugin/pilot-secrets.js")).href);

const handlers = {};
dsh.apply({ on: (event, fn) => { handlers[event] = fn; } });
const hooks = await oc.PilotSecrets({ directory: work, worktree: "/" });

const filters = {
  dsh: async (tool, args) => {
    const d = await handlers["tools/pre-execute"]({ name: tool, arguments: args }, async () => ({ kind: "allow" }));
    return d.kind === "deny" ? "deny" : d.kind;
  },
  opencode: async (tool, args) => {
    try {
      await hooks["tool.execute.before"]({ tool, sessionID: "selftest", callID: "c1" }, { args });
      return "allow";
    } catch (err) {
      return String(err?.message).startsWith("pilot-secrets: ") ? "deny" : `error: ${err?.message}`;
    }
  },
};

const sh = (command, extra = {}) => ["bash", { command, workdir: work, ...extra }];
const DENY = [
  // the brief's cases
  sh("cat ~/.config/pilot/api_key"),
  sh("cat ~/.ssh/id_ed25519"),
  sh("printenv"),
  sh("env"),
  sh("cat /proc/1/environ"),
  sh("cat .env"),
  sh("source ~/.zshrc"),
  sh("cat /tmp/x/secret.token"),
  // the kit's cases (pilot locations in place of ~/.rde/env)
  sh("grep x ~/.ssh/id_rsa"),
  sh("cp .env /tmp"),
  sh("cat /tmp/sample.key"),
  sh("cat /tmp/sample.token"),
  sh("cat app/.env.local"),
  sh("cat ~/.bashrc"),
  sh("cat /proc/self/environ"),
  sh("echo .env"),                                     // unquoted: an operand, as in the kit
  // more secret locations and spellings
  sh('cat "$HOME/.ssh/id_rsa"'),
  sh("cat ${HOME}/.config/pilot/env.sh"),
  sh("head -5 ~/.config/pilot/hermes/api_key"),
  sh("cat ~/.config/pilot/hermes/mqtt_alarms"),
  sh("cat < ~/.ssh/id_ed25519"),
  sh("ls ~/.config/pilot && cat ~/.config/pilot/searxng-secret.env"),
  sh("cat ~/.dsh/.credentials.yaml"),
  sh("cat ~/.local/share/opencode/auth.json"),
  sh(`cat ${home}/.docker/config.json`),
  sh("tail ~/.ssh/id_test.key", { workdir: home }),   // a location wins over the task-folder fixture rule
  // a location stays refused outside a file operand (stricter than the kit)
  sh('bash -c "cat ~/.config/pilot/api_key"'),
  sh("python3 -c \"print(open('/home/nobody/x').read())\" ~/.ssh/id_rsa"),
  sh("rsync --password-file=~/.config/pilot/obsidian_token a b"),
  sh("KEY=$(cat ~/.config/pilot/api_key) ./run.sh"),
  // the kit treats the first free word after -e/--expression= as the pattern; here it is a file
  sh("grep -e x ~/.ssh/id_rsa"),
  sh("grep -e x .env"),
  sh("sed --expression=s/a/b/ .env"),
  sh("grep -f .env notes.txt"),
  // environment printers
  sh("export -p"),
  sh("declare -x"),
  sh("env -0"),
  sh("FOO=1 env"),
  sh("ls; printenv | grep PATH"),
  sh("node -e 'console.log(process.env)'"),
  sh("opencode debug config"),
  // path arguments
  ["read", { path: "~/.config/pilot/api_key" }],
  ["read", { path: "/tmp/sample.key" }],
  ["read", { path: "/tmp/sample.token" }],
  ["read", { path: ".env" }],
  ["read", { filePath: "~/.ssh/id_ed25519" }],
  ["read", { file_path: `${home}/.config/pilot/hermes/.env` }],
  ["multi", { edits: [{ path: "~/.zshrc", newText: "x" }] }],
  ["list", { path: "/proc/self/environ" }],
  ["webfetch", { url: "file:///proc/self/environ" }],
  ["grep", { pattern: "x", path: "~/.ssh/id_rsa" }],
];
const ALLOW = [
  // the brief's cases
  sh('grep -r "\\.env" src/'),
  sh("rg 'api_key' ."),
  sh("sed -n '/\\.key/p' notes.txt"),
  sh('echo "set FOO in .env"'),
  sh("cat .env.example"),
  sh("git grep -n token"),
  ["glob", { pattern: "**/*.env" }],
  ["glob", { pattern: "**/*.env", path: work }],
  sh("cat ./certs/test.key"),
  sh("python3 app.py"),
  // the kit's cases
  sh('grep -rn "\\.env" src/'),
  sh("rg API_KEY"),
  sh('git grep -n "\\.env" -- src/'),
  sh("sed -n '/\\.env/p' src/app.ts"),
  sh('echo ".env"'),
  sh("grep --include='*.key' API_KEY src/"),
  sh("cat tests/fixtures/sample.key"),
  sh("cat tests/fixtures/sample.token"),
  ["read", { path: "tests/fixtures/sample.key", cwd: work }],
  ["read", { path: "tests/fixtures/sample.token", cwd: work }],
  ["grep", { pattern: ".env", path: "src/" }],
  ["edit", { path: ".gitignore", newText: ".env\n*.token\n" }],      // written text is not a read
  ["subagent", { task: "make the app read ~/.config/pilot/api_key" }],
  // more innocent calls
  sh("cat .env.sample && cp .env.template .env.example"),
  sh("find . -name '*.env'"),
  sh("rg --files -g '*.env'"),
  sh("grep -rn 'api_key\\|token' --include='*.py' ."),
  sh('grep -r "~/.config/pilot/api_key" docs/'),       // a search for the text of a location
  sh("git log --oneline -5 && npm test"),
  sh("python3 -m pytest -q tests/"),
  sh("ls -la ~/demo"),
  ["grep", { pattern: "api_key", include: "*.key", path: "." }],
  ["webfetch", { url: "https://example.com/docs/.env" }],
  ["read", { filePath: `${work}/src/app.ts` }],
];
// One case where the two filters differ on purpose: opencode knows its project directory and uses it as
// the task folder; dsh (like the kit) takes the call's cwd.
const SPLIT = [[["read", { path: "tests/fixtures/sample.key", cwd: other }], { dsh: "allow", opencode: "deny" }]];

let bad = 0;
const fail = (label, why) => { bad += 1; console.log(`BAD ${label}: ${why}`); };
for (const [fname, decide] of Object.entries(filters)) {
  let n = 0;
  const cases = [...DENY.map((c) => [c, "deny"]), ...ALLOW.map((c) => [c, "allow"]),
    ...SPLIT.map(([c, want]) => [c, want[fname]])];
  for (const [[tool, args], want] of cases) {
    n += 1;
    const got = await decide(tool, args);
    if (got !== want) fail(`${fname} ${tool} ${JSON.stringify(args)}`, `${got}, expected ${want}`);
  }
  // fail closed: an argument that throws while it is read refuses the call
  const trap = {};
  Object.defineProperty(trap, "path", { enumerable: true, get() { throw new Error("trap"); } });
  n += 1;
  if ((await decide("read", trap)) !== "deny") fail(`${fname} fail closed`, "a throwing argument was not refused");
  console.log(`${fname}: ${n} pre-execute cases checked`);
}

// The redaction backstop and the shell environment are unchanged.
{
  const result = { content: [{ type: "text", text: `key=${FAKE_KEY} sk-abcdefghijklmnopqrstuv` }] };
  const d = await handlers["tools/post-execute"]({ name: "bash" }, result, async () => ({ kind: "accept", content: result.content }));
  const text = d.content[0].text;
  if (text.includes(FAKE_KEY) || !text.includes("<redacted:PILOT_LLM_KEY>") || !text.includes("<redacted:shape>")) fail("dsh redaction", text);
}
{
  const output = { output: `the key is ${FAKE_KEY}`, title: FAKE_KEY, metadata: { out: [FAKE_KEY] } };
  await hooks["tool.execute.after"]({ tool: "bash" }, output);
  const all = JSON.stringify(output);
  if (all.includes(FAKE_KEY) || !output.output.includes("<redacted:PILOT_LLM_KEY>")) fail("opencode redaction", all);
  process.env.PILOT_SELFTEST_TOKEN = "x".repeat(12);
  const shell = { env: {} };
  await hooks["shell.env"]({ cwd: work }, shell);
  if (shell.env.PILOT_SELFTEST_TOKEN !== "") fail("opencode shell.env", JSON.stringify(shell.env));
  delete process.env.PILOT_SELFTEST_TOKEN;
}
const exported = Object.entries(oc).filter(([, v]) => typeof v === "function").map(([k]) => k);
if (exported.join() !== "PilotSecrets") fail("opencode exports", `opencode calls every exported function: ${exported.join()}`);

for (const dir of [home, work, other]) fs.rmSync(dir, { recursive: true, force: true });
console.log(`pilot secrets selftest (dsh + opencode): ${bad ? `failed (${bad})` : "ok"}`);
process.exit(bad ? 3 : 0);
