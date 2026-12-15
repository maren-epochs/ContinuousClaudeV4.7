# Scripts, tool bridges and external tools

Moved from the repo CLAUDE.md on 2026-12-09 so it loads only when needed.

## External Tools (optional, on PATH)

| Tool | What it does |
|------|-------------|
| [bloks](https://github.com/maren-epochs/bloks) (fork; upstream archived) | Library knowledge cards — API docs, taste, corrections |
| [tldr](https://github.com/parcadei/tldr-code) | Token-efficient code analysis (AST, call graphs, diagnostics) |
| [ouros](https://github.com/parcadei/ouros) | Sandboxed Python REPL with fork/save/resume |
| [fastedit](https://github.com/parcadei/fastedit) | Fast code editing via merge model (`pip install fastedits`). Not registered: its hook denies Edit in favor of a `fast_edit` MCP server, and it targets Apple-Silicon MLX |

## Scripts

- `Makefile` — `setup` (`install/setup_deps.py`: requirements.lock, then plotly-resampler `--no-deps`; Playwright Chromium; pre-commit hook), `test` (pytest + `.claude/hooks/test_*.sh` + `scripts/test_readiness.sh`), `lint`, `format`, `typecheck`, `readiness`, `sync` (writes `~/.claude`). POSIX sh recipes (Git Bash); `PYTHON=` overrides `py -3.13`. Without make: `pwsh install/setup.ps1 -Setup -Test -Lint -Format -Typecheck -Readiness` (no sync switch)
- `scripts/readiness.sh` — assess project health (27 criteria, 5 levels); a failed tldr sub-analysis is SKIP with a reason, never a fabricated pass. Run it in the FOREGROUND: background shells get reaped under memory pressure (its tldr jobs peak ~0.1 GB, ~30-50 s). tech_debt scans a copy of tracked source minus test files (user decision; other tldr checks still scan tests); `file_grep` passes grep flags before the file arg; `harness/skills/*/SKILL.md` counts as skills. Tests: `scripts/test_readiness.sh`
- `scripts/readiness-fix.sh` — auto-remediate readiness gaps
- `scripts/skill_ab.py` — A/B with real headless `claude -p` runs on Windows, graded by script from the stream-json trace (real billed runs). Skill mode: cases under `harness/skills/<skill>/evals/`, arms `with` (Claude decides), `forced` (told to load it), `without`. `--hooks`: verify-gate and stuck-check on vs off, also over `evals/<group>/<case>/` (`verify-gate`, `debugging`); rows record `gate_fired`/`stuck_fired`. `--case`, `--runs`, `--jobs`, `--out`
- `install/sync_global.py` — repo -> `~/.claude` install (dry run default, `--apply` writes with backups); `<target>/.ccv47-keep` (untracked, one install-relative path per line, `#` comments) pins paths it never writes, shown as `keep    <path>`; `--apply` also writes `<target>/.ccv47-manifest.json` (installed path -> repo path + sha256), which harness-guard and fleet drift read
- `install/quick_install.ps1` — one-step Windows install for a new user (checks/installs Python 3.13 and Node 18+ via winget, setup_deps + Playwright Chromium, `sync_global.py --apply`, `register_hooks.py --all`); idempotent, PowerShell 5.1+
- `install/apply_profile.py` — shared profile run by quick_install (`-SkipProfile` skips): adds `install/profile/settings.profile.json` keys missing from `~/.claude/settings.json` (auto mode, opus, thinking/output tokens, autocompact 90, autoContinueAtUsageLimit; never overrides a set value; backup first) and the working-style rules (`install/profile/CLAUDE.profile.md`) as a marked block in `~/.claude/CLAUDE.md` (rerun replaces only the block). Skipped where `~/.claude/.ccv47-no-profile` exists (the maintainer's PC)
- `install/check_setup.ps1` — read-only check of everything the harness and the recommended plugins need (programs, Chrome/Edge/Brave + Claude in Chrome, GitHub token, harness hooks, shortcut, plugins); prints the install command for each missing item
- `install/desktop_launcher.ps1` — "epoch harness" desktop shortcut: Windows Terminal profile (fragment `EpochHarness\epoch-harness.json`) running `fleet.py open --all --profile "epoch harness"` from `~/.claude/launcher/`; run by quick_install (`-NoShortcut` skips) and by `Create-Epoch-Shortcut.cmd` (existing installs). `-Desktop` overrides the target folder (tests)
- `install/register_hooks.py` — Claude runs it (hand over only if denied), idempotent: adds harness-guard (PreToolUse) and fleet-audit (PostToolUse) to `~/.claude/settings.json` (`--settings PATH`) as absolute `node "<home>/.claude/hooks/<x>.mjs"` commands, backup `settings.json.bak-<ts>-register-hooks` first, `--dry-run` prints the diff; never duplicates, keeps all other keys, order, indent and EOL; refuses without Node 18+ or the installed hook files. `--all` registers every hook in `install/settings.template.json` plus the status line (fresh installs). Exit 0 done / 1 refused

## Tool Bridges (in tools/)

- `ouros_harness.py` — Ouros REPL bridge with exa_search, nia_search, llm_call, agent_call (`--max-turns` default 25)
- `validate_report.py` — worker report + contract.json schema check (stdlib); VALIDATE gates on it
- `context_ledger.py` — per-span / per-skill main-context token ledger from a session transcript (stdlib; `--json`, `--session <id>` (must resolve inside this project's transcript folder, else exit 2), default = newest transcript for cwd); create-handoff writes its summary as `context:`
- `exa_search.py` — web search (requires EXA_API_KEY in .env)
- `nia_docs.py` — documentation search (requires NIA_API_KEY in .env)
- `api_common.py` — shared aiohttp HTTP layer (request, SSE lines, .env key, headers) for exa_search/nia_docs
- `privacy_guard.py` — pre-commit hook: rejects user-home paths, the OS username, UUID-shaped ids and every term in the untracked `.git/info/privacy-terms`; reviewed false positives in `.privacy-allow`; `--redact FILE...` rewrites in place with reversible placeholders, `--restore FILE` prints the original (key `~/.claude/privacy-key`)
- `lock_requirements.py` — regenerates root `requirements.lock` (pyproject closure pinned to the installed env, no network); `--check` exits 1 when stale
- `_testing.py` — shared unittest helpers (module loader, async runner, fake aiohttp); not collected

Python checks (config in `pyproject.toml`; `tools/viz/validate_palette.py` is vendored and excluded): `ruff check .`, `ruff format --check .`, `py -3.13 -m mypy`, `py -3.13 -m pytest -q -n auto` (pytest-xdist, dev group; every `tools/**/test_*.py` + `install/test_*.py` unittest suite, plus `tests/integration/`, marker `integration`; ~3.5 min parallel on 8 cores, ~7.5 min without `-n`, the hook suites ~3 min of it; quick run `-m "not integration"`), `py -3.13 -m coverage run -m pytest -q && py -3.13 -m coverage report`.
