#!/usr/bin/env node
/**
 * PreToolUse:Bash|PowerShell hook - second opinion when stuck.
 *
 * Before a shell command runs, count how often the same command (whitespace
 * collapsed) already failed in this session (tool_result is_error in the
 * transcript tail). From the second earlier failure on, the third attempt gets a
 * note (allowed, never blocked): stop retrying the same thing; find the root
 * cause, or ask the `second-opinion` subagent with only the diff,
 * the command and the error. Once per command per session. No model call here:
 * the subagent costs tokens only when Claude decides to consult it.
 *
 * State: <tmp>/claude-stuck/<session_id>.json. STUCK_CHECK=0 disables. Fails open.
 */
import { readFileSync, existsSync, statSync, openSync, readSync, closeSync, mkdirSync, writeFileSync, renameSync } from 'fs';
import { join } from 'path';
import { tmpdir } from 'os';

const TAIL_BYTES = 2 * 1024 * 1024;
export const FAILS_BEFORE_NOTE = 2;

export function norm(cmd) {
  return String(cmd || '').replace(/\s+/g, ' ').trim().slice(0, 500);
}

/** {normalized command: failure count} from transcript lines (main thread only). */
export function failures(lines) {
  const byId = new Map();
  const count = {};
  for (const line of lines) {
    let e;
    try { e = JSON.parse(line); } catch { continue; }
    if (!e || e.isSidechain || !e.message || !Array.isArray(e.message.content)) continue;
    for (const b of e.message.content) {
      if (!b) continue;
      if (e.type === 'assistant' && b.type === 'tool_use' && (b.name === 'Bash' || b.name === 'PowerShell')) {
        byId.set(b.id, norm(b.input && b.input.command));
      } else if (e.type === 'user' && b.type === 'tool_result' && b.is_error && byId.has(b.tool_use_id)) {
        const k = byId.get(b.tool_use_id);
        count[k] = (count[k] || 0) + 1;
      }
    }
  }
  return count;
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
  if (process.env.STUCK_CHECK === '0') return console.log('{}');
  let data;
  try { data = JSON.parse(readFileSync(0, 'utf-8')); } catch { return console.log('{}'); }
  if (data.tool_name !== 'Bash' && data.tool_name !== 'PowerShell') return console.log('{}');
  const cmd = norm(data.tool_input && data.tool_input.command);
  const sid = String(data.session_id || '').replace(/[^\w-]/g, '');
  if (!cmd || !sid) return console.log('{}');
  const n = failures(tailLines(data.transcript_path))[cmd] || 0;
  if (n < FAILS_BEFORE_NOTE) return console.log('{}');

  const dir = join(tmpdir(), 'claude-stuck');
  const stateFile = join(dir, `${sid}.json`);
  let state = {};
  try { state = JSON.parse(readFileSync(stateFile, 'utf-8')) || {}; } catch { state = {}; }
  if (state[cmd]) return console.log('{}');
  state[cmd] = Date.now();
  try {
    mkdirSync(dir, { recursive: true });
    const tmp = `${stateFile}.${process.pid}.tmp`;
    writeFileSync(tmp, JSON.stringify(state));
    renameSync(tmp, stateFile);
  } catch { /* best effort */ }
  console.log(JSON.stringify({
    hookSpecificOutput: {
      hookEventName: 'PreToolUse',
      additionalContext:
        `stuck-check: this exact command already failed ${n} times in this session. Before running it again, `
        + 'stop and find the root cause (read the full error, form one hypothesis, change one thing). If two '
        + 'attempts have not explained it, ask the `second-opinion` subagent, giving it only the '
        + 'goal, the relevant diff, the command and the error output, not the whole conversation.',
    },
  }));
}

if (process.argv[1] && process.argv[1].endsWith('stuck-check.mjs')) {
  try { main(); } catch { console.log('{}'); }
}
