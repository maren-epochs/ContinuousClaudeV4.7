"""Fleet launcher: open project sessions as named tabs in one Windows Terminal window.

Candidates come from ~/.claude/projects: each transcript folder's newest transcript
names its cwd (a folder with no transcript left: the existing path its name spells); a
project is offered when that folder still exists, is not home or a temp dir, and has a
handoff to resume. Each tab runs a fresh ``claude -n '<title>' ('<title>' + [char]10 + '/resume-handoff')``
in PowerShell (the title first so phone chats carry the project name), titled with the project folder name
(``--suppressApplicationTitle`` keeps Claude Code from retitling it).

With a stagger, each tab is its own ``wt`` call a few seconds after the last: the first
creates a window with a unique name (``wt -w <name>`` makes the window when none has
that name) and the later ones add tabs to it, so the sessions do not all start at once.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from . import collect, model

CURRENT_WINDOW = "0"  # wt -w 0: the window the command runs in
STAGGER_S = 3.0  # seconds between tabs for fleet.py open; 0 = one chained wt command
CWD_HEAD_BYTES = 64 * 1024
_CWD = re.compile(r'"cwd":\s*("(?:[^"\\]|\\.)*")')
_SLUG = re.compile(r"[^A-Za-z0-9]")


class LaunchError(Exception):
    """The launcher refuses; the message says why."""


@dataclass
class Target:
    """One project to open as a tab."""

    title: str
    cwd: str
    last: float = 0.0


def path_key(path: str) -> str:
    """Comparison key for a folder path (case and separators normalized)."""
    return os.path.normcase(os.path.normpath(path))


def transcript_cwd(path: Path) -> str | None:
    """The first ``cwd`` recorded in a transcript's head."""
    match = _CWD.search(collect.read_text(path, CWD_HEAD_BYTES))
    if not match:
        return None
    try:
        value = json.loads(match.group(1))
    except ValueError:
        return None
    return value if isinstance(value, str) and value else None


def _excluded(cwd: str) -> bool:
    key = path_key(cwd)
    if key == path_key(str(model.home_dir())):
        return True
    temp = path_key(tempfile.gettempdir())
    return key == temp or key.startswith(temp + os.sep)


def renamed_cwd(slug: str, cwd: str) -> str | None:
    """The renamed project folder: a sibling of the missing ``cwd`` whose slug is ``slug``.

    Claude Code names a transcript folder after its cwd with every non-alphanumeric
    character replaced by '-'; when the project folder was renamed and the transcript
    folder renamed to match, the transcripts still record the old cwd.
    """
    parent = Path(cwd).parent
    if not parent.is_dir():
        return None
    for child in parent.iterdir():
        if child.is_dir() and _SLUG.sub("-", str(child)) == slug:
            return str(child)
    return None


def slug_cwds(slug: str) -> list[str]:
    """Existing folders whose transcript-folder name is ``slug``, sorted.

    The slug is lossy ('-' stands for any non-alphanumeric), so walk down from the drive
    root, entering only folders whose own slug is a prefix of it. Unreadable folders are
    skipped.
    """
    drive = slug[0] + ":" + os.sep if slug[1:3] == "--" else os.sep
    found: list[str] = []
    stack = [Path(drive)]
    while stack:
        try:
            children = [c for c in stack.pop().iterdir() if c.is_dir()]
        except OSError:
            continue
        for child in children:
            name = _SLUG.sub("-", str(child))
            if name == slug:
                found.append(str(child))
            elif slug.startswith(name + "-"):
                stack.append(child)
    return sorted(found)


def candidates() -> list[Target]:
    """Openable projects, by title: the project folder name."""
    claude = model.claude_dir()
    projects = claude / "projects"
    found: dict[str, Target] = {}

    def offer(cwd: str, last: float) -> None:
        key = path_key(cwd)
        if key not in found or last > found[key].last:
            cwd = os.path.normpath(cwd)
            found[key] = Target(title=Path(cwd).name, cwd=cwd, last=last)

    for folder in projects.iterdir() if projects.is_dir() else []:
        if not folder.is_dir():
            continue
        transcripts = list(folder.glob("*.jsonl"))
        if not transcripts:  # transcripts gone: the folder name still spells the path
            for path in slug_cwds(folder.name):
                handoff = collect.newest_handoff_file(
                    collect.handoff_root(path, claude)
                )
                if handoff is not None and not _excluded(path):
                    offer(path, handoff[0])
            continue
        transcripts.sort(key=lambda p: model.mtime(p) or 0.0, reverse=True)
        newest = transcripts[0]
        # A metadata-only stub (title/name lines, no cwd) can be the newest file.
        cwd = next(filter(None, map(transcript_cwd, transcripts)), None)
        if cwd and not Path(cwd).is_dir():
            cwd = renamed_cwd(folder.name, cwd)
        if not cwd or _excluded(cwd):
            continue
        if collect.newest_handoff_file(collect.handoff_root(cwd, claude)) is None:
            continue
        offer(cwd, model.mtime(newest) or 0.0)
    return sorted(found.values(), key=lambda t: t.title.lower())


def select(found: list[Target], picks: list[str]) -> list[Target]:
    """Targets for each pick: a list number, a title or folder name, or a directory."""
    chosen: dict[str, Target] = {}
    for pick in picks:
        target = _resolve(found, pick)
        chosen.setdefault(path_key(target.cwd), target)
    return list(chosen.values())


def _resolve(found: list[Target], pick: str) -> Target:
    if pick.isdigit() and 1 <= int(pick) <= len(found):
        return found[int(pick) - 1]
    lowered = pick.lower()
    for t in found:
        if lowered in (t.title.lower(), Path(t.cwd).name.lower()):
            return t
    if os.sep in pick or "/" in pick:
        if Path(pick).is_dir():
            cwd = os.path.normpath(os.path.abspath(pick))
            return Target(title=Path(cwd).name, cwd=cwd)
        raise LaunchError(f"not a directory: {pick}")
    raise LaunchError(f"no project named {pick!r} (fleet.py open lists them)")


def choose(listed: list[Target], answer: str) -> list[Target]:
    """Targets an interactive answer picks from ``listed``; [] when it is empty.

    Tokens split on spaces or commas: a list number, a range ``5-7``, a title or folder
    name, or ``a``/``all`` for every listed project.
    """
    chosen: dict[str, Target] = {}
    for token in answer.replace(",", " ").split():
        if token.lower() in ("a", "all"):
            picked = listed
        elif re.fullmatch(r"\d+-\d+", token):
            lo, hi = (int(n) for n in token.split("-"))
            if not (1 <= lo <= hi <= len(listed)):
                raise LaunchError(f"range out of 1-{len(listed)}: {token}")
            picked = listed[lo - 1 : hi]
        else:
            picked = [_resolve(listed, token)]
        for t in picked:
            chosen.setdefault(path_key(t.cwd), t)
    return list(chosen.values())


HARNESS_PROFILE = "epoch harness"  # made by install/desktop_launcher.ps1


def default_profile(env: Mapping[str, str]) -> str | None:
    """The harness's Windows Terminal profile when installed, else None.

    Its tabs carry the Claude icon; without it a tab takes the default profile's
    plain terminal icon. Read from the fragment desktop_launcher.ps1 writes.
    """
    base = env.get("LOCALAPPDATA")
    if not base:
        return None
    fragment = (
        Path(base) / "Microsoft" / "Windows Terminal" / "Fragments" / "EpochHarness"
    ) / "epoch-harness.json"
    try:
        profiles = json.loads(fragment.read_text(encoding="utf-8-sig"))["profiles"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    names = {p.get("name") for p in profiles if isinstance(p, dict)}
    return HARNESS_PROFILE if HARNESS_PROFILE in names else None


def _wt_literal(value: str) -> str:
    """value with ``;`` escaped: wt splits its command line on ``;`` even inside an argument."""
    return value.replace(";", "\\;")


def worktree_name(t: Target, now: float | None = None) -> str:
    """A fresh worktree name for a tab: ``<project>-<MMDD-HHMMSS>`` (letters, digits, -)."""
    stamp = time.strftime("%m%d-%H%M%S", time.localtime(now))
    base = re.sub(r"[^A-Za-z0-9-]+", "-", t.title).strip("-")[:30] or "session"
    return f"{base}-{stamp}"


def _ps_single(value: str) -> str:
    """A PowerShell single-quoted literal."""
    return "'" + value.replace("'", "''") + "'"


def tab_prompt(t: Target, worktree: bool = False) -> str:
    """The tab's command: resume the newest handoff, in a new worktree when asked.

    The session is named after the project (``-n``) and the first prompt line is the
    project title, then ``/resume-handoff`` on the next line, so the chat on the
    phone (Remote Control) carries the project name rather than "resume handoff".
    """
    wt = f"-w {worktree_name(t)} " if worktree else ""
    name = _ps_single(t.title)
    # Single quotes only: double quotes get backslash-escaped on the way through wt.
    return f"claude {wt}-n {name} ({name} + [char]10 + '/resume-handoff')"


def _tab_args(
    t: Target, shell: str, profile: str | None, worktree: bool = False
) -> list[str]:
    args = ["new-tab"]
    if profile:
        args += ["-p", _wt_literal(profile)]
    args += ["--title", _wt_literal(t.title), "--suppressApplicationTitle"]
    prompt = _wt_literal(tab_prompt(t, worktree))
    return args + ["-d", _wt_literal(t.cwd), shell, "-NoExit", "-Command", prompt]


def wt_args(
    targets: list[Target],
    shell: str = "pwsh",
    profile: str | None = None,
    window: str = "new",
    worktree: bool = False,
) -> list[str]:
    """wt.exe arguments: one window (default a new one), one titled tab per target.

    ``profile`` names a Windows Terminal profile for every tab; the tab keeps its own
    command line and takes the profile's icon (which the taskbar shows) and colors.
    """
    args = ["-w", window]
    for i, t in enumerate(targets):
        if i:
            args.append(";")
        args += _tab_args(t, shell, profile, worktree)
    return args


def current_window(env: Mapping[str, str]) -> str:
    """The ``wt -w`` id of the Windows Terminal window this process runs in.

    Windows Terminal sets ``WT_SESSION`` in its panes; elsewhere ``-w 0`` would pick
    whichever window was used last, so refuse instead.
    """
    if not env.get("WT_SESSION"):
        raise LaunchError("--here needs a session inside Windows Terminal")
    return CURRENT_WINDOW


def window_name() -> str:
    """A fresh Windows Terminal window name (not an integer id nor ``new``/``last``)."""
    return f"fleet-{time.time_ns() // 1_000_000}"


def wt_calls(
    targets: list[Target],
    shell: str = "pwsh",
    profile: str | None = None,
    stagger: float = 0.0,
    window: str | None = None,
    worktree: bool = False,
) -> list[tuple[float, list[str]]]:
    """``(delay before the call, wt.exe arguments)`` per wt call.

    ``stagger`` <= 0: one call, the chained :func:`wt_args`. Otherwise one call per tab,
    each ``-w <window>`` (``window`` default: :func:`window_name`) with the same tab
    arguments; the first creates the named window, the rest wait ``stagger`` seconds.
    ``window`` also replaces the new window of the single call.
    """
    if stagger <= 0:
        return [(0.0, wt_args(targets, shell, profile, window or "new", worktree))]
    name = window or window_name()
    return [
        (
            float(stagger) if i else 0.0,
            ["-w", name, *_tab_args(t, shell, profile, worktree)],
        )
        for i, t in enumerate(targets)
    ]


def clean_env(env: dict[str, str]) -> dict[str, str]:
    """``env`` without the calling Claude Code session's markers.

    Run from a session's shell, the tabs would inherit CLAUDE_CODE_CHILD_SESSION and
    friends, and each new claude would take itself for a child session and not save its
    transcript. User settings env (settings.json ``env``) is reapplied by claude itself.
    """
    return {
        k: v
        for k, v in env.items()
        if not (
            k.upper() in ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT")
            or k.upper().startswith("CLAUDE_CODE_")
        )
    }


def launch(
    targets: list[Target],
    profile: str | None = None,
    stagger: float = 0.0,
    sleep: Callable[[float], object] | None = None,
    window: str | None = None,
    proceed: Callable[[], bool] | None = None,
    worktree: bool = False,
) -> list[list[str]]:
    """Start Windows Terminal with the tabs; returns every wt command run.

    ``sleep`` (default :func:`time.sleep`) waits out each delay of :func:`wt_calls`.
    ``proceed`` is asked before every call after the first; False stops there.
    """
    if not targets:
        raise LaunchError("nothing to open")
    wt = shutil.which("wt")
    if wt is None:
        raise LaunchError("Windows Terminal (wt.exe) not found on PATH")
    shell = "pwsh" if shutil.which("pwsh") else "powershell"
    wait = sleep or time.sleep
    env = clean_env(dict(os.environ))
    commands: list[list[str]] = []
    for delay, args in wt_calls(targets, shell, profile, stagger, window, worktree):
        if delay > 0:
            wait(delay)
        if commands and proceed is not None and not proceed():
            break
        command = [wt, *args]
        subprocess.Popen(command, close_fds=True, env=env)
        commands.append(command)
    return commands
