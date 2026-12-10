---
name: verify-before-done
description: Check work before calling it done - use whenever about to say a change is done, fixed, working, passing, ready or shipped, before committing or pushing, and before closing a task after editing code, config or scripts
---

Claim only what a check you ran this turn shows. "It should work" is not done.

1. **Pick the narrowest real check** for what changed: the tests for that file or folder, the linter and type checker on the changed files, a build, or running the changed script or command once with a harmless input (`--dry-run`, `--help`, a sample file). A config change: load it the way the program does. A hook: pipe a sample event into it.
2. **Run it**; long output through `py -3.13 ~/.claude/tools/run_quiet.py -- <command>` (failures, tail and the log path only).
3. **Read the result**, not just the exit code: the right tests ran (count > 0), the change is exercised, no new warnings.
4. **Fix and re-run** until it passes. A failure that existed before your change: say so with the evidence (same failure on the unchanged code), do not hide it.
5. **Report with evidence** in one line: what ran and what it showed ("pytest tools/fleet: 568 passed"). If nothing could be checked (needs live money, production, the user's login or hardware), say "untested" and why, and what would check it.

Never: claim tests pass without running them in this turn, count a skipped or zero-test run as a pass, or widen the claim beyond what was checked ("fixed" when only the lint passed). The `verify-gate` Stop hook blocks a turn once when code changed with no check after the last edit; this skill is how to satisfy it properly.
