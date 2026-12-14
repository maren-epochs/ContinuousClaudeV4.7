---
description: Resume work from the newest handoff document (or a given path/ticket) with context analysis and validation - "resume from handoff", "pick up where we left off", "continue from last session", "load the handoff"
---

Resume work from handoff through interactive analysis. Handoffs contain critical context, learnings, next steps from previous sessions requiring full understanding before continuation.

**Parameter Handling:** If handoff path provided, immediately read document and linked research/plans under `thoughts/shared/plans` or `thoughts/shared/research` — no sub-agents for critical files. Handoff root `{H}`: `thoughts/shared/handoffs` in the project (inside a Claude Code worktree, `<repo>/.claude/worktrees/<name>`, read `<repo>/thoughts/shared/handoffs` of the main checkout); if it does not exist, `~/.claude/handoffs/{basename of the launch dir, $CLAUDE_PROJECT_DIR}` (older handoffs, and the home folder, `Documents` itself or a drive root). Auto-handoffs from pre-compact land there too, as `auto-handoff-*.md`. A copy of the project's memories is in `thoughts/shared/memory/`. If ticket number (ENG-XXXX) provided, list `{H}/ENG-XXXX/` contents. Zero files or missing directory: "Can't find handoff, please provide path." One file: proceed. Multiple files: use most recent by YYYY-MM-DD_HH-MM timestamp. No parameters: use the newest file (by mtime) under `{H}`, stating its path; if `{H}` is empty, respond with "I'll help resume from handoff. Which would you like? Tip: /resume-handoff path or /resume-handoff ENG-XXXX"

**Title line:** `fleet open` tabs start with the project name alone on the first line, then `/resume-handoff` (so phone chats are named after the project). A parameter that only matches the launch folder's name, or the prompt's first line, is that title: treat it as no parameter and do not search for a handoff by that name.

**Redacted handoffs:** `/create-handoff` redacts what it writes. If the file contains `<private:` placeholders, or you need a real path from it, read the output of `py -3.13 "$HOME/.claude/tools/privacy_guard.py" --restore <file>` instead (prints restored text, file unchanged; placeholders without a local key or term stay as-is). `~` in a path means the user's home directory and `<user>` the OS username; expand them before using a path.

**Index first (token budget):** read the handoff file itself, then only what the next step needs. Linked plans/research: read the one the `now:`/`next:` step names, not every link. No sub-agents, no repo-wide sweep. Typical cost: the handoff plus a few files, not the whole history.

**Cheap state check (one Bash call):** `git status --short`, `git log --oneline --since="<handoff date>"`, and an existence check of the files named in `now:`, `next:` and `dirty_files:`. Compare with `codebase_state` (branch, uncommitted changes, last commit). Read a file only when the next step edits it or the check shows it changed.

**Does it need more? Decide automatically, every resume.** Escalate to a deeper check when ANY of these is true (count them from the state check and the handoff; no question to the user):
- More than 3 commits since the handoff date that the handoff does not mention, or a different branch
- Uncommitted files that are not in `dirty_files`, or a file named in `now:`/`next:` is missing
- The handoff is older than 7 days
- `status: partial|blocked`, `outcome: FAILED|PARTIAL_MINUS`, or non-empty `blockers`/`hypotheses`
- The first next step touches code the handoff marks as failing or uncertain

Deeper check = verify only the items that tripped (read the changed files, `git log -p` for the unmentioned commits, the hypothesis evidence), and run the handoff's `test:` command through `py -3.13 ~/.claude/tools/run_quiet.py -- <command>` when it has one (skip `none`). Still no sub-agents and no sweep of everything listed. Nothing tripped = proceed on the cheap check. Also escalate when the user asks to "verify the handoff fully" (then the full check of every listed change). Whichever level ran, say it in one line with the reason, e.g. "Check: quick (0 of 5 signals)" or "Check: deeper (2 unmentioned commits, handoff 9 days old)".

**Next Session Prompt Priority:** If `next_session_prompt:` exists, present it: "Previous session left prompt: > {contents}", add the check line and anything found different, and ask "Shall I proceed or adjust?" On a yes, execute it using the rest of the handoff for context.

**No next_session_prompt:** Present a short synthesis: "Handoff from [date]: [goal]. Now: [now]. Check: [level, reason]. State: [matches / differs: what]. Next: [first 1-3 `next:` steps]. Shall I proceed with [first step] or adjust?"

**During the work:** if a step fails in a way the handoff did not predict, or the code contradicts the handoff's `mental_model`, stop trusting the handoff for that area: re-check it before continuing and say so.

**Resume Autonomous Session:** After confirmation, if `continuum/autonomous/` holds a session with pending milestones, resume it (the handoff provides the mental model, `/autonomous` drives execution). Otherwise do not offer `/autonomous` unless the next steps are a large multi-step build.

**Use the handoff's wisdom:** apply its `findings`, `decisions` and `failed` entries (avoid the recorded dead ends) without re-deriving them.
