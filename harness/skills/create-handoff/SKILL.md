---
description: Create handoff document for transferring work to another session
---

Handoffs transfer mental model to fresh sessions. Cardinal sin: forcing next instance to re-discover what you know.

Handoff root `{H}`: `thoughts/shared/handoffs` in the project (launch dir, $CLAUDE_PROJECT_DIR) (inside a Claude Code worktree, `<repo>/.claude/worktrees/<name>`, the project is `<repo>`, the main checkout: handoffs go there so they outlive the worktree); create it when missing, so each project folder holds everything needed to return to it. Exception: when the launch dir is the home folder, `Documents` itself or a drive root, use `~/.claude/handoffs/{basename}`. Pre-compact uses the same rule.

**Project record (fail-open):** after writing and redacting, run `py -3.13 ~/.claude/tools/fleet/fleet.py record` from the project root. It creates the folder if needed, keeps `thoughts/` out of git through the local `.git/info/exclude` (a repo that already commits its handoffs keeps doing so; only the memory copy is excluded there) and copies the project's memories to `thoughts/shared/memory/`. If it fails, say so in one line and continue.

First determine session folder from existing handoffs: `ls -td {H}/*/ 2>/dev/null | head -1 | xargs basename`. Returns most recent folder name (e.g., `open-source-release`). Use this name, or `general` if none exist.

Create file at `{H}/{session-name}/YYYY-MM-DD_HH-MM_description.yaml` using today's date/time in America/New_York (EST/EDT, whatever zone Windows is set to: `py -3.13 -c "import datetime,zoneinfo;print(datetime.datetime.now(zoneinfo.ZoneInfo('America/New_York')).strftime('%Y-%m-%d_%H-%M'))"`; the same date goes in `date:`) and brief kebab-case description.

**Context ledger (fail-open):** before writing, run `py -3.13 tools/context_ledger.py --json` from the project root with no `--session` argument (the tool defaults to the newest transcript in the cwd slug folder under `~/.claude/projects/`). From the JSON take `peak_context` and `skills` (`{label: {delta, ...}}`). Peak % = `peak_context / window`, window = 1000000 if `peak_context > 200000` else 200000 (same rule as `.claude/hooks/auto-handoff-stop.mjs`); show peak tokens in K. Rank skills by `delta` descending, keep the top three, drop `(none)`. Write the result as `context:` in `codebase_state`, e.g. `context: "peak 48% (96K) | autonomous +41K, resume-handoff +22K, premortem +6K"`. If `tools/context_ledger.py` is absent (user repos), no transcript is found, or the command exits non-zero, write `context: unknown` and continue — never block the handoff on this step. Worker (subagent) tokens are not in the main transcript and are excluded. The live skill under `~/.claude/skills` is rebuilt from this file by `py -3.13 install/sync_global.py --apply` after commit.

**Redact (fail-open):** after writing the file, run `py -3.13 "$HOME/.claude/tools/privacy_guard.py" --redact <file>` (the installed copy, so it works in every project; in this repo `tools/privacy_guard.py` is the same tool). It rewrites the file in place: home prefix -> `~`, OS username -> `<user>`, each private term -> `<private:XXXXXXXX>` (keyed HMAC; key `~/.claude/privacy-key`, created on first use; `/resume-handoff` reverses it with `--restore`). If the tool is absent, has no `--redact` (installed copy older than the repo: argparse exits 2), or exits non-zero, keep the handoff as written and say so in one line of the reply: `Handoff not redacted: <reason>` — reason = `privacy_guard.py --redact unavailable (sync the harness: install/sync_global.py --apply)` for an absent tool or exit 2 with `unrecognized arguments`, else the last stderr line (it names the key path, never the key). Not silent, but never block the handoff on this step.

**Learn from corrections (before writing):** scan this session for the user correcting Claude: "no", "wrong", "I said", "again", "that's not what I asked", an undone change, a rejected approach, or a rule restated. For each, decide in one line whether it is durable (a preference, a fact about the project or user, a recurring mistake) or a one-off. Durable ones: update the memory that already covers it, or save a new `feedback` memory (rule, then **Why:** and **How to apply:**) and its MEMORY.md line, at the literal scope the user gave, never widened. A memory the user contradicted this session: fix it or delete it. Record each in the handoff's `corrections:` list with what was done (`saved <name>`, `updated <name>`, `deleted <name>`, `one-off`). None: `corrections: []`. No question to the user unless the scope is unclear.

Use EXACTLY this YAML format — `goal:` and `now:` fields appear in statusline and must be named precisely:

```yaml
---
session: {session-name from ledger}
date: YYYY-MM-DD
status: complete|partial|blocked
outcome: SUCCEEDED|PARTIAL_PLUS|PARTIAL_MINUS|FAILED
---

# ── STATUSLINE (REQUIRED — parsed by hooks) ──────────────────────
goal: {What this session accomplished - shown in statusline}
now: {What next session should do first - shown in statusline}
test: {Command to verify this work, e.g., pytest tests/test_foo.py}

# ── MENTAL MODEL (REQUIRED) ──────────────────────────────────────
mental_model: |
  {3-10 lines explaining how the system ACTUALLY works as you discovered
  during this session. Include non-obvious behaviors, execution order, real
  data flow, surprises. Example: "Hook system runs PreToolUse before
  permission checks. Order: PreToolUse hooks → permission check → tool
  execution → PostToolUse hooks. Hooks dir .claude/hooks/dist/ contains
  compiled JS — TS source in .claude/hooks/src/ needs npm run build."}

# ── CODEBASE STATE (REQUIRED) ────────────────────────────────────
codebase_state:
  builds: true|false
  tests_passing: {N}/{total}
  test_command: {e.g., cargo test -p tldr-cli}
  pre_existing_failures: [{any failures NOT from this session}]
  uncommitted_changes: true|false
  branch: {current branch}
  dirty_files: [{modified/staged files relevant to this work}]
  warnings: {known warnings to ignore, or "clean"}
  context: {from context ledger step, e.g. "peak 48% (96K) | autonomous +41K, resume-handoff +22K, premortem +6K", or unknown}

# ── WHAT WAS DONE ────────────────────────────────────────────────
done_this_session:
  - task: {completed task}
    files: [{file1.py}, {file2.py}]
  - task: {second completed task}
    files: [{file3.py}]

# ── DECISIONS (capture WHY) ──────────────────────────────────────
decisions:
  - name: {decision_name}
    chose: {what was chosen}
    over: [{rejected alternatives}]
    because: {actual reason — constraints, user preference, technical}
    constraint: {non-negotiable constraint if any}

# ── FINDINGS (tiered by importance) ──────────────────────────────
findings:
  critical:
    - {thing next instance MUST know or they'll waste time}
  useful:
    - {helpful context that saves time}
  fyi:
    - {nice-to-know background}

# ── CORRECTIONS (learned this session) ───────────────────────────
corrections:
  - {what the user corrected} -> {saved|updated|deleted <memory name> | one-off}

# ── APPROACHES ───────────────────────────────────────────────────
worked: [{approaches that worked}]

failed:
  - attempted: {what you tried}
    root_cause: {real reason it didn't work}
    avoid: {what class of approaches to skip}
    use_instead: {what to do instead if known}

# ── TRAJECTORY (include if task evolved) ─────────────────────────
trajectory:
  started_as: {original request/framing}
  evolved_to: {what it became after discussion/discovery}
  scoped_to: {final agreed scope}
  user_approved_scope: true|false

# ── USER INTENT (include when non-obvious) ───────────────────────
user_intent: |
  {Real context behind request. E.g., "Preparing for demo — visual polish
  matters more than architecture" or "Exploring viability — be ready to
  pivot entirely" or "User prefers minimal changes over full refactor."}

# ── HYPOTHESES (REQUIRED when status: partial|blocked) ───────────
hypotheses:
  - status: active|confirmed|ruled_out
    claim: {what you think is happening}
    evidence: [{supporting observations}]
    next_test: {what to try next to confirm/deny}

# ── BLOCKERS & QUESTIONS ─────────────────────────────────────────
blockers: [{blocking issues}]
questions: [{unresolved questions for next session}]

# ── NEXT STEPS ───────────────────────────────────────────────────
next:
  - {specific step with file paths, function names, line numbers}
  - {second step}

# ── NEXT SESSION PROMPT (REQUIRED) ───────────────────────────────
next_session_prompt: |
  {Write as if you're the user talking to fresh Claude instance.
  3-15 lines, direct and specific. Example:

  "Continue implementing CSV export in src/export/csv.rs. Struct
  CsvWriter defined at line 42 but write_row() is stub. Use same
  pattern as JsonWriter in src/export/json.rs:58-90. Tests in
  tests/export_csv.rs — 3 of 7 passing. Remaining 4 need write_row()
  to work. Run `cargo test -p export` to verify. Don't change public
  API — agreed with user in previous session."}

# ── FILE MANIFEST ────────────────────────────────────────────────
files:
  created: [{new files}]
  modified: [{changed files}]
```

**Section Requirements by Status:** `goal:`/`now:`/`mental_model:`/`codebase_state:` always required. `done_this_session:` required unless blocked with no progress. `findings:` required for complete, optional for partial/blocked. `hypotheses:` required for partial/blocked, skip for complete. `trajectory:`/`user_intent:` when non-obvious. `next_session_prompt:` always required.

**Quality Gates:** Mental model test — would fresh instance avoid your first 20 minutes of mistakes? Decision test — could they judge validity if circumstances changed? Dead end test — would they avoid the failure class, not just exact attempt? Intent test — could they continue without clarifying questions? State test — could they start coding in 30 seconds? Prompt test — is next_session_prompt immediately actionable?

**Guidelines:** More information beats less. Be thorough and precise with both high-level objectives and low-level details. Avoid large code blocks — use file:line references like `src/auth.ts:42-68 (validateToken)`. Mental model IS the handoff — everything else is metadata. Be explicit about implicit knowledge.
