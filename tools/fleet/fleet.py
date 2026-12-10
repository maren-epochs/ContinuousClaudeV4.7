#!/usr/bin/env python3
"""Fleet CLI: ``py -3.13 tools/fleet/fleet.py <command>``.

collect          build state.json from ~/.claude and print a one-line summary; also
                 writes today's digest file when absent (a failure never changes exit
                 code or output: its masked reason goes to ~/.claude/fleet/digest.err,
                 removed again by the next successful daily digest step)
report           live sessions, alerts, collisions, drift, inbox and recent audit
json             state.json as JSON on stdout (report/json collect first when
                 state.json is missing or with --fresh)
inbox            harness-inbox proposals (pending; --all for every status)
show <id>        one proposal in full
apply <id>       apply a proposal to the harness REPO file (never the installed
                 copy, never commits); lessons append to --doc; --dry-run diffs
reject <id>      set status rejected in place (the file stays: lesson dedupe)
lessons          propose cross-project lessons (--source memory|bloks|all, --max N)
handoffs         newest handoff per live session; --since T marks landed/waiting
away [on|off]    away mode: while on, sessions queue questions instead of a box
questions        queued questions across all sessions (--all, --json)
answer <id> <t>  record an answer (--via session|fleet); refuses an answered one
open [pick...]   list projects to open; with picks (number, name or folder) or --all
                 open them as named tabs in one Windows Terminal window, each a fresh
                 claude running /resume-handoff (--dry-run prints the command); --all lists
                 every project and asks which in a terminal, else opens nothing; --all
                 --yes opens every one
digest           plain-language markdown summary: machine, harness sync, inbox, audit
                 in the last 24 h, sessions needing attention first, a "needs you" list
                 (--fresh collects first; --json the same data; --write saves
                 ~/.claude/fleet/digests/YYYY-MM-DD.md and prints the path)
                 report and digest add "digest: last daily write failed (<reason>)" while
                 digest.err exists (digest --json/--write: on stderr)
dashboard [out]  HTML dashboard via dashboard.py (default ~/.claude/fleet/dashboard.html)

Exit codes: 0 done, 1 refused (reason on stderr), 2 usage or dashboard missing,
3 collect failed (one line appended to ~/.claude/fleet/collect.err; the collector's
watchdog also exits 3). state.json is only replaced by a complete collect.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import difflib
import functools
import importlib
import importlib.util
import io
import json
import math
import os
import re
import secrets
import stat
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import ModuleType
from typing import Any

if __package__:
    from . import (
        boxes,
        closing,
        collect,
        digest,
        guard,
        jobs,
        launch,
        lessons,
        limits,
        memreview,
        model,
        permissions,
        questions,
        record,
        screenshot,
    )
    from .model import Alert, Change, FleetState, Proposal, Session
else:  # run as a script: tools/ first, so `fleet` is this package, not this file
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from fleet import (
        boxes,
        closing,
        collect,
        digest,
        guard,
        jobs,
        launch,
        lessons,
        limits,
        memreview,
        model,
        permissions,
        questions,
        record,
        screenshot,
    )
    from fleet.model import Alert, Change, FleetState, Proposal, Session

LESSONS_MAX = 10
LESSON_SOURCES = ("memory", "bloks", "all")
FILE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
AUDIT_SHOWN = 10
DRIFT_SHOWN = 20
SEVERITY_ORDER = {"error": 0, "warn": 1, "info": 2}
SYNC_HINT = "py -3.13 install/sync_global.py --apply"
COLLECT_FAILED = 3
QUEUE_BUSY = 4  # answer: queue locked or unreadable, nothing written; retry
COLLECT_ERR_MAX = 256 * 1024
COLLECT_ERR_MSG_MAX = 500
DIGEST_ERR_MAX = digest.ERR_MAX
_HOME_REL_PATH = re.compile(r"~[\\/][^\s'\",;]*")
_ABS_PATH = re.compile(
    r"\\\\[^\s'\",;]+"  # UNC and device paths
    r"|[A-Za-z]:[\\/][^\s'\",;]*"  # drive paths
    r"|(?<![\w~.<>\\/])/[^\s'\",;]+"  # POSIX paths
)


class Refused(Exception):
    """The command refuses to act; the message says why."""


class Busy(Refused):
    """Transient refusal (exit QUEUE_BUSY): nothing written, try again."""


def _state(fresh: bool) -> FleetState:
    state = None if fresh else model.load_state()
    if state is None:
        collect.collect_and_save()
        state = model.load_state() or FleetState()
    return state


def _redact(text: str) -> str:
    """One line; paths under home become ``~``-relative, other absolute paths ``<path>``."""
    text = " ".join(text.split())
    home = model.home_dir()
    forms: set[str] = set()
    for h in (str(home), os.path.realpath(home)):
        h = h.rstrip("\\/")
        if h:
            forms.update((h, h.replace("\\", "/"), h.replace("/", "\\")))
    for form in sorted(forms, key=len, reverse=True):
        text = re.sub(re.escape(form), "~", text, flags=re.IGNORECASE)
    return _ABS_PATH.sub("<path>", text)[:COLLECT_ERR_MSG_MAX]


def _append_err(exc: BaseException) -> None:
    """Append ``ts<TAB>class<TAB>message`` to collect.err; past COLLECT_ERR_MAX keep
    only the newest half, cut at a line start."""
    path = model.fleet_dir() / "collect.err"
    path.parent.mkdir(parents=True, exist_ok=True)
    ts = _dt.datetime.now(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = f"{ts}\t{type(exc).__name__}\t{_redact(str(exc))}\n".encode()
    with path.open("ab") as fh:
        fh.write(line)
    if path.stat().st_size <= COLLECT_ERR_MAX:
        return
    data = path.read_bytes()
    keep = data[len(data) - COLLECT_ERR_MAX // 2 :]
    cut = keep.find(b"\n")
    keep = keep[cut + 1 :] if 0 <= cut < len(keep) - 1 else line
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_bytes(keep)
    os.replace(tmp, path)


def _collect_cmd() -> int:
    """``collect``: any failure logs one line, keeps state.json, exits COLLECT_FAILED."""
    try:
        state = collect.collect()
        model.save_state(state)
    except Exception as exc:  # noqa: BLE001 - detached run: log any failure, exit 3
        with contextlib.suppress(Exception):
            _append_err(exc)
        reason = f"{type(exc).__name__}: {_redact(str(exc))}"
        print(f"collect failed: {reason}", file=sys.stderr)
        return COLLECT_FAILED
    print(summary(state))
    _daily_digest(state)
    _weekly_memory_review()
    with contextlib.suppress(Exception):  # detached run: never changes collect's result
        record.save_all_if_due()
    with contextlib.suppress(Exception):
        _skills_catalog()
    _refresh_dashboard(state)
    return 0


def _skills_catalog() -> None:
    """Rebuild ~/.claude/skills-catalog.md (tools/skills_catalog.py, ~0.04 s; written
    only when it changed) on every collect, so a new or removed skill reaches every
    session's catalog within minutes. Never fails collect."""
    out = model.home_dir() / ".claude" / "skills-catalog.md"
    script = Path(__file__).resolve().parent.parent / "skills_catalog.py"
    if not script.is_file():
        return
    spec = importlib.util.spec_from_file_location("skills_catalog", script)
    if spec is None or spec.loader is None:
        return
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with contextlib.redirect_stdout(io.StringIO()):
        module.main(["--home", str(out.parent)])


def _refresh_dashboard(state: FleetState) -> None:
    """Rewrite ~/.claude/fleet/dashboard.html from the state just collected, so an
    open dashboard tab (it reloads itself) stays current. Never fails collect."""
    with contextlib.suppress(Exception):
        module = _load_dashboard()
        if module is not None and hasattr(module, "write_page"):
            module.write_page(state, model.fleet_dir() / "dashboard.html")


def _daily_digest(state: FleetState) -> None:
    """Write today's (local date) digest when its file is absent. A failure never
    changes collect's exit code or output: its reason goes to digest.err, which the
    next successful run (written, or today's file already there) removes."""
    try:
        now = digest._now()
        if not digest.digest_path(
            now.astimezone(model.harness_tz()).date().isoformat()
        ).exists():
            digest.write(digest.build(state, now))
    except Exception as exc:  # noqa: BLE001 - detached run: record, never raise
        with contextlib.suppress(Exception):
            model.write_atomic(digest.err_path(), _digest_reason(exc) + "\n")
        return
    with contextlib.suppress(OSError):
        digest.err_path().unlink(missing_ok=True)


def _weekly_memory_review() -> None:
    """Write the memory review when one is due, under the same rule as the digest:
    a failure goes to memory-review.err and never changes collect's result."""
    try:
        memreview.write_if_due(digest._now())
    except Exception as exc:  # noqa: BLE001 - detached run: record, never raise
        with contextlib.suppress(Exception):
            model.write_atomic(memreview.err_path(), _digest_reason(exc) + "\n")
        return
    with contextlib.suppress(OSError):
        memreview.err_path().unlink(missing_ok=True)


def _digest_reason(exc: BaseException) -> str:
    """``Class: message`` on one line, at most DIGEST_ERR_MAX chars: every path is
    ``<path>`` and privacy-guard hits are masked; just ``Class`` if masking fails."""
    name = type(exc).__name__
    text = str(exc)
    home = str(model.home_dir()).rstrip("\\/")
    if "\\" in home:  # repr'd paths double each backslash; _redact knows single ones
        text = re.sub(
            re.escape(home.replace("\\", "\\\\")), "~", text, flags=re.IGNORECASE
        )
    text = _HOME_REL_PATH.sub("<path>", _redact(text))
    if not text:
        return name[:DIGEST_ERR_MAX]
    try:
        text = lessons.mask(text, lessons.default_guard(model.home_dir()))
    except Exception:  # noqa: BLE001 - no guard, no message
        return name[:DIGEST_ERR_MAX]
    return f"{name}: {text}"[:DIGEST_ERR_MAX]


def _digest_cmd(args: argparse.Namespace) -> str:
    """``digest``: the rendered digest; a failed daily write adds one notice line
    (after markdown, on stderr for --json/--write so stdout stays parseable)."""
    text = digest.render(_state(args.fresh), args.json, args.write)
    notice = digest.notice()
    if notice is None:
        return text
    if args.json or args.write:
        print(notice, file=sys.stderr)
        return text
    return f"{text}\n\n{notice}"


def summary(state: FleetState) -> str:
    """One line: sessions, alive, elapsed seconds, warnings."""
    n = len(state.sessions)
    alive = sum(1 for s in state.sessions if s.alive)
    warnings = state.extra.get("warnings") or []
    elapsed = state.extra.get("collect_s")
    took = f" in {elapsed:.2f}s" if isinstance(elapsed, int | float) else ""
    plural = "" if n == 1 else "s"
    return (
        f"collected {n} session{plural} ({alive} alive){took}, {len(warnings)} warnings"
    )


# --- report ---


def _cell(value: object, width: int) -> str:
    text = "-" if value is None or value == "" else str(value)
    return text[:width].ljust(width)


def _clip(value: object, width: int) -> str:
    text = "-" if value is None or value == "" else " ".join(str(value).split())
    return text if len(text) <= width else text[: width - 3] + "..."


def _num(value: float | None) -> str:
    return "-" if value is None else f"{value:g}"


SESSION_COLUMNS = (
    ("project", 24),
    ("status", 8),
    ("model", 18),
    ("ctx", 5),
    ("agt", 3),
    ("handoff", 7),
    ("alr", 3),
    ("last activity", 24),
)


def _session_row(s: Session) -> str:
    ctx = f"{s.context_pct:.0f}%" if s.context_pct is not None else None
    age = (
        f"{s.handoff.age_h:.1f}h" if s.handoff and s.handoff.age_h is not None else None
    )
    values = (
        s.project,
        s.status,
        s.model,
        ctx,
        s.agents_running,
        age,
        len(s.alerts) or None,
        s.last_activity,
    )
    return " ".join(
        _cell(v, w) for v, (_, w) in zip(values, SESSION_COLUMNS, strict=True)
    )


def _target_of(p: Proposal) -> str | None:
    return p.target.repo_path or p.target.installed_path


def _session_lines(state: FleetState) -> list[str]:
    live = [s for s in state.sessions if s.alive]
    dead = len(state.sessions) - len(live)
    if live:
        header = " ".join(_cell(name, w) for name, w in SESSION_COLUMNS)
        lines = [f"live sessions ({len(live)}):", "  " + header.rstrip()]
        lines += ["  " + _session_row(s).rstrip() for s in live]
    else:
        lines = ["no live sessions"]
    if dead:
        lines.append(f"({dead} not alive, omitted)")
    return lines


def _alert_lines(state: FleetState) -> list[str]:
    """Machine alerts (who = ``machine``) and session alerts, worst first."""
    found = [("machine", a) for a in state.machine_alerts]
    found += [
        (s.project or s.session_id or "-", a) for s in state.sessions for a in s.alerts
    ]
    if not found:
        return ["alerts: none"]
    found.sort(key=lambda wa: SEVERITY_ORDER.get(wa[1].severity or "", 3))
    lines = [f"alerts ({len(found)}):"]
    for who, a in found:
        lines += _alert_line(who, a)
    return lines


def _alert_line(who: str, a: Alert) -> list[str]:
    line = f"  [{a.severity or '-'}] {a.kind or '-'} {who}: {a.detail or '-'}"
    return [line, f"      at {a.evidence}"] if a.evidence else [line]


def _collision_lines(state: FleetState) -> list[str]:
    if not state.collisions:
        return ["collisions: none"]
    lines = [f"collisions ({len(state.collisions)}):"]
    for c in state.collisions:
        who = ", ".join(c.sessions) or "-"
        lines.append(f"  {c.kind or '-'} {c.target or '-'}: sessions {who}")
        if c.detail:
            lines.append(f"      {c.detail}")
    return lines


def _drift_lines(state: FleetState) -> list[str]:
    drift = state.harness.drift
    if not drift:
        return ["drift: none"]
    lines = [f"drift ({len(drift)}):"]
    for d in drift[:DRIFT_SHOWN]:
        repo = f" (repo {d.repo_path})" if d.repo_path else ""
        lines.append(f"  {d.status or '-'} {d.installed_path or '-'}{repo}")
        detail = d.extra.get("detail")
        if isinstance(detail, str) and detail:
            lines.append(f"      {detail}")
    if len(drift) > DRIFT_SHOWN:
        lines.append(f"  ... {len(drift) - DRIFT_SHOWN} more")
    return lines


def _inbox_lines(proposals: list[Proposal]) -> list[str]:
    pending = [p for p in proposals if p.status == "pending"]
    if not pending:
        return ["inbox: empty"]
    lines = [f"inbox ({len(pending)} pending):"]
    for p in pending:
        lines.append(
            f"  {p.id}  {p.kind:<6} {_cell(p.source.project, 16)} "
            f"{_clip(_target_of(p), 40)}  {_clip(p.reason, 60)}"
        )
    return lines


def _audit_lines(state: FleetState) -> list[str]:
    events = state.audit_recent[-AUDIT_SHOWN:]
    if not events:
        return ["audit: none"]
    lines = [f"audit ({len(events)} recent):"]
    for e in reversed(events):
        lines.append(
            f"  {e.ts or '-'} {_cell(e.project, 16)} {e.category or '-'}"
            f" ({e.tool or '-'}): {_clip(e.command, 80)}"
        )
    return lines


def report(state: FleetState, proposals: list[Proposal] | None = None) -> str:
    """Plain-text report: live sessions, alerts, collisions, drift, inbox, audit.

    ``proposals`` defaults to the inbox on disk; only pending ones are listed.
    """
    if proposals is None:
        proposals = model.list_proposals()
    alive = sum(1 for s in state.sessions if s.alive)
    h = state.harness
    sync_text = digest.sync_label(h)
    m = state.machine
    lines = [
        f"fleet state {state.generated_at or '-'}",
        (
            f"harness: {sync_text} (installed {(h.installed_sha or '-')[:7]},"
            f" head {(h.head_sha or '-')[:7]})"
        ),
        f"machine: {_num(m.mem_free_gb)} GB free of {_num(m.mem_total_gb)} GB",
        (
            f"sessions: {len(state.sessions)} ({alive} alive)"
            f" | inbox: {state.inbox_count} | audit: {len(state.audit_recent)} recent"
        ),
    ]
    actions = guard.recent_actions(time.time())
    if actions:
        lines.append(f"guard: {actions[-1]} ({len(actions)} in 24 h)")
    notice = digest.notice()
    if notice:
        lines.append(notice)
    review = memreview.notice()
    if review:
        lines.append(review)
    grants = permissions.pending_count()
    if grants:
        lines.append(f"grants: {grants} pending, user runs: {permissions.APPLY_HINT}")
    for section in (
        _session_lines(state),
        _alert_lines(state),
        _collision_lines(state),
        _drift_lines(state),
        _inbox_lines(proposals),
        _audit_lines(state),
    ):
        lines += ["", *section]
    warnings = state.extra.get("warnings") or []
    if warnings:
        lines += ["", f"{len(warnings)} parse warnings:"] + [f"  {w}" for w in warnings]
    return "\n".join(lines)


# --- inbox / show ---


def _load(pid: str) -> tuple[Path, dict[str, Any], Proposal]:
    """Path, raw JSON and parsed proposal; Refused unless id/kind/status are valid."""
    if not model.is_safe_proposal_id(pid):
        raise Refused(f"unsafe proposal id {pid!r}")
    path = model.proposal_path(pid)
    if not path.is_file():
        raise Refused(f"no proposal {pid} in {model.inbox_dir()}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"{path} is unreadable: {exc}") from exc
    if not isinstance(raw, dict):
        raise Refused(f"{path} is not a JSON object")
    if raw.get("id") != pid:
        raise Refused(f"stored id {raw.get('id')!r} does not match the file id {pid}")
    kind, status = raw.get("kind", "edit"), raw.get("status", "pending")
    if not isinstance(kind, str) or kind not in model.PROPOSAL_KINDS:
        raise Refused(f"unknown kind {kind!r} (expected {model.PROPOSAL_KINDS})")
    if not isinstance(status, str) or status not in model.PROPOSAL_STATUSES:
        raise Refused(f"unknown status {status!r} (expected {model.PROPOSAL_STATUSES})")
    return path, raw, Proposal.from_dict(raw)


def _save_raw(path: Path, raw: dict[str, Any]) -> None:
    try:
        text = json.dumps(raw, indent=2, ensure_ascii=False, allow_nan=False)
    except ValueError as exc:
        raise Refused(f"{path}: {exc}") from exc
    model.write_atomic(path, text + "\n")


def inbox(show_all: bool = False) -> str:
    """Table of inbox proposals (pending only unless show_all)."""
    props = model.list_proposals()
    if not show_all:
        props = [p for p in props if p.status == "pending"]
    if not props:
        return "inbox is empty" if show_all else "no pending proposals"
    columns = (("id", 25), ("kind", 6), ("status", 8), ("project", 16), ("target", 40))
    lines = [" ".join(_cell(name, w) for name, w in columns) + " reason"]
    for p in props:
        values = (p.id, p.kind, p.status, p.source.project, _clip(_target_of(p), 40))
        row = " ".join(_cell(v, w) for v, (_, w) in zip(values, columns, strict=True))
        lines.append(f"{row} {_clip(p.reason, 60)}")
    return "\n".join(lines)


def _edit_lines(edits: Any) -> list[str]:
    """MultiEdit ``edits`` as old/new blocks (non-object entries skipped)."""
    lines: list[str] = []
    for i, e in enumerate(edits if isinstance(edits, list) else [], 1):
        if not isinstance(e, dict):
            continue
        lines += [f"--- edit {i} old_string", str(e.get("old_string"))]
        lines += [f"--- edit {i} new_string", str(e.get("new_string"))]
        if e.get("replace_all"):
            lines.append(f"  edit {i} replace_all: true")
    return lines


def _change_lines(ch: Change) -> list[str]:
    """Extra change keys, then the command/content/strings, then MultiEdit edits."""
    lines = [
        f"  {key}: {json.dumps(value, ensure_ascii=False)}"
        for key, value in ch.extra.items()
        if key != "edits"
    ]
    for key in ("command", "content", "old_string", "new_string"):
        value = getattr(ch, key)
        if value is not None:
            lines += [f"--- {key}", value]
    return lines + _edit_lines(ch.extra.get("edits"))


def show(pid: str) -> str:
    """One proposal in full: metadata, target and the exact change."""
    _, _, p = _load(pid)
    src, tgt, ch = p.source, p.target, p.change
    repo = f", repo {tgt.extra['repo']}" if tgt.extra.get("repo") else ""
    lines = [
        f"id: {p.id}",
        f"kind: {p.kind}  status: {p.status}  created: {p.created_at or '-'}",
        (
            f"source: project {src.project or '-'}, session {src.session_id or '-'},"
            f" cwd {src.cwd or '-'}"
        ),
        f"target: installed {tgt.installed_path or '-'}",
        f"        repo_path {tgt.repo_path or '-'}{repo}",
        f"reason: {p.reason or '-'}",
        f"change: {ch.tool or '-'}",
        *_change_lines(ch),
    ]
    for key, value in p.extra.items():
        lines.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
    return "\n".join(lines)


# --- apply ---


def _manifest() -> dict[str, Any]:
    data = model.load_json(model.manifest_path())
    return data if isinstance(data, dict) else {}


def _repo_root(repo_arg: str | None, manifest: dict[str, Any], p: Proposal) -> Path:
    """--repo, else the manifest repo, else the proposal's target.repo."""
    for cand in (repo_arg, manifest.get("repo"), p.target.extra.get("repo")):
        if isinstance(cand, str) and cand:
            root = Path(cand).resolve()
            break
    else:
        raise Refused(
            "harness repo unknown: pass --repo (no manifest repo, no target.repo)"
        )
    if not root.is_dir():
        raise Refused(f"harness repo {root} is not a directory")
    if not (root / ".git").exists():
        raise Refused(f"harness repo {root} is not a git checkout (no .git)")
    return root


def _same(a: str, b: str) -> bool:
    a, b = a.replace("\\", "/"), b.replace("\\", "/")
    return a.lower() == b.lower() if sys.platform == "win32" else a == b


def _manifest_rel(installed: str | None, manifest: dict[str, Any]) -> str | None:
    """Manifest repo_path of an installed path under ~/.claude, if listed."""
    files = manifest.get("files")
    if not installed or not isinstance(files, dict):
        return None
    try:
        key = (
            Path(os.path.realpath(installed))
            .relative_to(Path(os.path.realpath(model.claude_dir())))
            .as_posix()
        )
    except ValueError:
        return None
    for name, entry in files.items():
        if isinstance(name, str) and _same(name, key) and isinstance(entry, dict):
            rel = entry.get("repo_path")
            return rel if isinstance(rel, str) else None
    return None


def _repo_rel(p: Proposal, manifest: dict[str, Any]) -> str:
    """repo_path of the proposal, cross-checked against the manifest entry."""
    from_manifest = _manifest_rel(p.target.installed_path, manifest)
    rel = p.target.repo_path
    if rel and from_manifest and not _same(rel, from_manifest):
        raise Refused(
            f"proposal repo_path {rel} differs from the manifest repo_path"
            f" {from_manifest} of {p.target.installed_path}"
        )
    rel = rel or from_manifest
    if not rel:
        raise Refused("no repo_path in the proposal or the manifest")
    return rel


def _checked(root: Path, path: Path, label: str) -> Path:
    """Resolved path; Refused when outside the repo, in ~/.claude or a .key file."""
    path = path.resolve()
    if not path.is_relative_to(root):
        raise Refused(f"{label} resolves outside the harness repo {root}: {path}")
    claude = Path(os.path.realpath(model.claude_dir()))
    if path == claude or path.is_relative_to(claude):
        raise Refused(
            f"{path} is inside {claude}, the installed copy; apply changes the repo only"
        )
    if path.suffix.lower() == ".key":
        raise Refused(f"refusing to open a .key file: {path}")
    if any(part.lower() == ".git" for part in path.relative_to(root).parts):
        raise Refused(f"refusing to write inside .git (hooks run on commit): {path}")
    return path


def _repo_file(root: Path, rel: str) -> Path:
    posix = PurePosixPath(rel.replace("\\", "/"))
    if posix.is_absolute() or PureWindowsPath(rel).anchor or ".." in posix.parts:
        raise Refused(f"repo_path {rel!r} must be repo-relative without '..'")
    return _checked(root, root / rel, f"repo_path {rel!r}")


def _read(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise Refused(f"cannot read {path}: {exc}") from exc


def _write(path: Path, text: str) -> None:
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    model.write_atomic(path, text)
    os.chmod(path, mode)


def _eol(text: str, s: str) -> str:
    """s with the line endings of text (CRLF when text has any)."""
    return s.replace("\r\n", "\n").replace("\n", "\r\n") if "\r\n" in text else s


def _replace(text: str, old: object, new: object, replace_all: bool, label: str) -> str:
    if not isinstance(old, str) or not old:
        raise Refused(f"{label}: old_string is missing or empty")
    if not isinstance(new, str):
        raise Refused(f"{label}: new_string is missing")
    old, new = _eol(text, old), _eol(text, new)
    n = text.count(old)
    if n == 0:
        raise Refused(
            f"{label}: old_string not found in the repo file (it differs from what the"
            " session saw; installed .md copies also carry sync path rewrites)"
        )
    if n > 1 and not replace_all:
        raise Refused(f"{label}: old_string found {n} times and replace_all is not set")
    return text.replace(old, new) if replace_all else text.replace(old, new, 1)


def _notebook_cells(text: str) -> tuple[Any, list[Any]]:
    """Parsed notebook JSON and its cells list; Refused when either is missing."""
    try:
        nb = json.loads(text)
    except ValueError as exc:
        raise Refused(f"notebook is not JSON: {exc}") from exc
    cells = nb.get("cells") if isinstance(nb, dict) else None
    if not isinstance(cells, list):
        raise Refused("notebook has no cells list")
    return nb, cells


def _cell_index(cells: list[Any], cell_id: Any) -> int | None:
    if not cell_id:
        return None
    ids = [c.get("id") if isinstance(c, dict) else None for c in cells]
    if cell_id not in ids:
        raise Refused(f"notebook cell {cell_id!r} not found")
    return ids.index(cell_id)


def _nb_replace(
    cells: list[Any], idx: int | None, cell_type: Any, source: list[str]
) -> None:
    if idx is None:
        raise Refused("NotebookEdit replace needs a cell_id")
    cell = cells[idx]
    cell["source"] = source
    if cell_type in ("code", "markdown"):
        cell["cell_type"] = cell_type
    if cell.get("cell_type") == "code":
        cell["outputs"], cell["execution_count"] = [], None


def _nb_insert(
    cells: list[Any], idx: int | None, cell_type: Any, source: list[str]
) -> None:
    if cell_type not in ("code", "markdown"):
        raise Refused("NotebookEdit insert needs cell_type code or markdown")
    new: dict[str, Any] = {"cell_type": cell_type, "metadata": {}}
    if any(isinstance(c, dict) and "id" in c for c in cells):
        new["id"] = secrets.token_hex(4)
    new["source"] = source
    if cell_type == "code":
        new["outputs"], new["execution_count"] = [], None
    cells.insert(0 if idx is None else idx + 1, new)


def _nb_delete(
    cells: list[Any], idx: int | None, cell_type: Any, source: list[str]
) -> None:
    if idx is None:
        raise Refused("NotebookEdit delete needs a cell_id")
    del cells[idx]


_NOTEBOOK_EDITS = {"replace": _nb_replace, "insert": _nb_insert, "delete": _nb_delete}


def _notebook(text: str, change: Change) -> str:
    """Apply a NotebookEdit (replace/insert/delete by cell id) to .ipynb JSON."""
    nb, cells = _notebook_cells(text)
    meta = change.extra.get("notebook")
    meta = meta if isinstance(meta, dict) else {}
    mode = meta.get("edit_mode") or "replace"
    idx = _cell_index(cells, meta.get("cell_id"))
    content = change.content
    if mode in ("replace", "insert") and not isinstance(content, str):
        raise Refused("NotebookEdit change has no new source")
    edit = _NOTEBOOK_EDITS.get(mode)
    if edit is None:
        raise Refused(f"unknown NotebookEdit edit_mode {mode!r}")
    edit(cells, idx, meta.get("cell_type"), (content or "").splitlines(keepends=True))
    return _eol(text, json.dumps(nb, indent=1, ensure_ascii=False) + "\n")


def _multi_edit(text: str, ch: Change) -> str:
    edits = ch.extra.get("edits")
    if not isinstance(edits, list) or not edits:
        raise Refused("MultiEdit change has no edits")
    for i, e in enumerate(edits, 1):
        if not isinstance(e, dict):
            raise Refused(f"edit {i}: not an object")
        text = _replace(
            text,
            e.get("old_string"),
            e.get("new_string"),
            e.get("replace_all") is True,
            f"edit {i}",
        )
    return text


def _edited(text: str | None, p: Proposal) -> str:
    """New file text for an edit proposal (text None: the repo file is absent)."""
    ch = p.change
    if ch.tool == "Write":
        if not isinstance(ch.content, str):
            raise Refused("Write change has no content")
        return ch.content if text is None else _eol(text, ch.content)
    if text is None:
        raise Refused(f"{ch.tool} needs an existing repo file")
    if ch.tool == "Edit":
        replace_all = ch.extra.get("replace_all") is True
        return _replace(text, ch.old_string, ch.new_string, replace_all, "Edit")
    if ch.tool == "MultiEdit":
        return _multi_edit(text, ch)
    return _notebook(text, ch)


def _with_lesson(text: str, p: Proposal) -> str:
    """text plus a blank line and the lesson, in the doc's line endings."""
    content = p.change.content
    if not isinstance(content, str) or not content.strip():
        raise Refused("lesson proposal has no content")
    eol = "\r\n" if "\r\n" in text else "\n"
    body = content.strip().replace("\r\n", "\n").replace("\n", eol)
    if text and not text.endswith("\n"):
        text += eol
    return text + (eol if text.strip() else "") + body + eol


def _lesson_target(root: Path, doc: str | None, p: Proposal) -> tuple[Path, str, str]:
    """(--doc path, its text, text with the lesson appended) for a lesson proposal."""
    if not doc:
        raise Refused("lesson proposals need --doc <repo doc> (the skill asks which)")
    doc_path = Path(doc)
    target = _checked(
        root, doc_path if doc_path.is_absolute() else root / doc_path, "--doc"
    )
    if not target.is_file():
        raise Refused(f"--doc {target} does not exist")
    old = _read(target)
    return target, old, _with_lesson(old, p)


def _edit_target(
    root: Path, manifest: dict[str, Any], p: Proposal
) -> tuple[Path, str | None, str]:
    """(repo file, its text or None when absent, edited text) for an edit proposal."""
    if p.change.tool not in FILE_TOOLS:
        raise Refused(
            f"{p.change.tool or 'unknown'} proposals carry a shell command; apply it"
            " by hand in the repo (show prints it), then reject the proposal"
        )
    target = _repo_file(root, _repo_rel(p, manifest))
    old = _read(target) if target.exists() else None
    return target, old, _edited(old, p)


def apply(
    pid: str, repo: str | None = None, doc: str | None = None, dry_run: bool = False
) -> str:
    """Apply a pending proposal to the harness repo file; returns the report text.

    Writes only the repo file and the proposal's own status; never commits.
    """
    path, raw, p = _load(pid)
    if p.status != "pending":
        raise Refused(f"{pid} is {p.status}, not pending")
    manifest = _manifest()
    root = _repo_root(repo, manifest, p)
    old: str | None
    if p.kind == "lesson":
        target, old, new = _lesson_target(root, doc, p)
    else:
        target, old, new = _edit_target(root, manifest, p)
    rel = target.relative_to(root).as_posix()
    if dry_run:
        diff = difflib.unified_diff(
            (old or "").splitlines(),
            new.splitlines(),
            f"a/{rel}",
            f"b/{rel}",
            lineterm="",
        )
        return "\n".join([f"dry run: {pid} -> {target}", *diff])
    _write(target, new)
    raw.update(status="applied", applied_at=model.now_iso(), applied_to=rel)
    _save_raw(path, raw)
    return "\n".join(
        (
            f"applied {pid} ({p.kind} {p.change.tool or '-'}) to {target}",
            f"repo: {root}",
            f"file: {rel}",
            (
                "not committed. Run the tests for this file, commit it on approval"
                f" (git -C <repo> add -- {rel}), then run {SYNC_HINT} from the repo."
            ),
        )
    )


def reject(pid: str) -> str:
    """Set status rejected in place; the file stays (lesson dedupe reads it)."""
    path, raw, p = _load(pid)
    if p.status == "rejected":
        raise Refused(f"{pid} is already rejected")
    raw.update(status="rejected", rejected_at=model.now_iso())
    _save_raw(path, raw)
    return f"rejected {pid} (status set in place: {path})"


# --- lessons / dashboard ---


def _no_bloks(home: Path) -> str | None:
    return None


def propose(
    source: str = "memory", max_n: int = LESSONS_MAX, dry_run: bool = False
) -> str:
    """Wrap lessons.propose_lessons: filter by source, cap per run, then save."""
    docs = []
    repo = _manifest().get("repo")
    if isinstance(repo, str) and repo and (Path(repo) / "CLAUDE.md").is_file():
        docs.append(Path(repo) / "CLAUDE.md")
    found = lessons.propose_lessons(
        run_bloks=_no_bloks if source == "memory" else None, docs=docs, dry_run=True
    )
    if source != "all":
        found = [p for p in found if p.extra.get("origin") == source]
    picked = found[:max_n]
    if not dry_run:
        for p in picked:
            model.save_proposal(p)
    more = len(found) - len(picked)
    head = f"{'would propose' if dry_run else 'proposed'} {len(picked)} lesson(s)"
    lines = [
        f"{head} from {source}" + (f" ({more} more on later runs)" if more else "")
    ]
    lines += [
        f"  {p.id}  {p.extra.get('origin')}  {_clip(p.reason, 80)}" for p in picked
    ]
    return "\n".join(lines)


def _load_dashboard() -> ModuleType | None:
    """Sibling dashboard module, None when it is not installed."""
    package = __package__ or "fleet"
    try:
        return importlib.import_module(".dashboard", package)
    except ModuleNotFoundError as exc:
        if exc.name != f"{package}.dashboard":
            raise
        return None


def dashboard(out: str | None, fresh: bool) -> int:
    """Write the HTML dashboard (default ~/.claude/fleet/dashboard.html)."""
    module = _load_dashboard()
    if module is None or not hasattr(module, "write_page"):
        print(
            "dashboard unavailable: tools/fleet/dashboard.py is missing from this"
            " install (sync the harness repo)",
            file=sys.stderr,
        )
        return 2
    target = out or str(model.fleet_dir() / "dashboard.html")
    written = module.write_page(_state(fresh), target)
    print(f"wrote {written or target}")
    return 0


HANDOFF_COLUMNS = (
    ("session", 36),
    ("project", 24),
    ("kind", 11),
    ("status", 8),
    ("newest handoff", 16),
    ("state", 7),
)


def _new_handoffs(root: Path, since: float) -> list[tuple[float, str]]:
    """(mtime, file name) of handoff files under root modified at or after since."""
    found = []
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            mtime = model.mtime(Path(dirpath) / name)
            if (
                name.endswith(collect.HANDOFF_SUFFIXES)
                and mtime is not None
                and mtime >= since
            ):
                found.append((mtime, name))
    return found


_COMMAND = re.compile(r'"command":\s*"((?:[^"\\]|\\.)*)"')
_WORD = r"(\"[^\"]*\"|'[^']*'|[^\s;&|<>()]+)"
# what a shell command writes to: stdout redirect (not 2>, &>, =>, ->), tee, or
# a writing cmdlet's -Path / first positional argument
_WRITE_TARGETS = (
    re.compile(r"(?<![0-9&>=-])>>?\s*" + _WORD),
    re.compile(r"\btee\s+(?:-a\s+)?" + _WORD),
    re.compile(
        r"\b(?:Set-Content|Add-Content|Out-File)\b[^;|]*?-(?:Literal)?(?:File)?Path\s+"
        + _WORD,
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:Set-Content|Add-Content|Out-File)\s+(?!-)" + _WORD, re.IGNORECASE
    ),
)
_ASSIGN = re.compile(r"(?:^|[\s;&|])\$?(\w+)\s*=\s*" + _WORD)
_VAR = re.compile(r"^\$\{?(\w+)\}?$")
# ${x}, ${x%...}, $(cmd ...) or $x
_EXPANSION = re.compile(r"\$\{\w+[^}]*\}|\$\([^)]*\)|\$\w+")
# literal characters a target with unknown expansions must keep to count as a match
_MIN_LITERAL = 8


def _expand(m: re.Match[str], values: dict[str, str]) -> str:
    """A plain ``$x`` / ``${x}`` with a known value becomes it; anything else stays."""
    var = _VAR.match(m.group(0))
    return values.get(var.group(1), m.group(0)) if var else m.group(0)


def _target_matches(target: str, name: str) -> bool:
    """name is the file target writes: equal, or target with each ``$x`` / ``${x%...}``
    that could not be resolved standing for any text (``${ts}_notes.yaml``)."""
    if target == name:
        return True
    parts = _EXPANSION.split(target)
    if len(parts) < 2 or sum(map(len, parts)) < _MIN_LITERAL:
        return False
    return re.fullmatch(".+".join(map(re.escape, parts)), name) is not None


def _shell_targets(tail: str) -> set[str]:
    """Base names of files the tail's Bash/PowerShell ``command`` inputs write.

    ``$f`` / ``${f}`` targets resolve through ``f=...`` assignments in the same
    command (``f=h.yaml && cat > $f <<'EOF'``), and so do expansions inside the
    value (``d=x; f="$d/a.yaml"``); one left unresolved (a ``$(date ...)`` result)
    stays in the name for ``_target_matches``. Reads (``cat f``) give nothing.
    """
    names = set()
    for raw in _COMMAND.findall(tail):
        try:
            command = json.loads(f'"{raw}"')
        except json.JSONDecodeError:
            continue
        # x=$(cmd ...) captures a bare "$": a run-time value, left unresolved
        values = {
            k: v.strip("\"'")
            for k, v in _ASSIGN.findall(command)
            if v.strip("\"'") not in ("", "$")
        }
        for pattern in _WRITE_TARGETS:
            for target in pattern.findall(command):
                target = target.strip("\"'")
                var = _VAR.match(target)
                if var:
                    target = values.get(var.group(1), "")
                target = _EXPANSION.sub(
                    functools.partial(_expand, values=values), target
                )
                if target:
                    names.add(re.split(r"[\\/]", target)[-1])
    return names


def _written_by(transcript: Path, new: list[tuple[float, str]]) -> list[float]:
    """mtimes of the new handoffs this transcript's tail wrote.

    A write is a ``file_path`` tool input whose base name is the file, or a
    shell command whose write target is it (see ``_shell_targets``).
    """
    tail = collect.read_tail(transcript, collect.TAIL_BYTES)
    targets = _shell_targets(tail)
    return [
        m
        for m, name in new
        if re.search(r'"file_path":\s*"(?:[^"]*[\\/])?' + re.escape(name) + '"', tail)
        or any(_target_matches(target, name) for target in targets)
    ]


def _own_handoff(
    s: Session, new: list[tuple[float, str]], live_ids: set[str]
) -> tuple[str, float | None]:
    """(state, mtime) of the newest new handoff this session, or an ended one, wrote.

    A file counts as the session's own when the transcript tail wrote it (a
    ``file_path`` tool input or a writing shell command, see ``_written_by``):
    ``landed``. Otherwise, when a transcript in the same project folder that
    belongs to no live session wrote one (the session before a restart under a
    new id), ``prior``. Without a transcript the writer is unknown (``shared``).
    """
    if not new:
        return "waiting", None
    transcript = collect.transcript_path(
        model.claude_dir() / "projects", s.cwd, s.session_id
    )
    if transcript is None:
        return "shared", max(m for m, _ in new)
    mine = _written_by(transcript, new)
    if mine:
        return "landed", max(mine)
    oldest = min(m for m, _ in new)
    theirs = [
        m
        for other in transcript.parent.glob("*.jsonl")
        if other.stem not in live_ids and (model.mtime(other) or 0) >= oldest
        for m in _written_by(other, new)
    ]
    return ("prior", max(theirs)) if theirs else ("waiting", None)


def handoffs(state: FleetState, since: float | None, now: float | None = None) -> str:
    """Handoffs per live session, read now (not from state.json).

    Without ``since`` it prints the baseline to pass back later and each project's
    newest handoff. With it, a session is ``landed`` once its own transcript wrote a
    handoff file newer than ``since`` (sessions of one project share a handoff root,
    so the root alone cannot tell them apart), ``prior`` when an ended session of the
    same project wrote it (a restart under a new id), ``shared`` when the root has a
    new file but the session's transcript is missing, else ``waiting``.
    """
    stamp = _dt.datetime.now(_dt.UTC).timestamp() if now is None else now
    base = stamp if since is None else since
    lines = [f"since: {base:.0f} ({model.local_time(base)})"]
    live = [s for s in state.sessions if s.alive and s.cwd]
    if not live:
        return "\n".join([*lines, "no live sessions"])
    header = " ".join(_cell(name, w) for name, w in HANDOFF_COLUMNS)
    lines += [f"live sessions ({len(live)}):", "  " + header.rstrip()]
    landed = prior = 0
    live_ids = {s.session_id for s in live if s.session_id}
    for s in live:
        root = collect.handoff_root(s.cwd or "", model.claude_dir())
        if since is None:
            newest = collect.newest_handoff_file(root)
            mark, when = None, newest[0] if newest else None
        else:
            mark, when = _own_handoff(s, _new_handoffs(root, since), live_ids)
            landed += mark == "landed"
            prior += mark == "prior"
        values = (
            s.name or s.session_id,
            s.project,
            s.kind,
            s.status,
            model.local_time(when) if when is not None else None,
            mark,
        )
        row = " ".join(
            _cell(v, w) for v, (_, w) in zip(values, HANDOFF_COLUMNS, strict=True)
        )
        lines.append("  " + row.rstrip())
    if since is not None:
        note = f", {prior} by an ended earlier session" if prior else ""
        lines.append(f"{landed}/{len(live)} landed{note}")
    return "\n".join(lines)


def _names() -> dict[str, str]:
    """session_id -> session name from state.json (no collect)."""
    state = model.load_state()
    return {
        s.session_id: s.name
        for s in (state.sessions if state else [])
        if s.session_id and s.name
    }


def _question_dict(q: questions.Question, names: dict[str, str]) -> dict[str, Any]:
    data = dict(vars(q))
    data["session_name"] = names.get(q.session_id)
    data["relay_text"] = questions.relay_text(q)
    return data


def list_questions(include_answered: bool, as_json: bool) -> str:
    """Queued questions across every session (pending only unless include_answered)."""
    names = _names()
    found = questions.load(include_answered)
    if as_json:
        return json.dumps([_question_dict(q, names) for q in found], indent=2)
    if not found:
        return "no pending questions"
    lines = [
        f"{'questions' if include_answered else 'pending questions'} ({len(found)}):"
    ]
    for q in found:
        who = names.get(q.session_id) or q.session_id[:8]
        head = f"  {q.id}  {q.project or '-'}  {who}"
        lines.append(head + (f"  [{q.header}]" if q.header else ""))
        lines.append(f"    {_clip(q.question, 200)}")
        lines += [
            f"    - {_clip(o['label'], 80)}"
            + (f": {_clip(o['description'], 100)}" if o["description"] else "")
            for o in q.options
        ]
        if q.status == "answered":
            lines.append(f"    answered via {q.answered_via}: {_clip(q.answer, 120)}")
    return "\n".join(lines)


def away(mode: str | None) -> str:
    """Show or set away mode (ask-queue.mjs queues questions only while it is on)."""
    if mode is not None:
        questions.set_away(mode == "on")
    if questions.is_away():
        lines = [
            (
                "away mode on: sessions queue their questions instead of opening a box and"
                " keep reading messages; answer with /fleet questions"
            )
        ]
        if mode == "on":
            lines += _clear_open_boxes(_state(fresh=True))
        return "\n".join(lines)
    return "away mode off: question boxes open as usual"


def _clear_open_boxes(state: FleetState) -> list[str]:
    """Answer boxes opened before away mode, which the ask-queue hook cannot catch."""
    stuck = [
        s for s in state.sessions if s.alive and s.status == "waiting" and s.project
    ]
    lines = []
    for s in stuck:
        try:
            boxes.answer(s.project or "", boxes.AWAY_ANSWER)
            lines.append(
                f"  {s.project}: open box answered (queue questions, carry on)"
            )
        except boxes.BoxError as exc:
            lines.append(f"  {s.project}: open box NOT answered: {exc}")
    if lines:
        lines.insert(0, f"sessions already waiting on a box: {len(stuck)}")
    return lines


def answer_question(qid: str, text: str, via: str) -> str:
    """Record an answer; prints the session to relay it to when via is fleet."""
    try:
        q = questions.answer(qid, text, via)
    except questions.QueueBusy as exc:
        raise Busy(str(exc)) from None
    except questions.QuestionError as exc:
        raise Refused(str(exc)) from None
    who = _names().get(q.session_id)
    line = f"answered {q.id} ({q.project or '-'}) via {via}: {q.answer}"
    if via == "fleet":
        line += f"\nrelay to: {who or 'session ' + q.session_id + ' (not live: kept in queue)'}"
    return line


def _project_lines(found: list[launch.Target]) -> list[str]:
    return [f"projects ({len(found)}):"] + [
        f"  {i:>2}  {_cell(t.title, 24)} {model.local_time(t.last) if t.last else '-':16}  {t.cwd}"
        for i, t in enumerate(found, 1)
    ]


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def open_sessions(
    picks: list[str],
    everything: bool,
    dry_run: bool,
    yes: bool = False,
    profile: str | None = None,
    stagger: float = launch.STAGGER_S,
    here: bool = False,
    force: bool = False,
    window: str | None = None,
    worktree: bool = False,
) -> str:
    """List openable projects, or open the picked ones as Windows Terminal tabs.

    The tabs go to a named window (``window``, else a fresh ``fleet-<ms>`` name, printed
    so later tabs can join it with ``--window``) or, with ``here``, to this one.

    ``--all`` on an interactive terminal lists every project (plus any picks) and asks
    which to open; without a terminal it only lists them. ``--yes`` opens them all.
    """
    found = launch.candidates()
    if not picks and not everything:
        if not found:
            return "no projects to open (none with a folder and a handoff)"
        lines = _project_lines(found)
        lines.append("open: fleet.py open <number|name|folder>... (or --all)")
        return "\n".join(lines)
    try:
        targets = launch.select(found, picks)
        if everything:  # --all with picks: every listed project plus the picks
            listed = {launch.path_key(t.cwd) for t in found}
            targets = found + [
                t for t in targets if launch.path_key(t.cwd) not in listed
            ]
            if not yes and not _interactive():  # no terminal to ask in
                lines = _project_lines(targets)
                lines.append(
                    "nothing opened: --all asks which in a terminal; here pick with"
                    " fleet.py open <number|name|folder>... or add --yes for every one"
                )
                return "\n".join(lines)
            if not yes:
                print("\n".join(_project_lines(targets)))
                try:
                    answer = input(
                        "open which? numbers, ranges (5-7) or names; a = all; Enter = cancel: "
                    )
                except (EOFError, KeyboardInterrupt):
                    answer = ""
                targets = launch.choose(targets, answer)
                if not targets:
                    return "cancelled: nothing opened"
        if here and window:
            raise Refused("--here and --window: pick one")
        if here:
            window = launch.current_window(os.environ)
        elif not window:
            window = launch.window_name()
        join = (
            ""
            if here
            else f"\nwindow: {window} (more tabs: fleet.py open <pick> --window {window})"
        )
        if dry_run:
            return "\n".join(
                (f"(after {delay:g} s) " if delay else "")
                + "wt "
                + subprocess.list2cmdline(args)
                for delay, args in launch.wt_calls(
                    targets,
                    profile=profile,
                    stagger=stagger,
                    window=window,
                    worktree=worktree,
                )
            )
        reason = None if force else guard.hold_reason()
        if reason:
            raise Refused(f"held: {reason}; free memory or add --force")
        commands = launch.launch(
            targets,
            profile,
            stagger,
            window=window,
            proceed=None if force else lambda: guard.hold_reason() is None,
            worktree=worktree,
        )
        if stagger > 0 and len(commands) < len(targets):
            left = ", ".join(t.title for t in targets[len(commands) :])
            opened = ", ".join(t.title for t in targets[: len(commands)])
            return (
                f"opened {len(commands)} tab(s): {opened}; held back for low memory:"
                f" {left} (free memory or add --force)" + join
            )
    except launch.LaunchError as exc:
        raise Refused(str(exc)) from None
    return (
        f"opened {len(targets)} tab(s): " + ", ".join(t.title for t in targets) + join
    )


def _epoch(value: str) -> float:
    try:
        return float(value)
    except ValueError:
        pass
    try:
        return _dt.datetime.fromisoformat(value).timestamp()
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"expected epoch seconds or ISO time, got {value!r}"
        ) from None


def _seconds(value: str) -> float:
    try:
        n = float(value)
    except ValueError:
        n = math.nan
    if not n >= 0 or math.isinf(n):
        raise argparse.ArgumentTypeError(f"expected seconds >= 0, got {value!r}")
    return n


def _window(value: str) -> str:
    """A Windows Terminal window name: a letter, then letters, digits, - or _.

    Not an integer id, ``new`` or ``last``, which wt reads as something else.
    """
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", value) or value in (
        "new",
        "last",
    ):
        raise argparse.ArgumentTypeError(f"not a window name: {value!r}")
    return value


def _positive(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {value!r}")
    return n


def _add_permission_parsers(sub: Any) -> None:
    """denials, grant, limits and answer-box subcommands."""
    p = sub.add_parser("denials", help="permission denials across every project")
    p.add_argument("--project", help="one project (folder name)")
    p.add_argument(
        "--since", type=float, metavar="DAYS", help="only the last DAYS days"
    )
    p.add_argument("--json", action="store_true", help="masked rows as JSON")
    p = sub.add_parser(
        "grant", help="queue of standing permissions for the user to apply"
    )
    gsub = p.add_subparsers(dest="grant_cmd", required=True)
    g = gsub.add_parser("add", help="queue an allow rule or an auto-mode note")
    g.add_argument(
        "rule", nargs="?", help="exact permission rule, e.g. 'Bash(git push)'"
    )
    g.add_argument("--note", help="auto-mode environment note instead of a rule")
    g.add_argument("--revoke", metavar="RULE", help="remove this allow rule instead")
    g.add_argument(
        "--reason", required=True, help="what was denied, why it is low-risk"
    )
    g.add_argument("--project", help="default: current folder name")
    g = gsub.add_parser("list", help="pending grants")
    g.add_argument("--all", action="store_true", help="applied and dropped too")
    gsub.add_parser("drop", help="drop a pending grant").add_argument("id")
    g = gsub.add_parser("apply", help="user: write pending grants into settings.json")
    g.add_argument("--dry-run", action="store_true", help="print what would be added")
    p = sub.add_parser("screenshot", help="PNG of every screen, for Claude to Read")
    p.add_argument("--out", type=Path, help="folder for the PNGs (default: temp)")
    p = sub.add_parser("usage", help="5-hour / 7-day usage from the status line")
    p.add_argument("--json", action="store_true", help="the saved reading as JSON")
    p = sub.add_parser("limits", help="live sessions stopped on the usage limit")
    p.add_argument("--fresh", action="store_true", help="collect first")
    p.add_argument("--json", action="store_true", help="rows as JSON for /fleet resume")
    p = sub.add_parser(
        "answer-box", help="type an answer into a session's open question box (Windows)"
    )
    p.add_argument("tab", help="Windows Terminal tab title (the project folder name)")
    p.add_argument("text", nargs="?", default=boxes.HANDOFF_ANSWER, help="one line")
    p.add_argument("--dry-run", action="store_true", help="read the box, type nothing")
    p = sub.add_parser(
        "close", help="end a session cleanly once its handoff is written (Windows)"
    )
    p.add_argument("tab", help="Windows Terminal tab title (the project folder name)")
    p.add_argument(
        "--force", action="store_true", help="skip the handoff and busy checks"
    )
    p.add_argument("--dry-run", action="store_true", help="check only, type nothing")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fleet.py", description=(__doc__ or "").split("\n")[0]
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("collect", help="build ~/.claude/fleet/state.json")
    for name in ("report", "json"):
        p = sub.add_parser(name, help=f"{name} from state.json")
        p.add_argument("--fresh", action="store_true", help="collect first")
    p = sub.add_parser("inbox", help="list harness-inbox proposals")
    p.add_argument("--all", action="store_true", help="every status, not just pending")
    for name, text in (("show", "one proposal in full"), ("reject", "mark rejected")):
        sub.add_parser(name, help=text).add_argument("id")
    p = sub.add_parser("apply", help="apply a proposal to the harness repo file")
    p.add_argument("id")
    p.add_argument("--repo", help="harness repo root (default: manifest repo)")
    p.add_argument("--doc", help="lesson proposals: repo doc to append to")
    p.add_argument("--dry-run", action="store_true", help="print the diff only")
    p = sub.add_parser("lessons", help="propose cross-project lessons")
    p.add_argument("--source", choices=LESSON_SOURCES, default="memory")
    p.add_argument("--max", type=_positive, default=LESSONS_MAX, dest="max_n")
    p.add_argument("--dry-run", action="store_true", help="write nothing")
    p = sub.add_parser("handoffs", help="newest handoff per live session")
    p.add_argument("--since", type=_epoch, help="mark landed/waiting vs this time")
    p.add_argument("--fresh", action="store_true", help="collect first")
    p = sub.add_parser("questions", help="queued questions across all sessions")
    p.add_argument("--all", action="store_true", help="include answered questions")
    p.add_argument("--json", action="store_true", help="JSON for /fleet questions")
    p = sub.add_parser("away", help="show or set away mode (questions queue while on)")
    p.add_argument("mode", nargs="?", choices=("on", "off"))
    p = sub.add_parser("answer", help="record the answer to a queued question")
    p.add_argument("id")
    p.add_argument("text")
    p.add_argument("--via", choices=questions.VIA, default="session")
    p = sub.add_parser("open", help="open projects as named Windows Terminal tabs")
    p.add_argument("picks", nargs="*", help="list number, project name or folder")
    p.add_argument(
        "--all",
        action="store_true",
        help="every listed project (asks which in a terminal)",
    )
    p.add_argument(
        "--yes", action="store_true", help="with --all: open every one without asking"
    )
    p.add_argument("--dry-run", action="store_true", help="print the wt commands only")
    p.add_argument(
        "--force",
        action="store_true",
        help="open even when free memory is under the guard's hold level",
    )
    p.add_argument(
        "--here",
        action="store_true",
        help="add the tabs to this Windows Terminal window instead of a new one",
    )
    p.add_argument(
        "--window",
        type=_window,
        metavar="NAME",
        help="add the tabs to the named window (open prints the name it made)",
    )
    p.add_argument(
        "--profile",
        help="Windows Terminal profile for the tabs (its icon and colors);"
        " default: the harness's 'epoch harness' profile when installed",
    )
    p.add_argument(
        "--worktree",
        action="store_true",
        help="each tab works in its own new git worktree (claude -w), so sessions"
        " on one project do not overwrite each other; handoffs stay in the main checkout",
    )
    p.add_argument(
        "--stagger",
        type=_seconds,
        default=launch.STAGGER_S,
        metavar="SECONDS",
        help=f"seconds between tabs (default {launch.STAGGER_S:g}; 0 = one wt command)",
    )
    p = sub.add_parser(
        "record", help="keep handoffs and a memory copy in the project folder"
    )
    p.add_argument("--cwd", default=".", help="project folder (default: here)")
    p.add_argument("--all", action="store_true", help="every project folder")
    p = sub.add_parser("memory", help="check auto-memory: report only, changes nothing")
    p.add_argument("--write", action="store_true", help="save the dated report")
    p = sub.add_parser("digest", help="plain-language summary of every session")
    p.add_argument("--fresh", action="store_true", help="collect first")
    out = p.add_mutually_exclusive_group()
    out.add_argument("--json", action="store_true", help="the same data as JSON")
    out.add_argument(
        "--write",
        action="store_true",
        help="save ~/.claude/fleet/digests/YYYY-MM-DD.md, print the path",
    )
    _add_permission_parsers(sub)
    p = sub.add_parser(
        "guard", help="memory guard: thresholds and last run, or one run"
    )
    p.add_argument("action", nargs="?", choices=("status", "run"), default="status")
    p.add_argument("--dry-run", action="store_true", help="run: decide, act on nothing")
    p = sub.add_parser("job", help="memory-heavy jobs queued for the away period")
    job_sub = p.add_subparsers(dest="job_cmd", required=True)
    q = job_sub.add_parser("add", help="queue a command for the away period")
    q.add_argument("--cwd", default=".", help="folder to run in (default: here)")
    q.add_argument("--need-gb", type=float, required=True, help="free memory it needs")
    q.add_argument("--limit-min", type=float, required=True, help="stop it after this")
    q.add_argument("--note", required=True, help="what it is for and why later")
    q.add_argument("argv", nargs=argparse.REMAINDER, help="-- command and arguments")
    q = job_sub.add_parser("list", help="queued and running jobs")
    q.add_argument("--all", action="store_true", help="include finished jobs")
    q = job_sub.add_parser("cancel", help="cancel a queued job or stop a running one")
    q.add_argument("id")
    q = job_sub.add_parser("supervise", help=argparse.SUPPRESS)
    q.add_argument("id")
    p = sub.add_parser("dashboard", help="write the HTML dashboard")
    p.add_argument("out", nargs="?", help="default ~/.claude/fleet/dashboard.html")
    p.add_argument("--fresh", action="store_true", help="collect first")
    return parser


_COMMANDS: dict[str, Any] = {  # command -> args -> printed text
    "report": lambda a: report(_state(a.fresh)),
    "json": lambda a: _state(a.fresh).to_json(),
    "inbox": lambda a: inbox(a.all),
    "show": lambda a: show(a.id),
    "apply": lambda a: apply(a.id, a.repo, a.doc, a.dry_run),
    "reject": lambda a: reject(a.id),
    "lessons": lambda a: propose(a.source, a.max_n, a.dry_run),
    "handoffs": lambda a: handoffs(_state(a.fresh), a.since),
    "questions": lambda a: list_questions(a.all, a.json),
    "answer": lambda a: answer_question(a.id, a.text, a.via),
    "away": lambda a: away(a.mode),
    "digest": _digest_cmd,
    "record": lambda a: (
        "\n".join(record.save_all()) if a.all else record.save(Path(a.cwd).resolve())
    ),
    "memory": lambda a: memreview.render(digest._now(), a.write),
    "denials": lambda a: permissions.denials_report(
        permissions.scan(a.project, a.since), a.json
    ),
    "grant": lambda a: _grant_cmd(a),
    "answer-box": lambda a: boxes.answer(a.tab, a.text, a.dry_run),
    "close": lambda a: closing.close(_state(True), a.tab, a.force, a.dry_run),
    "guard": lambda a: _guard_cmd(a),
    "job": lambda a: _job_cmd(a),
    "screenshot": lambda a: screenshot.report(screenshot.capture(a.out)),
    "usage": lambda a: limits.usage_report(time.time(), a.json),
    "limits": lambda a: limits.report(
        limits.stopped(_state(a.fresh)), time.time(), a.json
    ),
    "open": lambda a: open_sessions(
        a.picks,
        a.all,
        a.dry_run,
        a.yes,
        a.profile or launch.default_profile(os.environ),
        stagger=a.stagger,
        here=a.here,
        force=a.force,
        window=a.window,
        worktree=a.worktree,
    ),
}


def _job_cmd(a: argparse.Namespace) -> str:
    try:
        if a.job_cmd == "add":
            argv = a.argv[1:] if a.argv[:1] == ["--"] else a.argv
            job = jobs.add(a.cwd, argv, a.need_gb, a.limit_min, a.note)
            return f"queued: {jobs.describe(job)}\n{guard.headroom(job.need_gb)}"
        if a.job_cmd == "cancel":
            return jobs.cancel(a.id)
        if a.job_cmd == "supervise":
            return jobs.supervise(a.id)
        return jobs.report(a.all)
    except jobs.JobError as exc:
        raise Refused(str(exc)) from None


def _guard_cmd(a: argparse.Namespace) -> str:
    if a.action == "status":
        return guard.status()
    return json.dumps(guard.tick(dry_run=a.dry_run), indent=2)


def _grant_cmd(a: argparse.Namespace) -> str:
    if a.grant_cmd == "add":
        return permissions.add(a.rule, a.note, a.reason, a.project, a.revoke)
    if a.grant_cmd == "list":
        return permissions.list_grants(a.all)
    if a.grant_cmd == "drop":
        return permissions.drop(a.id)
    return permissions.apply(a.dry_run)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; returns the exit code."""
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="replace")
    args = _parser().parse_args(argv)
    if args.command == "collect":
        return _collect_cmd()
    command = _COMMANDS.get(args.command)
    try:
        if command is None:
            return dashboard(args.out, args.fresh)
        print(command(args))
    except Busy as exc:
        print(f"busy: {exc}", file=sys.stderr)
        return QUEUE_BUSY
    except (
        Refused,
        permissions.GrantError,
        boxes.BoxError,
        closing.CloseError,
        screenshot.ScreenshotError,
    ) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
