#!/usr/bin/env node
/**
 * Stop hook - check before "done".
 *
 * When this turn (since the user's last prompt) edited code files and no check
 * ran after the last such edit, block the stop once: Claude runs the project's
 * checks (tests, lint, type check, build, or a direct run of the changed script)
 * or says in its reply why it could not. Deterministic: transcript scan only, no
 * model call. Verification gaps are a measured failure class (Cemri et al.,
 * arXiv:2503.13657: 21.3% of 1,600+ multi-agent failure traces).
 *
 * Passes: stop_hook_active (the retry after a block), VERIFY_GATE=0, no code
 * edits this turn, a check after the last code edit, or a reply that states the
 * work is untested and why ("not tested", "no tests", "could not run" ...).
 * Subagent (sidechain) activity is ignored. Fails open.
 */
import { readFileSync, existsSync, statSync, openSync, readSync, closeSync } from 'fs';
import { extname, basename } from 'path';

const TAIL_BYTES = 4 * 1024 * 1024;
const EDIT_TOOLS = new Set(['Edit', 'Write', 'MultiEdit', 'NotebookEdit']);
const SHELL_TOOLS = new Set(['Bash', 'PowerShell']);
const CODE_EXT = new Set([
  '.py', '.ts', '.tsx', '.js', '.jsx', '.mjs', '.cjs', '.go', '.rs', '.java', '.kt',
  '.c', '.cpp', '.cc', '.h', '.hpp', '.cs', '.rb', '.php', '.swift', '.scala',
  '.sh', '.ps1', '.psm1', '.sql', '.ipynb', '.lua', '.ex', '.exs',
]);
// A command that exercises code: test runners, linters, type checkers, builds,
// or running a script/module directly.
export const CHECK_RE = new RegExp([
  String.raw`\bpytest\b`, String.raw`-m\s+(pytest|unittest|mypy|py_compile|compileall)\b`,
  String.raw`\bruff\b`, String.raw`\bmypy\b`, String.raw`\btsc\b`, String.raw`\beslint\b`,
  String.raw`\b(npm|pnpm|yarn|bun)\s+(run\s+)?(test|build|lint|check|typecheck)\b`,
  String.raw`\b(vitest|jest|mocha)\b`, String.raw`\bcargo\s+(test|build|check|clippy)\b`,
  String.raw`\bgo\s+(test|build|vet)\b`, String.raw`\bmake\s+(test|check|lint|build)\b`,
  // A test_ script only in command position (./test_x.sh, path/test_x.py), not as an argument.
  String.raw`(?:^|[;&|(\n]\s*)(?:\.\/)?[\w./-]*test_\w*\.(sh|py)\b`, String.raw`\brun_quiet\.py\b`, String.raw`\bnode\s+--check\b`,
  // The interpreter must be its own word: not the "py" of a "report.py" extension.
  String.raw`\bInvoke-Pester\b`, String.raw`(?<![\w.-])(py(\s+-3\.\d+)?|python3?|node|bash|pwsh|powershell)\s+[^|;&]*\.(py|mjs|js|cjs|sh|ps1)\b`,
  // A headless browser loading a page runs its scripts (Edge/Chrome --dump-dom, --screenshot,
  // --print-to-pdf); the executable is often a shell variable, so match the flags.
  String.raw`--headless\b[^|;&\n]*--(dump-dom|screenshot|print-to-pdf)\b`,
  String.raw`\bdotnet\s+(test|build)\b`, String.raw`\bgradle\w*\s+(test|build)\b`, String.raw`\bmvn\s+(test|verify)\b`,
].join('|'), 'i');
export const UNTESTED_RE = /\b(not (been )?(tested|verified|run)|untested|unverified|no tests?\b|could ?n[o']t (run|test|verify)|cannot (run|test|verify)|without (running|testing))/i;

export function isCodeFile(p) {
  const ext = extname(String(p || '')).toLowerCase();
  return CODE_EXT.has(ext) && !/\/(node_modules|\.git)\//.test(String(p).replace(/\\/g, '/'));
}

// Shell writes into a file: redirects (> >>), tee, sed -i, Set-Content/Out-File/Add-Content.
const WRITE_RE = /(?:>>?|\btee\s+(?:-a\s+)?|\bsed\s+-i\S*\s+(?:'[^']*'|"[^"]*"|\S+)\s+|\b(?:Set-Content|Out-File|Add-Content)\s+(?:-(?:Path|FilePath|LiteralPath)\s+)?)\s*["']?([^\s"'|;&<>()]+)/g;

/** The last code file a shell command writes, and where that write ends; null if none.
 * For a heredoc write, the end is after the heredoc body, so a check that follows it
 * in the same command counts. */
export function shellWrite(cmd) {
  let found = null;
  for (const m of String(cmd).matchAll(WRITE_RE)) {
    if (isCodeFile(m[1])) found = { file: m[1], end: m.index + m[0].length };
  }
  if (!found) return null;
  // More plain arguments of the same command (sed -i ... a.py b.py test_c.py) are
  // still part of the write, not a check after it.
  const more = /^(?:[ \t]+[^\s;&|<>()]+)*/.exec(cmd.slice(found.end));
  if (more) found.end += more[0].length;
  const rest = cmd.slice(found.end);
  const hd = /<<-?\s*['"]?(\w+)['"]?/.exec(rest);
  if (hd) {
    const close = rest.indexOf('\n' + hd[1], hd.index);
    if (close >= 0) found.end += close + hd[1].length + 1;
  }
  return found;
}

/** Tool calls of the current turn, in order: [{kind:'edit'|'check'|'other', file?, cmd?}] */
export function turnActions(lines) {
  let acts = [];
  for (const line of lines) {
    let e;
    try { e = JSON.parse(line); } catch { continue; }
    if (!e || e.isSidechain || !e.message) continue;
    const c = e.message.content;
    if (e.type === 'user') {
      const prompt = typeof c === 'string' || (Array.isArray(c) && c.some(b => b && b.type === 'text' && !String(b.text || '').startsWith('<')));
      if (prompt) acts = [];
    } else if (e.type === 'assistant' && Array.isArray(c)) {
      for (const b of c) {
        if (!b || b.type !== 'tool_use') continue;
        const inp = b.input || {};
        if (EDIT_TOOLS.has(b.name)) {
          const file = inp.file_path || inp.notebook_path || '';
          acts.push({ kind: isCodeFile(file) ? 'edit' : 'other', file });
        } else if (SHELL_TOOLS.has(b.name)) {
          const cmd = String(inp.command || '');
          const w = shellWrite(cmd);
          if (w) {
            // A shell write into a code file is an edit; a check later in the same
            // command (e.g. `cat > a.py <<EOF ... EOF && pytest`) verifies it.
            acts.push({ kind: 'edit', file: w.file, cmd });
            if (CHECK_RE.test(cmd.slice(w.end))) acts.push({ kind: 'check', cmd });
          } else {
            acts.push({ kind: CHECK_RE.test(cmd) ? 'check' : 'other', cmd });
          }
        }
      }
    }
  }
  return acts;
}

/** Edited code files with no check after the last code edit; [] when verified. */
export function unverified(acts) {
  let lastEdit = -1;
  acts.forEach((a, i) => { if (a.kind === 'edit') lastEdit = i; });
  if (lastEdit < 0) return [];
  if (acts.slice(lastEdit + 1).some(a => a.kind === 'check')) return [];
  return [...new Set(acts.filter(a => a.kind === 'edit').map(a => a.file))];
}

function tailLines(path) {
  if (!path || !existsSync(path)) return [];
  const size = statSync(path).size;
  const len = Math.min(size, TAIL_BYTES);
  const buf = Buffer.alloc(len);
  const fd = openSync(path, 'r');
  try { readSync(fd, buf, 0, len, size - len); } finally { closeSync(fd); }
  return buf.toString('utf-8').split('\n');
}

function main() {
  let data = {};
  try { data = JSON.parse(readFileSync(0, 'utf-8')); } catch {}
  if (process.env.VERIFY_GATE === '0' || data.stop_hook_active) { console.log('{}'); return; }
  const reply = typeof data.last_assistant_message === 'string' ? data.last_assistant_message : '';
  if (UNTESTED_RE.test(reply)) { console.log('{}'); return; }
  const files = unverified(turnActions(tailLines(data.transcript_path)));
  if (!files.length) { console.log('{}'); return; }
  const names = files.slice(0, 6).map(f => basename(f)).join(', ') + (files.length > 6 ? ', ...' : '');
  console.log(JSON.stringify({
    decision: 'block',
    reason: `verify-gate: you changed code this turn (${names}) and nothing checked it after the last edit. `
      + 'Before saying it is done, run the narrowest real check: the tests for the changed area, lint/type '
      + 'check, a build, or a direct run of the changed script (long output: py -3.13 ~/.claude/tools/run_quiet.py -- <command>). '
      + 'Fix what fails. If no check is possible (no tests, needs live services or the user), say plainly in the '
      + 'reply that it is untested and why.',
  }));
}

if (process.argv[1] && process.argv[1].endsWith('verify-gate.mjs')) {
  try { main(); } catch { console.log('{}'); }
}
