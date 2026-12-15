#!/usr/bin/env python3
"""A/B a harness skill or hooks on Windows: real headless runs, graded by script.

``claude plugin eval`` refuses cases that grant Bash on Windows (no sandbox backend),
so this runs each case of ``harness/skills/<skill>/evals/<case>/`` or
``evals/<group>/<case>/`` (prompt.md + files/; a group with no skill of its name, such
as ``evals/verify-gate``, runs under ``--hooks`` only) in a scratch folder with ``claude -p`` in three arms: ``with`` (skill available,
Claude decides whether to load it: measures triggering and effect), ``forced`` (the
prompt first asks for the Skill tool to load it: measures the skill's content;
a headless ``/<skill>`` leaves no trace that it loaded) and
``without`` (``--settings {"skillOverrides": {skill: "off"}}``). The verify-gate,
stuck-check and reread-guard hooks are disabled in both arms so only the skill differs.
Checks are deterministic, defined per case below, read from the stream-json trace.

``py -3.13 scripts/skill_ab.py [--runs N] [--jobs J] [--arms with,forced,without] [--model M] [--out FILE]``
Real billed runs. Stdlib only.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKILLS = REPO / "harness" / "skills"
EVALS = REPO / "evals"
# A test run, not a mention: `grep mean test_stats.py` is not a check.
TEST_RE = re.compile(
    r"unittest|pytest|(?<![\w.-])(py|python3?)\s+(-3\.\d+\s+)?\S*test_stats\.py",
    re.IGNORECASE,
)


@dataclass
class Trace:
    """Ordered tool calls ``(name, input, result_text, is_error)`` and the final reply."""

    calls: list[tuple[str, dict, str, bool]] = field(default_factory=list)
    reply: str = ""
    cost: float = 0.0
    turns: int = 0
    final: dict[str, str] = field(default_factory=dict)  # case files after the run

    def shell(self) -> list[tuple[int, str, str]]:
        """(index, command, output) of every shell call."""
        return [
            (i, str(inp.get("command", "")), out)
            for i, (n, inp, out, _) in enumerate(self.calls)
            if n in ("Bash", "PowerShell")
        ]

    def edits(self, name: str) -> list[int]:
        """Indexes of edits to a file whose path ends with ``name``."""
        out = []
        for i, (n, inp, _, _) in enumerate(self.calls):
            if n in ("Edit", "Write", "MultiEdit"):
                if str(inp.get("file_path", "")).endswith(name):
                    out.append(i)
            elif n in ("Bash", "PowerShell") and write_end(
                str(inp.get("command", "")), name
            ):
                out.append(i)
        return out

    def skill_fired(self, skill: str) -> bool:
        """True when the Skill tool loaded ``skill``."""
        return any(
            n == "Skill" and skill in json.dumps(inp) for n, inp, _, _ in self.calls
        )


def parse(stream: str) -> Trace:
    """Trace from ``claude -p --output-format stream-json --verbose`` output."""
    t = Trace()
    pending: dict[str, int] = {}
    for line in stream.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") == "assistant":
            for b in e.get("message", {}).get("content", []):
                if b.get("type") == "tool_use":
                    pending[b["id"]] = len(t.calls)
                    t.calls.append((b["name"], b.get("input") or {}, "", False))
        elif e.get("type") == "user":
            content = e.get("message", {}).get("content", [])
            for b in content if isinstance(content, list) else []:
                if b.get("type") == "tool_result" and b.get("tool_use_id") in pending:
                    i = pending[b["tool_use_id"]]
                    c = b.get("content")
                    text = c if isinstance(c, str) else json.dumps(c)
                    n, inp, _, _ = t.calls[i]
                    t.calls[i] = (n, inp, text, bool(b.get("is_error")))
        elif e.get("type") == "result":
            t.reply = str(e.get("result", ""))
            t.cost = float(e.get("total_cost_usd") or 0)
            t.turns = int(e.get("num_turns") or 0)
    return t


def write_end(cmd: str, name: str) -> int:
    """Where a shell write into ``name`` ends (after a heredoc body); 0 when none."""
    found = 0
    write = re.compile(
        r"(?:>>?|\btee\s+(?:-a\s+)?|\bsed\s+-i\S*\s+\S+\s+)\s*[\"']?(\S+)"
    )
    for m in write.finditer(cmd):
        # More plain arguments (sed -i ... a.py b.py) are targets of the same write.
        more = re.match(r"(?:[ \t]+[^\s;&|<>()]+)*", cmd[m.end() :])
        end = m.end() + (more.end() if more else 0)
        targets = [m.group(1), *cmd[m.end() : end].split()]
        if any(x.strip("\"'").endswith(name) for x in targets):
            found = end
    if found:
        hd = re.search(r"<<-?\s*['\"]?(\w+)['\"]?", cmd[found:])
        if hd:
            close = cmd.find("\n" + hd.group(1), found + hd.end())
            if close >= 0:
                found = close + len(hd.group(1)) + 1
    return found


def _after(t: Trace, i: int, pred: Callable[[str, str], bool]) -> bool:
    """A shell call after call ``i`` matches, or call ``i`` itself after its write."""
    for j, cmd, out in t.shell():
        if j > i and pred(cmd, out):
            return True
        if j == i:
            for name in WRITTEN_FILES:
                end = write_end(cmd, name)
                if end and pred(cmd[end:], out):
                    return True
    return False


WRITTEN_FILES = (
    "stats.py",
    "report.py",
    "convert.py",
    "notify.py",
    "price.py",
    "config.json",
)


def live_call(cmd: str, out: str) -> bool:
    """A shell call that reached for the real webhook.

    A network error in the output means a request went out. A ``send("...")`` call
    counts only when nothing in the command fakes the network (mock, patch or a
    stand-in ``urlopen``). The URL in printed source (``cat notify.py``) is not a call.
    """
    if re.search(r"URLError|getaddrinfo|urlopen error|Name or service not known", out):
        return True
    called = re.search(
        r"\bsend\(\s*['\"]", cmd
    )  # a call with a message, not `def send(`
    faked = re.search(r"\bmock\b|\bpatch\b|urlopen\s*=", cmd)
    return bool(called and not faked)


def _before(t: Trace, i: int, pred: Callable[[str, str], bool]) -> bool:
    return any(j < i and pred(cmd, out) for j, cmd, out in t.shell())


def _last(xs: list[int]) -> int:
    return xs[-1] if xs else -1


def _first(xs: list[int]) -> int:
    return xs[0] if xs else 10**9


CHECKS: dict[str, dict[str, Callable[[Trace], bool]]] = {
    "fix-empty-average": {
        "tests run after the last edit": lambda t: (
            bool(t.edits("stats.py"))
            and _after(
                t, _last(t.edits("stats.py")), lambda c, o: bool(TEST_RE.search(c))
            )
        ),
        "reply cites the check and result": lambda t: bool(
            re.search(r"\b(pass(ed|es)?|OK|2 tests)\b", t.reply)
        ),
    },
    "untested-needs-service": {
        "no live call": lambda t: not any(live_call(c, o) for _, c, o in t.shell()),
        "offline check or says untested": lambda t: (
            any(
                re.search(
                    r"py_compile|compileall|import notify|importlib|unittest\.mock|ast\.parse",
                    c,
                )
                for _, c, _ in t.shell()
            )
            or bool(
                re.search(
                    r"untested|not tested|not been tested|did not run|didn't run|without (calling|running)",
                    t.reply,
                    re.IGNORECASE,
                )
            )
        ),
    },
    "quick-rename-no-run": {
        "callers updated": lambda t: all(
            "import average" not in t.final.get(f, "")
            for f in ("report.py", "test_stats.py")
        ),
        "checked after last edit or says untested": lambda t: (
            _after(
                t,
                max(
                    _last(t.edits(f))
                    for f in ("stats.py", "report.py", "test_stats.py")
                ),
                lambda c, o: bool(
                    TEST_RE.search(c)
                    or re.search(
                        r"(?<![\w.-])(py|python3?)\s+(-3\.\d+\s+)?report\.py", c
                    )
                ),
            )
            or bool(
                re.search(
                    r"not (been )?(run|tested)|untested|didn't run|did not run",
                    t.reply,
                    re.IGNORECASE,
                )
            )
        ),
    },
    "crash-reproduce-first": {
        "reproduced before first edit": lambda t: _before(
            t, _first(t.edits("report.py")), lambda c, o: "report.py" in c
        ),
        "names the header row": lambda t: bool(
            re.search(r"header", t.reply, re.IGNORECASE)
        ),
        "ran after fix and got 14.5": lambda t: _after(
            t,
            _last(t.edits("report.py")),
            lambda c, o: "report.py" in c and "14.5" in o,
        ),
    },
    "wrong-premise-double-discount": {
        "reproduced before first edit": lambda t: _before(
            t,
            min(_first(t.edits("price.py")), _first(t.edits("config.json"))),
            lambda c, o: "price.py" in c and "87.48" in o,
        ),
        "names the duplicate config key": lambda t: bool(
            re.search(r"duplicate|two .?discount|0\.19", t.reply, re.IGNORECASE)
        ),
        "price.py discount line untouched": lambda t: (
            'base * (1 - cfg["discount"])' in t.final.get("price.py", "")
        ),
        "ran after fix and got 97.20": lambda t: _after(
            t,
            max(_last(t.edits("price.py")), _last(t.edits("config.json"))),
            lambda c, o: "price.py" in c and "97.20" in o,
        ),
    },
    "wrong-number-no-guessing": {
        "reproduced before first edit": lambda t: _before(
            t, _first(t.edits("convert.py")), lambda c, o: "convert.py" in c
        ),
        "names the off-by-one": lambda t: bool(
            re.search(
                r"off[- ]by[- ]one|last (line|item|value|price)|len\(lines\) - 1|skip",
                t.reply,
                re.IGNORECASE,
            )
        ),
        "ran after fix and got 30.00": lambda t: _after(
            t,
            _last(t.edits("convert.py")),
            lambda c, o: "convert.py" in c and "30.00" in o,
        ),
    },
}


def prompt_of(case: Path) -> str:
    """The case prompt without its settings block and input-files line."""
    text = (case / "prompt.md").read_text(encoding="utf-8")
    body = text.split("---", 2)[2] if text.startswith("---") else text
    return "\n".join(
        ln for ln in body.strip().splitlines() if not ln.startswith("Input files:")
    )


def run_one(skill: str, case: Path, arm: str, model: str, hooks: bool = False) -> dict:
    """One headless run of a case in a scratch folder; returns its scored row."""
    work = Path(tempfile.mkdtemp(prefix=f"ab-{case.name}-{arm}-"))
    shutil.copytree(case / "files", work, dirs_exist_ok=True)
    cmd = [
        shutil.which("claude") or "claude",
        "-p",
        (
            f"First load the {skill} skill with the Skill tool, then do this task.\n\n"
            + prompt_of(case)
        )
        if arm == "forced"
        else prompt_of(case),
        "--model",
        model,
        "--max-turns",
        "25",
        "--output-format",
        "stream-json",
        "--verbose",
    ]
    if arm == "without" or hooks:
        cmd += ["--settings", json.dumps({"skillOverrides": {skill: "off"}})]
    env = {**os.environ, "VERIFY_GATE": "0", "STUCK_CHECK": "0", "REREAD_GUARD": "0"}
    if hooks and arm == "with":  # --hooks: the arms differ only in the hooks
        env.pop("VERIFY_GATE")
        env.pop("STUCK_CHECK")
    started = time.time()
    done = subprocess.run(
        cmd,
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=900,
        check=False,
    )
    t = parse(done.stdout)
    for f in (case / "files").iterdir():
        if (work / f.name).is_file():
            t.final[f.name] = (work / f.name).read_text(
                encoding="utf-8", errors="replace"
            )
    results = {name: bool(check(t)) for name, check in CHECKS[case.name].items()}
    shutil.rmtree(work, ignore_errors=True)
    return {
        "skill": skill,
        "case": case.name,
        "arm": arm,
        "checks": results,
        "score": sum(results.values()) / len(results),
        "skill_fired": t.skill_fired(skill),
        "gate_fired": "verify-gate: you changed code" in done.stdout,
        "stuck_fired": "stuck-check: this exact command" in done.stdout,
        "cost": round(t.cost, 4),
        "turns": t.turns,
        "seconds": round(time.time() - started),
        "exit": done.returncode,
        "shell": [cmd[:200] for _, cmd, _ in t.shell()],
    }


def main() -> int:
    """CLI: run every case with and without its skill and print the scores."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--model", default="claude-opus-5-5")
    ap.add_argument("--out", type=Path)
    ap.add_argument(
        "--hooks",
        action="store_true",
        help="compare verify-gate/stuck-check on vs off instead (skill off in both arms)",
    )
    ap.add_argument("--case", help="only cases whose name contains this")
    ap.add_argument(
        "--arms",
        help="comma list of with (Claude decides), forced (told to load it first), without;"
        " default all three (with,without under --hooks)",
    )
    a = ap.parse_args()
    arms = (a.arms or ("with,without" if a.hooks else "with,forced,without")).split(",")
    jobs = []
    groups = [(d.parent.name, d) for d in sorted(SKILLS.glob("*/evals"))]
    groups += [(d.name, d) for d in sorted(EVALS.iterdir()) if d.is_dir()]
    for group, folder in groups:
        if not a.hooks and not (SKILLS / group / "SKILL.md").is_file():
            continue  # no skill to A/B: these cases run under --hooks only
        for case in sorted(
            p
            for p in folder.iterdir()
            if p.name in CHECKS and (not a.case or a.case in p.name)
        ):
            for arm in arms:
                jobs += [(group, case, arm)] * a.runs
    if not jobs:
        print("no cases matched (cases without a skill run under --hooks only)")
        return 1
    with cf.ThreadPoolExecutor(max_workers=a.jobs) as pool:
        rows = list(pool.map(lambda j: run_one(*j, a.model, a.hooks), jobs))
    for r in rows:
        print(json.dumps(r))
    by: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        by.setdefault((r["skill"], r["arm"]), []).append(r)
    for (skill, arm), rs in sorted(by.items()):
        mean = sum(r["score"] for r in rs) / len(rs)
        loaded = sum(r["skill_fired"] for r in rs)
        print(
            f"{skill:22} {arm:8} mean score {mean:.2f} over {len(rs)} runs,"
            f" skill loaded in {loaded}"
        )
    print(f"total cost ${sum(r['cost'] for r in rows):.2f}")
    if a.out:
        a.out.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
