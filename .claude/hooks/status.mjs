#!/usr/bin/env node
/**
 * StatusLine hook — context %, git info, goal from handoffs, fleet summary.
 *
 * Shows: 145K 72% | main U:6 | Goal -> Current focus | fleet 3 live | 2 inbox | 1 alert
 * Critical: ! 160K 80% | main U:6 | Current focus
 *
 * Writes context percentage to temp file for auto-handoff-stop.mjs.
 */
import { readFileSync, writeFileSync, existsSync, statSync, readdirSync, unlinkSync, mkdirSync, renameSync } from 'fs';
import { execSync } from 'child_process';
import { join, resolve, basename } from 'path';
import { tmpdir, homedir } from 'os';

// Times shown and file names use America/New_York (EST/EDT), not the Windows zone
// (the laptop flips zones). Returns [YYYY-MM-DD, HH:MM:SS, offset like -04:00].
const HARNESS_TZ = 'America/New_York';
function harnessClock(date = new Date()) {
  const p = Object.fromEntries(new Intl.DateTimeFormat('en-CA', {
    timeZone: HARNESS_TZ, hourCycle: 'h23', timeZoneName: 'longOffset',
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit',
  }).formatToParts(date).map(x => [x.type, x.value]));
  const offset = p.timeZoneName.replace(/^GMT/, '') || '+00:00';
  return [`${p.year}-${p.month}-${p.day}`, `${p.hour}:${p.minute}:${p.second}`, offset];
}

function getSessionId(data) {
  const sid = typeof data.session_id === 'string' ? data.session_id : '';
  if (sid) return sid.slice(0, 8);
  return process.env.CLAUDE_SESSION_ID || String(process.ppid);
}

// Last API call's input tokens already include system prompt + tools, so no
// overhead is added (the old +45K double-counted). Prefer Claude Code's own
// used_percentage (same input-only formula). current_usage is null before the
// first call and right after /compact: pct 0 is written so a pre-compact value
// can't keep the stop guard tripped. No context_window at all: known=false.
function getContextInfo(data) {
  const ctx = data.context_window || {};
  const usage = ctx.current_usage;
  const rawSize = ctx.context_window_size;
  const size = Number.isFinite(rawSize) && rawSize > 0 ? rawSize : 200000;
  const total = typeof ctx.total_input_tokens === 'number' && ctx.total_input_tokens > 0
    ? ctx.total_input_tokens
    : usage ? (usage.input_tokens || 0)
      + (usage.cache_read_input_tokens || 0)
      + (usage.cache_creation_input_tokens || 0) : 0;
  const native = Number.isFinite(ctx.used_percentage);
  const pct = native
    ? Math.min(100, Math.floor(ctx.used_percentage))
    : Math.min(100, Math.floor(total * 100 / size));
  return { pct, display: `${(total / 1000).toFixed(1)}K`, known: data.context_window != null };
}

function writeContextPct(pct, data) {
  const sid = getSessionId(data);
  const tmp = tmpdir();
  const file = join(tmp, `claude-context-pct-${sid}.txt`);
  try {
    if (existsSync(file)) {
      try {
        const prev = parseInt(readFileSync(file, 'utf-8').trim(), 10);
        if (prev - pct > 10) {
          const ts = harnessClock().slice(0, 2).join(' ');
          const logFile = join(homedir(), '.claude', 'autocompact.log');
          writeFileSync(logFile, `${ts} | session:${sid} | ${prev}% -> ${pct}% (drop: ${prev - pct}%)\n`, { flag: 'a' });
        }
      } catch {}
    }
    writeFileSync(file, String(pct));
    // Cleanup old files ~1% of calls
    if (Math.random() < 0.01) {
      const cutoff = Date.now() - 3600000;
      for (const f of readdirSync(tmp).filter(n => n.startsWith('claude-context-pct-'))) {
        try { if (statSync(join(tmp, f)).mtimeMs < cutoff) unlinkSync(join(tmp, f)); } catch {}
      }
    }
  } catch {}
}

function getGitInfo(cwd) {
  try {
    // Single call: branch + staged/unstaged/untracked
    const out = execSync('git --no-optional-locks status --porcelain -b', {
      cwd, encoding: 'utf-8', stdio: 'pipe', timeout: 5000, windowsHide: true,
    });
    const lines = out.split('\n');
    let branch = '';
    if (lines[0] && lines[0].startsWith('## ')) {
      branch = lines[0].slice(3).split('...')[0];
      if (branch === 'No commits yet on master' || branch === 'No commits yet on main') branch = '(init)';
      else if (branch.length > 12) branch = branch.slice(0, 10) + '..';
    }
    let staged = 0, unstaged = 0, added = 0;
    for (let i = 1; i < lines.length; i++) {
      const l = lines[i];
      if (!l || l.length < 2) continue;
      const x = l[0], y = l[1];
      if (x === '?' && y === '?') { added++; continue; }
      if (x !== ' ' && x !== '?') staged++;
      if (y !== ' ' && y !== '?') unstaged++;
    }
    const counts = [];
    if (staged) counts.push(`S:${staged}`);
    if (unstaged) counts.push(`U:${unstaged}`);
    if (added) counts.push(`A:${added}`);
    if (counts.length) return `${branch} \x1b[33m${counts.join(' ')}\x1b[0m`;
    return `\x1b[32m${branch}\x1b[0m`;
  } catch { return ''; }
}

// Same root rule as pre-compact.mjs and the handoff skills: the project's own
// thoughts/shared/handoffs/ if it exists, else ~/.claude/handoffs/<project>/.
function findLatestHandoff(dir) {
  const local = join(dir, 'thoughts', 'shared', 'handoffs');
  const base = existsSync(local) ? local : join(homedir(), '.claude', 'handoffs', basename(resolve(dir)));
  if (!existsSync(base)) return null;
  const files = [];
  (function walk(d) {
    try {
      for (const e of readdirSync(d, { withFileTypes: true })) {
        const p = join(d, e.name);
        if (e.isDirectory()) walk(p);
        else if (e.name.endsWith('.yaml') || e.name.endsWith('.yml')) files.push(p);
      }
    } catch {}
  })(base);
  if (!files.length) return null;
  files.sort((a, b) => {
    const ta = (a.match(/(\d{4}-\d{2}-\d{2}_\d{2}-\d{2})/) || ['', '0'])[1];
    const tb = (b.match(/(\d{4}-\d{2}-\d{2}_\d{2}-\d{2})/) || ['', '0'])[1];
    return tb.localeCompare(ta);
  });
  return files[0];
}

function getContinuityInfo(dir) {
  let goal = '', now = '';
  const f = findLatestHandoff(dir);
  if (f) {
    try {
      const c = readFileSync(f, 'utf-8');
      const field = (name) => { const m = c.match(new RegExp(`^${name}:\\s*(.+?)$`, 'm')); return m ? m[1].trim().replace(/^["']|["']$/g, '') : ''; };
      goal = field('goal') || field('topic');
      now = field('now');
      if (!goal) { const m = c.match(/^# (.+?)$/m); if (m) goal = m[1].replace('Handoff:', '').trim(); }
    } catch {}
  }
  if (goal.length > 25) goal = goal.slice(0, 23) + '..';
  if (now.length > 30) now = now.slice(0, 28) + '..';
  return { goal, now };
}

// Fleet summary from ~/.claude/fleet/state.json (tools/fleet/schema.md), written by
// `fleet.py collect` (refreshed from auto-handoff-stop.mjs). Read only, never collects.
// Live = alive sessions; alerts counted on alive sessions plus machine_alerts (e.g.
// low memory), severity warn/error only (info = post-sync drift, question turns);
// Ask = alive sessions with a pending_ask object (checks.record_pending_ask), the current
// session (status input session_id vs sessions[].session_id) excluded.
// Grant = pending standing-permission grants in ~/.claude/fleet/grants.json (fleet.py grant
// add; the user runs `grant apply`), read live, shown even without state.json.
// '?' = older than 15 min or unknown age. Empty string when nothing to show.
const FLEET_STALE_MS = 15 * 60 * 1000;
const COUNTED = new Set(['warn', 'error']);
function countAlerts(list) {
  return Array.isArray(list) ? list.filter(a => a && typeof a === 'object' && COUNTED.has(a.severity)).length : 0;
}
function pendingGrants() {
  try {
    const q = JSON.parse(readFileSync(join(homedir(), '.claude', 'fleet', 'grants.json'), 'utf-8'));
    const list = q && Array.isArray(q.grants) ? q.grants : [];
    return list.filter(g => g && typeof g === 'object' && g.status === 'pending').length;
  } catch { return 0; }
}
// Account-wide usage for the auto-handoff-stop prepare check (/fleet prepare): the
// rate_limits.five_hour / seven_day reading Claude Code passes (Pro/Max, after the first
// response). Written atomically to ~/.claude/fleet/usage.json; any failure is ignored.
function writeUsage(data) {
  const rl = data && data.rate_limits;
  const five = rl && rl.five_hour;
  if (!five || !Number.isFinite(Number(five.used_percentage))) return;
  const seven = rl.seven_day || {};
  const out = {
    five_hour_pct: Number(five.used_percentage),
    five_hour_resets_at: Number(five.resets_at) || null,
    seven_day_pct: Number.isFinite(Number(seven.used_percentage)) ? Number(seven.used_percentage) : null,
    seven_day_resets_at: Number(seven.resets_at) || null,
    at: Date.now(),
  };
  try {
    const dir = join(homedir(), '.claude', 'fleet');
    mkdirSync(dir, { recursive: true });
    const tmp = join(dir, `.usage.json.${process.pid}.tmp`);
    writeFileSync(tmp, JSON.stringify(out));
    renameSync(tmp, join(dir, 'usage.json'));
  } catch {}
}

// Plan-aware default for the /fleet prepare threshold: 94% on Claude Max, 85% on Pro or
// plan unknown. FLEET_PREPARE_PCT overrides both.
// Reads only subscriptionType / rateLimitTier from ~/.claude/.credentials.json; never tokens.
function planPreparePct() {
  const env = Number(process.env.FLEET_PREPARE_PCT);
  if (env) return env;
  try {
    const o = JSON.parse(readFileSync(join(homedir(), '.claude', '.credentials.json'), 'utf-8')).claudeAiOauth || {};
    const plan = `${o.subscriptionType || ''} ${o.rateLimitTier || ''}`.toLowerCase();
    return plan.includes('max') ? 94 : 85;
  } catch { return 85; }
}

// "5h 29%" from rate_limits.five_hour: yellow from 75%, red with "!" from the /fleet
// prepare threshold (planPreparePct: 94% on Claude Max, 85% on Pro or plan unknown;
// FLEET_PREPARE_PCT overrides). Empty when Claude Code sends none.
function usageSegment(data) {
  const five = data && data.rate_limits && data.rate_limits.five_hour;
  const pct = Number(five && five.used_percentage);
  if (!five || !Number.isFinite(pct)) return '';
  const p = Math.floor(pct);
  const prepare = planPreparePct();
  if (p >= prepare) return `\x1b[31m! 5h ${p}%\x1b[0m`;
  if (p >= 75) return `\x1b[33m5h ${p}%\x1b[0m`;
  return `\x1b[32m5h ${p}%\x1b[0m`;
}

function getFleetInfo(selfId) {
  const grants = pendingGrants();
  let s;
  try { s = JSON.parse(readFileSync(join(homedir(), '.claude', 'fleet', 'state.json'), 'utf-8')); } catch { s = null; }
  if (!s || typeof s !== 'object' || Array.isArray(s)) return grants ? `fleet ${grants} grant` : '';
  const sessions = Array.isArray(s.sessions) ? s.sessions : [];
  const me = typeof selfId === 'string' && selfId ? selfId : null;
  let live = 0, alerts = 0, asks = 0;
  for (const x of sessions) {
    if (!x || typeof x !== 'object' || x.alive !== true) continue;
    live++;
    alerts += countAlerts(x.alerts);
    const pa = x.pending_ask;
    if (pa && typeof pa === 'object' && !Array.isArray(pa) && !(me && x.session_id === me)) asks++;
  }
  alerts += countAlerts(s.machine_alerts);
  const inbox = Number.isInteger(s.inbox_count) && s.inbox_count > 0 ? s.inbox_count : 0;
  const counts = [];
  if (live) counts.push(`${live} live`);
  if (inbox) counts.push(`${inbox} inbox`);
  if (grants) counts.push(`${grants} grant`);
  if (asks) counts.push(`${asks} ask`);
  if (alerts) counts.push(`${alerts} alert`);
  if (!counts.length) return '';
  const t = typeof s.generated_at === 'string' ? Date.parse(s.generated_at) : NaN;
  const stale = !Number.isFinite(t) || Date.now() - t > FLEET_STALE_MS;
  return `fleet${stale ? '?' : ''} ${counts.join(' | ')}`;
}

function findProjectRoot(start) {
  let cur = resolve(start);
  while (true) {
    if (existsSync(join(cur, '.git'))) return cur;
    const parent = resolve(cur, '..');
    if (parent === cur) break;
    cur = parent;
  }
  return start;
}

function main() {
  let data = {};
  try { data = JSON.parse(readFileSync(0, 'utf-8')); } catch {}
  if (!data || typeof data !== 'object') data = {};

  const cd = (data.workspace || {}).current_dir;
  let cwd = (typeof cd === 'string' && cd) || process.env.CLAUDE_PROJECT_DIR || '';
  if (!cwd) cwd = findProjectRoot(process.cwd());
  else if (!existsSync(join(cwd, '.git'))) cwd = findProjectRoot(cwd);

  const { pct, display, known } = getContextInfo(data);
  if (known && Number.isFinite(pct)) writeContextPct(pct, data);
  writeUsage(data);
  const git = getGitInfo(cwd);
  // Handoffs key on the launch dir (same as pre-compact's CLAUDE_PROJECT_DIR), not a cd'd subdir.
  const pd = (data.workspace || {}).project_dir;
  const { goal, now } = getContinuityInfo(mainCheckout((typeof pd === 'string' && pd) || cwd));

  const continuity = goal && now ? `${goal} -> ${now}` : now || goal;
  let ctx;
  if (pct >= 80) ctx = `\x1b[31m! ${display} ${pct}%\x1b[0m`;
  else if (pct >= 60) ctx = `\x1b[33m${display} ${pct}%\x1b[0m`;
  else ctx = `\x1b[32m${display} ${pct}%\x1b[0m`;

  const parts = [ctx];
  const usage = usageSegment(data);
  if (usage) parts.push(usage);
  if (git) parts.push(git);
  if (pct >= 80 && now) parts.push(now);
  else if (continuity) parts.push(continuity);
  const fleet = getFleetInfo(data.session_id);
  if (fleet) parts.push(fleet);

  process.stdout.write(parts.join(' | '));
}

main();

// A Claude Code worktree (<repo>/.claude/worktrees/<name>) belongs to <repo>: its
// handoffs live in the main checkout, which outlives the worktree.
function mainCheckout(dir) {
  const m = String(dir || '').split('\\').join('/').match(/^(.*?)\/\.claude\/worktrees\/[^/]+(?:\/.*)?$/);
  return m ? m[1] : dir;
}
