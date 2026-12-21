// dsh-pilot-postedit: syntax/parse checks after successful file-changing dsh tools.
// The check only annotates the accepted model-visible result; it never blocks or edits a file.
// Ported from rde-agent-kit render/targets/dsh_plugins/dsh-rde-postedit (kit 5d027b2, 2026-12-20).
import { spawn } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, extname, join, resolve } from 'node:path';

export const name = 'dsh-pilot-postedit';

const FILE_TOOLS = new Set(['write', 'edit', 'apply_patch']);
const CHECKS = new Set(['.py', '.js', '.mjs', '.cjs', '.ts', '.mts', '.json', '.sh', '.bash', '.go', '.yml', '.yaml']);
const TIMEOUT_MS = 20_000;
let typescriptSupport;
let yamlSupport;

// Run a check with a 20-second timeout. TypeScript and the optional PyYAML dependency are
// probed before their checks are attempted.
function run(program, args, cwd, input) {
  return new Promise((resolveRun) => {
    let child;
    try {
      child = spawn(program, args, { cwd, stdio: ['pipe', 'pipe', 'pipe'] });
    } catch (error) {
      resolveRun({ skip: true, error });
      return;
    }
    let stdout = '';
    let stderr = '';
    let timedOut = false;
    let settled = false;
    const timer = setTimeout(() => {
      timedOut = true;
      child.kill('SIGTERM');
    }, TIMEOUT_MS);
    const forceTimer = setTimeout(() => child.kill('SIGKILL'), TIMEOUT_MS + 1_000);
    const done = (value) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      clearTimeout(forceTimer);
      resolveRun(value);
    };
    child.stdout.setEncoding('utf8');
    child.stderr.setEncoding('utf8');
    child.stdout.on('data', (chunk) => { stdout += chunk; });
    child.stderr.on('data', (chunk) => { stderr += chunk; });
    child.stdin.on('error', () => {});
    child.on('error', (error) => done({ skip: error.code === 'ENOENT', error }));
    child.on('close', (code, signal) => done({
      code, signal, timedOut, output: stdout + stderr,
    }));
    child.stdin.end(input ?? '');
  });
}

function supportsTypeScript() {
  typescriptSupport ??= (async () => {
    let dir;
    try {
      dir = mkdtempSync(join(tmpdir(), 'dsh-postedit-ts-'));
      const probe = join(dir, 'probe.ts');
      writeFileSync(probe, 'const value: number = 1;\n');
      const result = await run('node', ['--check', probe], dir);
      return result.code === 0 && !result.skip && !result.timedOut;
    } catch {
      return false;
    } finally {
      if (dir) {
        try { rmSync(dir, { recursive: true, force: true }); } catch { /* best-effort probe cleanup */ }
      }
    }
  })();
  return typescriptSupport;
}

function supportsYaml(cwd) {
  yamlSupport ??= run('python3', ['-c', 'import yaml'], cwd).then((r) => r.code === 0 && !r.skip);
  return yamlSupport;
}

function firstLines(output) {
  const lines = String(output || 'check failed').split(/\r?\n/).filter((line) => line.length > 0);
  return lines.slice(0, 5).join('\n');
}

function diagnostic(displayPath, check, output) {
  return `post-edit check: ${displayPath} does not parse (${check}):\n${firstLines(output)}`;
}

async function checkFile(file, displayPath) {
  const suffix = extname(file).toLowerCase();
  if (!CHECKS.has(suffix)) return null;
  let source;
  try {
    source = readFileSync(file, 'utf8');
  } catch {
    return null; // A deleted or unreadable path is not a parse failure to report.
  }
  const cwd = dirname(file);
  if (suffix === '.json') {
    try {
      JSON.parse(source);
      return null;
    } catch (error) {
      return diagnostic(displayPath, 'json', error.message);
    }
  }

  let program;
  let args;
  let check;
  if (suffix === '.py') {
    program = 'python3';
    args = ['-c', 'import ast,sys; ast.parse(open(sys.argv[1]).read(), sys.argv[1])', file];
    check = 'python3';
  } else if (['.js', '.mjs', '.cjs'].includes(suffix)) {
    program = 'node';
    args = ['--check', file];
    check = 'node --check';
  } else if (suffix === '.ts' || suffix === '.mts') {
    if (!await supportsTypeScript()) return null;
    program = 'node';
    args = ['--check', file];
    check = 'node --check';
  } else if (suffix === '.sh' || suffix === '.bash') {
    program = 'bash';
    args = ['-n', file];
    check = 'bash -n';
  } else if (suffix === '.go') {
    program = 'gofmt';
    args = ['-e', '-l', file];
    check = 'gofmt -e -l';
  } else {
    if (!await supportsYaml(cwd)) return null;
    program = 'python3';
    args = ['-c', 'import yaml,sys; yaml.safe_load(open(sys.argv[1]))', file];
    check = 'python3 yaml';
  }

  const result = await run(program, args, cwd);
  if (result.skip || result.timedOut) return null;
  // gofmt -e -l exits 2 on a syntax error; a file that only needs formatting is listed with exit 0
  // and is not a parse failure.
  const failed = result.code !== 0;
  if (!failed) return null;
  return diagnostic(displayPath, check, result.output || result.error?.message || `exit ${result.code}`);
}

function patchPaths(input) {
  const text = String(input ?? '');
  const paths = [];
  const codex = /^\*\*\*\s+(?:Update|Add|Delete)\s+File:\s*(.+)$/gm;
  for (const match of text.matchAll(codex)) paths.push(match[1].trim());
  const git = /^diff --git a\/(.+?) b\/(.+)$/gm;
  for (const match of text.matchAll(git)) paths.push(match[2]);
  if (paths.length === 0) {
    const plus = /^\+\+\+\s+(.+)$/gm;
    for (const match of text.matchAll(plus)) {
      const path = match[1].trim();
      if (path !== '/dev/null') paths.push(path.replace(/^b\//, ''));
    }
  }
  return [...new Set(paths.filter(Boolean))];
}

function pathsFor(exec) {
  const args = exec.arguments ?? exec.args ?? {};
  if (exec.name === 'apply_patch') {
    return patchPaths(args.input ?? (typeof exec.input === 'string' ? exec.input : ''));
  }
  return args.file_path ? [args.file_path] : [];
}

async function baseDirectory(ctx, exec) {
  try {
    return await ctx.workingDirectory.ensure(exec.agent, exec.signal);
  } catch {
    return process.cwd();
  }
}

export function apply(ctx) {
  ctx.on('tools/post-execute', async (exec, result, next) => {
    const d = await next();
    if (d.kind !== 'accept' || Object.hasOwn(d, 'value') || result.isError || !FILE_TOOLS.has(exec.name)) return d;
    const base = await baseDirectory(ctx, exec);
    const failures = [];
    for (const path of pathsFor(exec)) {
      try {
        const message = await checkFile(resolve(base, path), path);
        if (message) failures.push({ type: 'text', text: message });
      } catch {
        // Checks are advisory: a missing checker or an unusual path must not break the tool.
      }
    }
    if (failures.length === 0) return d;
    const content = [...(d.content ?? result.content ?? []), ...failures];
    return { ...d, content };
  }, { prepend: true });
}
