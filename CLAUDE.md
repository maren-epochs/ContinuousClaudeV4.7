# Continuous Claude v4.7

Autonomous SDLC pipeline for Claude Code: 16 skills, 3 agents (`worker` builds one bounded step and writes a report JSON; `oracle` does external research; `second-opinion` diagnoses when stuck), 14 hooks, the fleet tools and the viz tools. This file holds the rules; reference detail loads on demand.

## Reference (Read the file when the task touches it)

| File | What is in it |
|------|---------------|
| `docs/harness/skills-and-hooks.md` | Every skill (trigger, role), the agents, every hook (event, what it does, filters), worktrees |
| `docs/harness/scripts-and-tools.md` | Makefile, readiness, sync_global, quick_install, apply_profile, register_hooks, tool bridges (validate_report, context_ledger, privacy_guard, exa/nia...), external tools (bloks, tldr, ouros) |
| `docs/harness/fleet.md` | fleet.py commands, data paths under `~/.claude/fleet`, memory guard, away jobs, close/open/screenshot |
| `docs/harness/visualization.md` | tools/viz modules (palette, recommend, style, export, artifact_page) |
| `docs/harness/ouros.md` | Ouros sandbox usage, functions, security policy |
| `harness/skills/<name>/SKILL.md` | The skill itself (the installed copy is rendered from it) |

## Rules

- Edit the repo, never the installed copies under `~/.claude` (harness-guard denies those writes and files a proposal). Install with `py -3.13 install/sync_global.py --apply`; hooks with `py -3.13 install/register_hooks.py`. Restart sessions to load changes
- Checks: `ruff check .`, `ruff format --check .`, `py -3.13 -m mypy`, `py -3.13 -m pytest -q -n auto` (~3.5 min; quick: `-m "not integration"` or the changed folder only; full suite before push). Hook tests: `bash .claude/hooks/test_<name>.sh`
- Long output (full test runs, builds, logs): `py -3.13 tools/run_quiet.py -- <command>` writes the whole output to a file and prints only the tail, counts and the file path; Read the file only when the tail is not enough
- Handoffs and memory copies live in `<project>/thoughts/shared/` (kept out of git by `.git/info/exclude`); `fleet.py record` maintains them
- Origin is public: no other project paths, private terms or session ids in tracked files (pre-commit `tools/privacy_guard.py`)
- `scripts/readiness.sh` runs in the foreground only. Never open `~/.claude/sessions/*.key`

## Who runs commands

Claude runs every command, push, sync and install itself. When Claude's own attempt is denied, ask with AskUserQuestion "Run <what it does>?" (A yes (Recommended), B no) and on a yes run it again: the click is the approval. Only if it is still denied, or needs the user's credentials or typing, hand over one `! ...` line naming the denial. After a denial, propose a narrow standing authorization (exact command, repo, task or path) with AskUserQuestion; queue an agreed one with `fleet.py grant add '<rule>' --reason '...'` and end the reply with `! py -3.13 ~/.claude/tools/fleet/fleet.py grant apply`. Credentials, live money, production data, force-push and history rewrites stay with the user.

Relayed questions are still questions: open questions from a subagent, a doc or another session are asked with AskUserQuestion in the same reply (A-D, recommended first), never passed on as a list.

## Architecture

Skills orchestrate, workers build, bloks cards carry knowledge, handoffs carry session state. Enforcement hierarchy: lint rule > type system > formatter > pre-commit hook > CI check > CLAUDE.md (last resort). Runtime folders: `continuum/autonomous/{task-id}/` (contract.json, plan.md, reports/, validation/), `continuum/research/{topic}/findings.md`, `thoughts/shared/handoffs/`.
