# Skills, agents and hooks

Moved from the repo CLAUDE.md on 2026-12-09 so it loads only when needed.

## Skills

| Skill | Trigger | Role |
|-------|---------|------|
| `/autonomous` | Bounded implementation tasks | ASSESS → PLAN → PREMORTEM → PREPARE → EXECUTE → VALIDATE → EVOLVE |
| `/autonomous-research` | Open-ended research | Looping research pipeline via Ouros — EVOLVE loops back to PLAN |
| `/research` | Quick exploration | Single-pass Ouros REPL exploration |
| `/analyze-data` | "analyze this data", "explore this CSV", "plot" | load → explore → transform → visualize → report via Ouros sessions + `run_python` DS bridge |
| `/premortem` | Before implementation | Failure analysis gate — first-principles risk check |
| `/bootup` | Session start | Assess readiness, route to research/autonomous/review |
| `/review` | Code review | Structural + semantic review |
| `/create-handoff` | Session end | Serialize context for next session |
| `/resume-handoff` | Session start | Resume from handoff document |
| `/upgrade-harness` | Extend Ouros | Add new external functions to Ouros sandbox |
| `/visualize` | "chart", "plot", "dashboard", "visualize", "graph" | form → color → validate → style → render → look (Read the PNG); outputs static PNG/SVG, Artifact page, or Render site; data prep hands off to `/analyze-data` |
| `/fleet` | "fleet", "what are other projects doing", "harness inbox", "apply proposal" | Read-mostly view of every Claude Code session on the machine (alerts, collisions, drift, audit) + the harness inbox: show / apply (into the repo file, never the installed copy) / reject proposals, file cross-project lessons, `handoff-all` (asks every live session for a handoff via SendMessage, `handoffs --since` checks which landed), `away on\|off` + `questions` (question queue while away; clickable answers relayed to the asking session), `open` (picked projects as named tabs of one Windows Terminal window, each a fresh `/resume-handoff` session), `digest` (plain-language daily summary), `denials` (permission/classifier denials across every project) + `usage` (5-hour / 7-day usage saved by the status line) + `limits` (sessions stopped on the usage limit; `/fleet resume` sends them `resume` once reset; `/fleet prepare` wraps every session up before the limit, automatically at 94% on Max / 85% on Pro via the Stop hook) + `answer-box <tab>` (types the handoff request into a stuck session's question box, Windows Terminal + UI Automation) + `grant add|list|drop|apply` (standing-permission queue; the user runs `apply`; pending count in `report` and the statusline `N grant`), HTML dashboard (pending-questions notice; rewritten by every `collect`, reloads itself every 2 min); all via `tools/fleet/fleet.py` |
| `/changelog` | "changelog", "release notes", "what changed since" | `git log --no-merges` between two refs (named ref/date, else newest tag, else the share snapshot `source_sha`) -> markdown grouped by conventional-commit type, one plain line per change with its short sha; stdout or a named file |
| `/six-pager` | "six-pager", "6-pager", "narrative memo", "Amazon-style memo", "OP1", "decision memo" | Amazon-style narrative memo (operating plan, decision or new initiative) plus the silent-reading meeting background and agenda; frames the runner-up, deciding comparison and key assumption first, computes every figure in a `<slug>-figures.py` ledger, drafts once, checks with `scripts/check_memo.py` (length, stray bullets, weasel words, long sentences, numbers not traceable to inputs or ledger), one fix round; about ten tool calls |

## Agents

| Agent | Role |
|-------|------|
| `worker` | Executes atomic tasks — full autonomy over implementation. `model: claude-opus-5-5` (pinned; independent of the session model), `effort: high`, `maxTurns: 60`; frontmatter Stop hook validates its report |
| `oracle` | External research — docs, APIs, best practices |

## Hooks (all .mjs — cross-platform)

| Hook | Event | What it does |
|------|-------|-------------|
| `status.mjs` | statusLine | Context % (Claude Code's `used_percentage`, no added overhead), 5-hour usage (`5h N%`, yellow from 75%, red at the `/fleet prepare` threshold; saved to `~/.claude/fleet/usage.json`), git info, goal from handoffs |
| `tldr-read.mjs` | PreToolUse:Read | Injects structural nav map for large code files, truncates (mtime cache; `tldr-shim.mjs` serves cold reads, autostart via `TLDR_READ_SHIM_AUTOSTART=1`) |
| `reread-guard.mjs` | PreToolUse:Read | Denies once an identical repeat Read (same file, same offset/limit, unchanged mtime and size) within 20 min in the same session, saying the earlier content is still current; the next identical Read passes, so a session that lost the content (compaction) is never blocked twice. State in `<tmp>/claude-reread/<session>.json`; `REREAD_GUARD=0` disables, `REREAD_WINDOW_MIN` sets the window; skips images, PDFs, notebooks; fails open |
| `post-edit-diagnostics.mjs` | PostToolUse:Edit\|Write\|MultiEdit\|Update | Lint after edits; Python via ruff direct (E9/F63/F7/F82/syntax = error), others via tldr |
| `pre-compact.mjs` | PreCompact | Auto-handoff before context compaction; redacted before writing (home -> `~`, private terms -> reversible `<private:XXXXXXXX>` placeholders keyed by `~/.claude/privacy-key`) via the shared library `privacy-redact.mjs` (port of `privacy_guard.redact`) |
| `auto-handoff-stop.mjs` | Stop | Blocks at 85% context to force handoff; falls back to transcript usage when no statusline ran (headless). At the prepare threshold of the 5-hour usage limit (94% on Claude Max, 85% on Pro or plan unknown, from `subscriptionType`/`rateLimitTier` in `~/.claude/.credentials.json`; `FLEET_PREPARE_PCT` overrides; reading from `~/.claude/fleet/usage.json` written by status.mjs) blocks each session once per window to wrap up and hand off; the first is told to run `/fleet prepare all` |
| `handover-check.mjs` | Stop | Blocks a final reply that hands the user a task Claude could do ("if you send", "can you run", "send me a screenshot", "you'll need to run"...; quoted text and code ignored), once per turn, telling Claude to do it first (screen: `fleet.py screenshot`). A reply naming a denial with a `! ` line passes; `stop_hook_active` passes; `HANDOVER_CHECK=0` disables; fails open |
| `worker-report-check.mjs` | PostToolUse (settings, unfiltered - the hook self-filters on `reports/*.json` paths, ~80ms otherwise) + SubagentStop (worker frontmatter) | Validates report JSON with `tools/validate_report.py`; PostToolUse feedback reaches a running worker on Edit and Write (verified live; a settings `if: Edit(...)` filter matched Edit only, so it was removed), SubagentStop is a late second check. VALIDATE's schema gate stays binding |
| `session-start.mjs` | SessionStart (registered for `compact`) | After compaction: injects the newest handoff from the handoff root. startup/clear bloks injection available but not registered (~2K tokens/session) |
| `harness-guard.mjs` | PreToolUse:Write\|Edit\|MultiEdit\|NotebookEdit\|Bash\|PowerShell (unfiltered) | Denies writes to installed harness files listed in `~/.claude/.ccv47-manifest.json` (file tools and shell write targets: redirects incl. `>&file`, tee, cp/mv/install/ln/rsync, dd, sed/perl -i, truncate, curl/wget, tar/unzip/7z/Expand-Archive extraction, PowerShell writers incl. StreamWriter, nested `bash -c`/`pwsh -Command`/`cmd /c`/`env -S`, wrapper commands; glob, directory and recursive copies; case, `/c/`, `~`, 8.3, realpath and symlinked-dir spellings normalized in the hook; at most 5 proposals per call) and saves the intended change as a proposal in `~/.claude/harness-inbox/`; kept paths allowed; fails open before a managed target is identified. Unfiltered because a live check (CLI 2.1.293) showed a `Write(~/...)` `if` filter misses 8.3 short-name spellings |
| `ask-queue.mjs` | PreToolUse:AskUserQuestion | Only while away mode is on (`~/.claude/fleet/away`, `fleet.py away on\|off`): denies the question box and queues the questions in `~/.claude/fleet/questions/<session_id>.json`, so the session keeps working and can read messages; it lists them in its reply. Answer there (`fleet.py answer`) or from `/fleet questions` (clickable boxes, relayed by SendMessage). Away off = boxes as usual. Fails open |
| `fleet-audit.mjs` | PostToolUse:Bash\|PowerShell (unfiltered) | Appends risky shell commands (force-push, history rewrite, hard reset, recursive delete, settings edit, global install) to `~/.claude/fleet/audit.jsonl`, secrets and private terms redacted; never blocks |

Registration lives in `~/.claude/settings.json` (absolute paths, per-extension `if` filters); template: `install/settings.template.json`. The fleet hooks (harness-guard, fleet-audit, ask-queue) are added by `py -3.13 install/register_hooks.py` (Claude runs it; hand over only if denied). Tests: `.claude/hooks/test_*.sh`.

**Project record (all handoff readers/writers):** everything needed to return to a project lives in its folder. Handoffs: `<project>/thoughts/shared/handoffs/`, created by create-handoff and pre-compact when missing; readers fall back to `~/.claude/handoffs/<project-dir-basename>/` when it does not exist (older handoffs, and the home folder, `Documents` itself or a drive root, which are not projects). `fleet.py record [--all]` (`tools/fleet/record.py`; create-handoff runs it, `collect` runs it for every project at most every 30 min) creates the folder, copies the project's memories to `thoughts/shared/memory/` (Claude Code still reads the originals in `~/.claude/projects`) and keeps `thoughts/` on this PC through `.git/info/exclude`; a repo that already commits its handoffs keeps doing so, and only the memory copy is excluded. Temp folders are not projects.
