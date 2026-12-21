// dsh-pilot-postedit self-test (ported from rde-agent-kit validate/checks/dsh-postedit-selftest.mjs): after a successful write, broken Python, JSON and shell files
// add a short parse diagnostic to the accepted result; a valid file adds nothing.
//   node dsh/tests/postedit-selftest.mjs [<plugin dir>]
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const pkg = process.argv[2] || join(here, "../plugins/dsh-pilot-postedit");
const plugin = await import(pathToFileURL(join(pkg, "index.js")).href);

const dir = mkdtempSync(join(tmpdir(), "dsh-postedit-selftest-"));
const file = (name, text) => {
  const path = join(dir, name);
  writeFileSync(path, text);
  return path;
};
const brokenPy = file("broken.py", "def broken(:\n");
const brokenJson = file("broken.json", "{ not json\n");
const brokenSh = file("broken.sh", "if then\n");
const goodPy = file("good.py", "def good():\n    return 1\n");

const ctx = { on(event, fn) { if (event === "tools/post-execute") ctx.post = fn; } };
plugin.apply(ctx);

async function call(name, path, { isError = false } = {}) {
  const exec = { name, arguments: { file_path: path } };
  const result = { isError, content: [{ type: "text", text: "tool result" }] };
  const decision = await ctx.post(exec, result, async () => ({ kind: "accept", content: result.content }));
  return { decision, result };
}
const text = (decision) => (decision.content ?? []).map((block) => block.text ?? "").join("\n");
let bad = 0;
const fail = (label, why) => { bad += 1; console.log(`BAD ${label}: ${why}`); };

for (const [label, path, check] of [
  ["broken Python", brokenPy, "python3"],
  ["broken JSON", brokenJson, "json"],
  ["broken shell", brokenSh, "bash -n"],
]) {
  const { decision } = await call("write", path);
  const body = text(decision);
  if (decision.kind !== "accept") fail(label, "the call was blocked");
  if (!body.includes(`post-edit check: ${path} does not parse (`)) fail(label, body);
  if (!body.includes(check)) fail(label, `missing ${check}: ${body}`);
}

{
  const { decision, result } = await call("write", goodPy);
  if (text(decision).includes("post-edit check:")) fail("valid Python", text(decision));
  if (decision.content !== result.content && JSON.stringify(decision.content) !== JSON.stringify(result.content)) {
    fail("valid Python", "the valid result changed");
  }
}
{
  const { decision } = await call("write", brokenPy, { isError: true });
  if (text(decision).includes("post-edit check:")) fail("failed tool call", "checked an error result");
  if (decision.kind !== "accept") fail("failed tool call", "the call was blocked");
}

console.log(`dsh-pilot-postedit selftest: ${bad ? "failed" : "ok"}`);
process.exit(bad ? 3 : 0);
