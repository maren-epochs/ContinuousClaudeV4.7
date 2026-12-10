#!/usr/bin/env python3
"""Run one planned Claude task unattended in its own git worktree; leave a branch and a report.

``py -3.13 ~/.claude/tools/fleet/away_task.py --cwd <repo> --name <slug> --prompt-file <file>``

Meant to be queued with ``fleet.py job add`` so the memory guard starts it while the
user is away. Steps:
1. ``git worktree add -b away/<slug>-<stamp> <repo>/.claude/worktrees/<same>`` from HEAD,
   copying the untracked files listed in ``<repo>/.worktreeinclude`` (e.g. ``.env``)
2. ``claude -p`` in that worktree with the task plus fixed rules: commit on this
   branch only, never push, merge, deploy or touch live money or production data,
   run the checks, and write the report file
3. Prints the branch, its commits and diffstat against the starting commit, the
   report path and the run's cost, and writes the same to the job log

The worktree and branch stay for review: merge, or delete with ``git worktree remove``
and ``git branch -D``. Nothing is pushed. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

RULES = """
---
You are working unattended (the user is away) in a git worktree on branch {branch}.
Rules: commit your work on this branch with clear messages; never push, merge, rebase
other branches, deploy, publish, send messages, or touch anything involving live money,
orders or production data; do not ask questions (no one will answer): when a decision
is needed, take the safest reversible option and record the question. Run the checks
for what you change (tests, lint, a direct run). Finish by writing the report
{report} (create the folder): what you did, the commits, the checks run and their
results, what is unfinished, and open questions for the user as A-D options with a
recommendation. Keep the report under 60 lines.
"""


def _run(
    cmd: list[str], cwd: Path, timeout: float | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout,
        check=False,
    )


def slug(text: str) -> str:
    """Lowercase letters, digits and hyphens, at most 30 chars."""
    return re.sub(r"[^a-z0-9-]+", "-", text.lower()).strip("-")[:30] or "task"


def copy_includes(repo: Path, tree: Path) -> list[str]:
    """Copy untracked files named in ``.worktreeinclude`` (plain relative paths)."""
    spec = repo / ".worktreeinclude"
    copied: list[str] = []
    if not spec.is_file():
        return copied
    for line in spec.read_text(encoding="utf-8").splitlines():
        rel = line.strip()
        if not rel or rel.startswith("#") or ".." in Path(rel).parts:
            continue
        src = repo / rel
        if src.is_file():
            (tree / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, tree / rel)
            copied.append(rel)
    return copied


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: 0 when claude finished, 1 on setup failure, else claude's code."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cwd", type=Path, required=True, help="git repo to work on")
    ap.add_argument("--name", required=True, help="short task name (branch and report)")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--prompt-file", type=Path)
    src.add_argument("--prompt")
    ap.add_argument("--model", default="claude-opus-5-5")
    ap.add_argument("--max-turns", type=int, default=80)
    ap.add_argument("--dry-run", action="store_true", help="print the plan only")
    a = ap.parse_args(argv)

    repo = a.cwd.resolve()
    if _run(["git", "rev-parse", "--is-inside-work-tree"], repo).returncode != 0:
        print(f"away_task: not a git repo: {repo}", file=sys.stderr)
        return 1
    task = (
        a.prompt if a.prompt is not None else a.prompt_file.read_text(encoding="utf-8")
    )
    name = f"{slug(a.name)}-{time.strftime('%m%d-%H%M')}"
    branch = f"away/{name}"
    tree = repo / ".claude" / "worktrees" / name
    report = repo / "thoughts" / "shared" / "away" / f"{name}.md"
    base = _run(["git", "rev-parse", "HEAD"], repo).stdout.strip()
    prompt = (
        task.rstrip() + "\n" + RULES.format(branch=branch, report=report.as_posix())
    )
    claude = shutil.which("claude") or "claude"
    cmd = [
        claude,
        "-p",
        prompt,
        "--model",
        a.model,
        "--max-turns",
        str(a.max_turns),
        "--output-format",
        "json",
    ]
    if a.dry_run:
        print(f"worktree: {tree}\nbranch: {branch} from {base[:8]}\nreport: {report}")
        print("command: claude -p <task + rules> " + " ".join(cmd[3:]))
        return 0

    made = _run(["git", "worktree", "add", "-b", branch, str(tree), base], repo)
    if made.returncode != 0:
        print(
            f"away_task: git worktree add failed: {made.stderr.strip()}",
            file=sys.stderr,
        )
        return 1
    copied = copy_includes(repo, tree)
    started = time.time()
    try:
        done = _run(cmd, tree, timeout=None)
    except OSError as exc:
        print(f"away_task: cannot start claude: {exc}", file=sys.stderr)
        return 1
    cost = ""
    try:
        result = json.loads(done.stdout)
        cost = f"${result.get('total_cost_usd', 0):.2f}, {result.get('num_turns', '?')} turns"
    except (ValueError, AttributeError):
        cost = "unknown (no JSON result)"
    commits = _run(
        ["git", "log", "--oneline", f"{base}..{branch}"], repo
    ).stdout.strip()
    stat = _run(["git", "diff", "--stat", f"{base}..{branch}"], repo).stdout.strip()
    lines = [
        f"away task {name}: claude exit {done.returncode}, {time.time() - started:.0f}s, cost {cost}",
        f"branch {branch} in {tree} (from {base[:8]}); nothing pushed",
        f"copied into worktree: {', '.join(copied) or 'nothing'}",
        "commits:",
        commits or "  (none)",
        stat,
        f"report: {report}"
        + ("" if report.is_file() else " (MISSING: read the job log)"),
        f"review: git -C {repo} diff {base[:8]}..{branch}; remove: git -C {repo} worktree remove {tree}",
    ]
    if done.returncode != 0:
        lines.append("stderr tail: " + done.stderr.strip()[-800:])
    print("\n".join(line for line in lines if line))
    return done.returncode


if __name__ == "__main__":
    raise SystemExit(main())
