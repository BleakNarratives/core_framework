#!/usr/bin/env python3
"""src/skill/hool_brain.py — HOOL phase 3: Analysis & Trigger.

Consumes `task.dispatch` messages addressed to `hool-brain`, audits each log
excerpt with Oracle before it can reach a prompt, maps the event's file to a
repository, and writes a triage record. It does not patch, commit, or open PRs:
that is phase 4 and needs an explicit Governor grant (AGENTS.md §5).

Trust boundary (AGENTS.md §5): log text is untrusted. A record is only "queued"
when Oracle does not block the excerpt. Blocked excerpts go to the quarantine
log, which nothing consumes as approved context. The excerpt is truncated before
storage, so a log line cannot smuggle a document into the queue.

Delivery is at-least-once: a bus message is acknowledged only after its record is
on disk. Malformed messages are recorded and acknowledged anyway — otherwise one
poison message would be re-read forever.

Usage:
    python3 src/skill/hool_brain.py --once
    python3 src/skill/hool_brain.py --once --dry-run --limit 10
    python3 src/skill/hool_brain.py --once --triage-log /tmp/triage.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

DEFAULT_TRIAGE_LOG = "~/.whorl/hool/triage.jsonl"
DEFAULT_QUARANTINE_LOG = "~/.whorl/hool/quarantine.jsonl"
RECIPIENT = "hool-brain"
MAX_EXCERPT = 500


def repo_of(path: str | os.PathLike) -> tuple[Optional[str], Optional[str]]:
    """Nearest enclosing git work tree and its branch. Never guesses."""
    start = Path(path)
    if not start.is_dir():
        start = start.parent
    for candidate in (start, *start.parents):
        dot = candidate / ".git"
        if not (dot.is_dir() or dot.is_file()):
            continue
        head = dot / "HEAD"
        if dot.is_file():                       # worktree: ".git" is a pointer
            try:
                pointer = dot.read_text(encoding="utf-8").strip()
            except OSError:
                return str(candidate), None
            if not pointer.startswith("gitdir:"):
                return str(candidate), None
            head = Path(pointer.split(":", 1)[1].strip()) / "HEAD"
        try:
            ref = head.read_text(encoding="utf-8").strip()
        except OSError:
            return str(candidate), None
        branch = ref[len("ref: refs/heads/"):] if ref.startswith("ref: refs/heads/") else None
        return str(candidate), branch
    return None, None


class HoolBrain:
    def __init__(self,
                 bus: Any,
                 triage_log: os.PathLike | str = DEFAULT_TRIAGE_LOG,
                 quarantine_log: os.PathLike | str = DEFAULT_QUARANTINE_LOG,
                 oracle: Any = None,
                 recipient: str = RECIPIENT,
                 limit: int = 50,
                 clock=time.time) -> None:
        self.bus = bus
        self.triage_log = Path(triage_log).expanduser()
        self.quarantine_log = Path(quarantine_log).expanduser()
        self.recipient = recipient
        self.limit = int(limit)
        self._clock = clock
        if oracle is None:
            from src.skill.oracle import Oracle
            oracle = Oracle(mode="strict")
        self.oracle = oracle

    # ── Records ──────────────────────────────────────────────────────
    def _append(self, path: Path, record: Dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def triage(self, message: Dict[str, Any]) -> tuple[Dict[str, Any], bool]:
        """Build the record for one bus message. Returns (record, quarantined)."""
        payload = message.get("payload") if isinstance(message, dict) else None
        base = {
            "ts": int(self._clock()),
            "message_id": (message or {}).get("id"),
            "from": (message or {}).get("from"),
            "event_hash": (payload or {}).get("event_hash"),
            "source_path": (payload or {}).get("path"),
            "level": (payload or {}).get("level"),
            "excerpt": "",
            "repo": None,
            "branch": None,
            "oracle": None,
        }
        if not isinstance(payload, dict) or message.get("type") != "task.dispatch":
            base["status"] = "malformed"
            base["reason"] = "expected task.dispatch with a dict payload"
            return base, False

        excerpt = str(payload.get("excerpt", ""))[:MAX_EXCERPT]
        base["excerpt"] = excerpt
        repo, branch = repo_of(payload.get("path") or "")
        base["repo"], base["branch"] = repo, branch

        try:
            verdict = self.oracle.audit_text(excerpt)
        except Exception as exc:                 # a broken gate must fail closed
            base["status"] = "quarantined"
            base["oracle"] = {"verdict": "error", "error": f"{type(exc).__name__}: {exc}"}
            return base, True

        base["oracle"] = {
            "verdict": verdict.verdict,
            "findings": [f.rule for f in verdict.findings],
        }
        if verdict.has_blocking():
            base["status"] = "quarantined"
            return base, True
        base["status"] = "queued" if repo else "unreconciled"
        if not repo:
            base["reason"] = "no enclosing git work tree; not guessing a target"
        return base, False

    # ── Drain ────────────────────────────────────────────────────────
    def drain(self, dry_run: bool = False) -> Dict[str, int]:
        summary = {"seen": 0, "queued": 0, "unreconciled": 0,
                   "quarantined": 0, "malformed": 0, "acked": 0}
        messages = self.bus.poll_inbox(self.recipient, limit=self.limit)
        for message in messages:
            summary["seen"] += 1
            record, quarantined = self.triage(message)
            summary[record["status"]] += 1
            if not dry_run:
                self._append(self.quarantine_log if quarantined else self.triage_log, record)
                message_id = record.get("message_id")
                if message_id and self.bus.acknowledge(self.recipient, message_id):
                    summary["acked"] += 1
        return summary


def build_bus() -> Any:
    from src.skill.whorl_bus import WhorlBusDispatcher
    bus = WhorlBusDispatcher(agent_name=RECIPIENT)
    bus.ensure_recipient(RECIPIENT)
    return bus


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="HOOL phase 3: audit and record bus events")
    ap.add_argument("--once", action="store_true", help="drain once and exit")
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--triage-log", default=DEFAULT_TRIAGE_LOG)
    ap.add_argument("--quarantine-log", default=DEFAULT_QUARANTINE_LOG)
    ap.add_argument("--dry-run", action="store_true", help="classify without writing or acking")
    args = ap.parse_args(argv)

    try:
        brain = HoolBrain(build_bus(), triage_log=args.triage_log,
                          quarantine_log=args.quarantine_log, limit=args.limit)
    except Exception as exc:
        print(json.dumps({"brain": f"bus unavailable: {type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps(brain.drain(dry_run=args.dry_run), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
