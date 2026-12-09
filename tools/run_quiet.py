#!/usr/bin/env python3
"""Run a command, keep its full output in a file, print only what matters.

``py -3.13 tools/run_quiet.py [--tail N] [--keep K] -- <command> <args>``

Writes stdout+stderr to ``<temp>/claude-run-quiet/<time>-<name>.log`` and prints:
the failure lines (FAILED/ERROR/Traceback/error:, at most ``--keep``), the last
``--tail`` lines, the line count, the exit code and the log path. Exits with the
command's exit code. No shell: for pipes or chaining, run a script. Stdlib only.

Why: tool output enters the context in full; a test or build run can be tens of
thousands of tokens, and the summary plus a path is usually enough.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

FAIL_RE = re.compile(r"FAILED|ERROR|Traceback|\berror[:\[]|\bfailed\b", re.IGNORECASE)


def log_dir() -> Path:
    """``<temp>/claude-run-quiet``, created when missing."""
    d = Path(tempfile.gettempdir()) / "claude-run-quiet"
    d.mkdir(parents=True, exist_ok=True)
    return d


def summarize(lines: list[str], tail: int, keep: int) -> list[str]:
    """Failure lines outside the tail (at most ``keep``), then the last ``tail`` lines."""
    head_part = lines[:-tail] if tail else lines
    fails = [ln for ln in head_part if FAIL_RE.search(ln)]
    out: list[str] = []
    if fails:
        out.append(f"--- failure lines before the tail ({len(fails)}) ---")
        out += fails[:keep]
        if len(fails) > keep:
            out.append(f"... {len(fails) - keep} more in the log")
    if tail:
        out.append(f"--- last {min(tail, len(lines))} lines ---")
        out += lines[-tail:]
    return out


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; returns the command's exit code (127 when it cannot start)."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tail", type=int, default=30)
    ap.add_argument("--keep", type=int, default=20)
    ap.add_argument("command", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        ap.error("no command given (put it after --)")
    name = re.sub(r"[^\w.-]+", "_", Path(cmd[0]).name)[:40]
    log = log_dir() / f"{time.strftime('%Y%m%d-%H%M%S')}-{name}.log"
    started = time.perf_counter()
    try:
        done = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            check=False,
        )
    except OSError as exc:
        print(f"run_quiet: cannot start {cmd[0]}: {exc}", file=sys.stderr)
        return 127
    text = done.stdout or ""
    log.write_text(text, encoding="utf-8")
    lines = text.splitlines()
    for ln in summarize(lines, max(a.tail, 0), max(a.keep, 0)):
        print(ln)
    secs = time.perf_counter() - started
    print(
        f"--- exit {done.returncode} | {len(lines)} lines | {secs:.1f}s | full output: {log}"
    )
    return done.returncode


if __name__ == "__main__":
    raise SystemExit(main())
