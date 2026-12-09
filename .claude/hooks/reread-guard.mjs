#!/usr/bin/env node
/**
 * PreToolUse:Read hook - stop a repeat full Read of a file that has not changed.
 *
 * Claude Code returns the whole file again on a repeat Read (checked 2026-12-09),
 * and every copy stays in context. When the same session reads the same file with
 * the same offset/limit again within REREAD_WINDOW_MIN minutes and the file's
 * mtime and size are unchanged, the Read is denied once with a reason saying the
 * earlier content is still current. The next identical Read passes (deny once),
 * so a session that lost the content (compaction, or it needs it again) is never
 * blocked twice.
 *
 * State: <tmp>/claude-reread/<session_id>.json (path -> last read). Fails open:
 * any error prints '{}'. REREAD_GUARD=0 disables. Never blocks images/PDFs/notebooks.
 */
import { readFileSync, statSync, mkdirSync, writeFileSync, renameSync } from 'fs';
import { join, extname } from 'path';
import { tmpdir } from 'os';

const WINDOW_MS = (Number(process.env.REREAD_WINDOW_MIN) || 20) * 60 * 1000;
const SKIP_EXT = new Set(['.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.pdf', '.ipynb', '.svg']);

function pass() { console.log('{}'); }

function main() {
  if (process.env.REREAD_GUARD === '0') return pass();
  let data;
  try { data = JSON.parse(readFileSync(0, 'utf-8')); } catch { return pass(); }
  if (data.tool_name !== 'Read') return pass();
  const sid = String(data.session_id || '').replace(/[^\w-]/g, '');
  const input = data.tool_input || {};
  const file = String(input.file_path || '');
  if (!sid || !file || SKIP_EXT.has(extname(file).toLowerCase())) return pass();

  let st;
  try { st = statSync(file); } catch { return pass(); }
  const key = (process.platform === 'win32' ? file.replace(/\\/g, '/').toLowerCase() : file)
    + `|${input.offset ?? ''}|${input.limit ?? ''}|${input.pages ?? ''}`;

  const dir = join(tmpdir(), 'claude-reread');
  const stateFile = join(dir, `${sid}.json`);
  let state = {};
  try { state = JSON.parse(readFileSync(stateFile, 'utf-8')) || {}; } catch { state = {}; }

  const now = Date.now();
  const prev = state[key];
  const same = prev && prev.mtimeMs === st.mtimeMs && prev.size === st.size;
  const recent = prev && now - prev.at < WINDOW_MS;
  let out = '{}';
  if (same && recent && !prev.denied) {
    state[key] = { ...prev, denied: true };
    out = JSON.stringify({
      hookSpecificOutput: {
        hookEventName: 'PreToolUse',
        permissionDecision: 'deny',
        permissionDecisionReason:
          'reread-guard: this file is unchanged since your Read of it earlier in this session ' +
          '(same range), so that content is still current - use it instead of reading again. ' +
          'If you no longer have it (e.g. after compaction), Read again: the next identical Read is allowed.',
      },
    });
  } else {
    state[key] = { mtimeMs: st.mtimeMs, size: st.size, at: now, denied: false };
  }
  try {
    mkdirSync(dir, { recursive: true });
    const tmp = `${stateFile}.${process.pid}.tmp`;
    writeFileSync(tmp, JSON.stringify(state));
    renameSync(tmp, stateFile);
  } catch { /* best effort */ }
  console.log(out);
}

try { main(); } catch { pass(); }
