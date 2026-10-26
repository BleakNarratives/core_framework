#!/usr/bin/env python3
"""src/skill/hool_ingest.py — HOOL phase 1: bounded log ingest onto the Whorl bus.

Poll, do not watch. `fswatch` and `watchdog` are not installed here and are not
required: each pass stats the configured sources (inode + mtime_ns + size) and
reads only the bytes written since the previous pass. A changed inode is treated
as rotation, and a shrunk file as truncation; both restart at offset 0.

Trust boundary (AGENTS.md §5): log text is untrusted input. This module only
reads, hashes, and truncates it. It never executes, evaluates, or interpolates
log content, and it does not hand it to a model. The receiving agent must still
pass any excerpt through `oracle.Oracle.audit_text` before it reaches a prompt.

Delivery is best-effort and at-least-once: the offset state is saved only after
dispatch, so a crash between the two repeats events rather than dropping them.
The bus's `DuplicateCallGuard` is what absorbs those repeats (pass
`--dedupe-window`). With no bus — or no `~/.whorl` — `poll()` still returns
events and the CLI still reports them; nothing raises into the caller.

Usage:
    python3 src/skill/hool_ingest.py --once
    python3 src/skill/hool_ingest.py --interval 30 --dedupe-window 300
    python3 src/skill/hool_ingest.py --source ~/model_router.log --all-lines --no-deliver
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

# Running this file as a script (the systemd unit does) puts only src/skill on
# sys.path, so `from src.skill...` would fail. Put the repo root there once.
_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

DEFAULT_SOURCES = ("~/model_router.log", "~/.npm/_logs/*.log")
DEFAULT_STATE = "~/.whorl/hool/ingest_state.json"
LEVEL_WORDS = re.compile(r"\b(ERROR|CRITICAL|FATAL|WARN(?:ING)?|TRACEBACK)\b", re.I)
ERROR_LEVELS = ("error", "warning")


def level_of(line: str) -> Optional[str]:
    """Map a log line to a coarse level; None when the line carries no marker."""
    match = LEVEL_WORDS.search(line)
    if not match:
        return None
    word = match.group(1).upper()
    return "warning" if word.startswith("WARN") else "error"


def event_hash(path: str, line: str) -> str:
    """Stable key for a log event: same file + same normalized line => same key."""
    normalized = " ".join(line.split())
    return hashlib.sha256(f"{path}\0{normalized}".encode("utf-8", "replace")).hexdigest()[:32]


class LogPoller:
    def __init__(self,
                 sources: Sequence[str] = DEFAULT_SOURCES,
                 state_path: os.PathLike | str = DEFAULT_STATE,
                 max_bytes: int = 1024 * 1024,
                 max_age_days: Optional[float] = 14.0,
                 excerpt_chars: int = 500,
                 levels: Optional[Sequence[str]] = ERROR_LEVELS,
                 bus: Any = None,
                 recipient: str = "hool-brain",
                 clock=time.time) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes must be > 0")
        self.sources = tuple(sources)
        self.state_path = Path(state_path).expanduser()
        self.max_bytes = int(max_bytes)
        self.max_age_days = max_age_days
        self.excerpt_chars = int(excerpt_chars)
        self.levels = tuple(levels) if levels is not None else None
        self.bus = bus
        self.recipient = recipient
        self._clock = clock
        self.state: Dict[str, Dict[str, Any]] = {}
        # Offsets are loaded once per process: re-reading the state file on every
        # poll would discard offsets this instance has not saved yet.
        self._state_loaded = False

    # ── Files ────────────────────────────────────────────────────────
    def resolve_sources(self) -> List[Path]:
        found: Dict[str, Path] = {}
        for pattern in self.sources:
            for raw in glob.glob(os.path.expanduser(pattern)):
                path = Path(raw)
                try:
                    if path.is_file():
                        found[str(path.resolve())] = path
                except OSError:
                    continue
        return [found[k] for k in sorted(found)]

    # ── State ────────────────────────────────────────────────────────
    def load_state(self) -> Dict[str, Dict[str, Any]]:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # Missing or corrupt state means "start over", never "assume clean".
            self.state = {}
            self._state_loaded = True
            return self.state
        self.state = data if isinstance(data, dict) else {}
        self._state_loaded = True
        return self.state

    def save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self.state_path)

    # ── Read ─────────────────────────────────────────────────────────
    def _read_new(self, path: Path, prev: Dict[str, Any], stat: os.stat_result) -> List[Dict[str, Any]]:
        offset = int(prev.get("offset", 0) or 0)
        if prev.get("ino") != stat.st_ino or stat.st_size < offset:
            offset = 0                      # rotation or truncation
        if prev.get("mtime_ns") == stat.st_mtime_ns and prev.get("size") == stat.st_size:
            return []                       # untouched

        start = max(offset, stat.st_size - self.max_bytes)
        with open(path, "rb") as fh:
            fh.seek(start)
            raw = fh.read(stat.st_size - start)

        chunks = raw.split(b"\n")
        partial = chunks.pop()              # incomplete trailing line: re-read next pass
        consumed = len(raw) - len(partial)
        self.state[str(path)] = {
            "ino": stat.st_ino,
            "mtime_ns": stat.st_mtime_ns,
            "size": stat.st_size,
            "offset": start + consumed,
            "read_at": int(self._clock()),
        }
        return self._events(path, chunks)

    def _events(self, path: Path, chunks: Iterable[bytes]) -> List[Dict[str, Any]]:
        key_path = str(path)
        events: List[Dict[str, Any]] = []
        for chunk in chunks:
            if not chunk.strip():
                continue
            line = chunk.decode("utf-8", "replace").rstrip()
            level = level_of(line)
            if self.levels is not None and level not in self.levels:
                continue
            events.append({
                "event_hash": event_hash(key_path, line),
                "path": key_path,
                "level": level or "info",
                "excerpt": line[: self.excerpt_chars],
                "bytes": len(chunk),
            })
        return events

    def poll(self) -> List[Dict[str, Any]]:
        """One pass over every source. Pure read + state update; never sends."""
        if not self._state_loaded:
            self.load_state()
        events: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for path in self.resolve_sources():
            key = str(path)
            seen.add(key)
            try:
                stat = path.stat()
            except OSError:
                continue
            if self.max_age_days is not None:
                age_days = (self._clock() - stat.st_mtime) / 86400.0
                if age_days > self.max_age_days:
                    continue
            events.extend(self._read_new(path, self.state.get(key, {}), stat))
        for stale in set(self.state) - seen:
            self.state.pop(stale, None)     # do not accumulate state for deleted logs
        return events

    # ── Delivery ─────────────────────────────────────────────────────
    def deliver(self, events: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        if not events:
            return {"delivered": 0, "blocked": 0, "failed": 0}
        if self.bus is None:
            return {"delivered": 0, "blocked": 0, "failed": 0, "reason": "no bus"}
        ensure = getattr(self.bus, "ensure_recipient", None)
        if callable(ensure):
            try:
                ensure(self.recipient)
            except Exception:
                pass                        # bus contract: degradation, not failure
        delivered = blocked = failed = 0
        last_error = ""
        for event in events:
            payload = {"event_hash": event["event_hash"], "path": event["path"],
                       "level": event["level"], "excerpt": event["excerpt"]}
            try:
                result = self.bus.send(self.recipient, "task.dispatch", payload)
            except Exception as exc:        # a raise here is a real fault: report it
                failed += 1
                last_error = f"{type(exc).__name__}: {exc}"
                continue
            if isinstance(result, dict) and result.get("dedup_blocked"):
                blocked += 1
            else:
                delivered += 1
        summary = {"delivered": delivered, "blocked": blocked, "failed": failed}
        if last_error:
            summary["last_error"] = last_error
        return summary

    def run_once(self) -> Dict[str, Any]:
        events = self.poll()
        summary = self.deliver(events)
        self.save_state()
        summary["events"] = len(events)
        summary["state"] = str(self.state_path)
        return summary


def build_bus(dedupe_window: float, state_dir: Path) -> Any:
    """Create the Whorl bus dispatcher; duplicate suppression lives in the guard."""
    try:
        from .whorl_bus import WhorlBusDispatcher
    except ImportError:                     # run as a script, not a package module
        from src.skill.whorl_bus import WhorlBusDispatcher

    guard = None
    if dedupe_window > 0:
        from src.skill.governor import DuplicateCallGuard
        guard = DuplicateCallGuard(window_s=dedupe_window, action_on_loop="block",
                                   audit_path=str(state_dir / "dedupe_audit.jsonl"))
    return WhorlBusDispatcher(agent_name="hool-ingest", dedupe_guard=guard)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="bounded log ingest onto the Whorl bus")
    ap.add_argument("--source", action="append", dest="sources",
                    help="log path or glob (repeatable; default: %s)" % ", ".join(DEFAULT_SOURCES))
    ap.add_argument("--state", default=DEFAULT_STATE, help=f"offset state file (default: {DEFAULT_STATE})")
    ap.add_argument("--once", action="store_true",
                    help="run a single pass and exit (systemd oneshot)")
    ap.add_argument("--interval", type=float, default=0.0,
                    help="seconds between passes; ignored with --once")
    ap.add_argument("--max-bytes", type=int, default=1024 * 1024, help="max bytes read per file per pass")
    ap.add_argument("--max-age-days", type=float, default=14.0,
                    help="skip files older than this; 0 disables the check")
    ap.add_argument("--excerpt-chars", type=int, default=500)
    ap.add_argument("--all-lines", action="store_true", help="forward unmarked lines too (level=info)")
    ap.add_argument("--no-deliver", action="store_true", help="poll and report without sending")
    ap.add_argument("--dedupe-window", type=float, default=300.0,
                    help="pass to DuplicateCallGuard; 0 disables duplicate suppression")
    args = ap.parse_args(argv)

    state_path = Path(args.state).expanduser()
    bus = None
    if not args.no_deliver:
        try:
            bus = build_bus(args.dedupe_window, state_path.parent)
        except Exception as exc:
            print(json.dumps({"delivery": f"bus unavailable: {type(exc).__name__}: {exc}"}))

    poller = LogPoller(
        sources=tuple(args.sources) if args.sources else DEFAULT_SOURCES,
        state_path=state_path,
        max_bytes=args.max_bytes,
        max_age_days=args.max_age_days if args.max_age_days > 0 else None,
        excerpt_chars=args.excerpt_chars,
        levels=None if args.all_lines else ERROR_LEVELS,
        bus=bus,
    )

    while True:
        print(json.dumps(poller.run_once(), sort_keys=True))
        if args.once or args.interval <= 0:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
