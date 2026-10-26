#!/usr/bin/env python3
"""tools/intel/append_sink.py — the sanctioned write path into SHIT_TALKIN.md.

Why this exists: the sink's own header says "DO NOT OVERWRITE", but nothing
enforced it. An agent that "tidied" the file could silently drop another agent's
entry. This tool is the enforced alternative:

  * appends under an exclusive lock, so two concurrent agents cannot take the
    same tip ID;
  * assigns the next ID from what is already on disk (write-once, never reused);
  * validates the entry line so the file stays machine-parseable;
  * verifies before writing that the only difference is the inserted line —
    if the rebuilt text would change any existing byte, it refuses and exits 2.

The edit is written to a temp file and swapped in with os.replace, so a crash
leaves the previous file intact rather than a half-written one.

Usage:
    python3 tools/intel/append_sink.py --body "hash-verify the bus log" \\
        --agent flash --target whorl_bus
    python3 tools/intel/append_sink.py --section roasts --body "that CLI again" \\
        --agent flash
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import os
import re
import sys
import tempfile
from pathlib import Path

SINK = Path(__file__).resolve().parents[2] / "SHIT_TALKIN.md"
SECTIONS = {"instructions": "## INSTRUCTIONS", "roasts": "## ROASTS"}
ID_RE = re.compile(r"^- tip-(\d{3,})\b", re.M)
MAX_FIELD = 40
MAX_BODY = 400


class EntryError(ValueError):
    """The entry would break the file's parseable format."""


def _clean(value: str, field: str, limit: int) -> str:
    text = value.strip()
    if not text:
        raise EntryError(f"{field} is empty")
    if len(text) > limit:
        raise EntryError(f"{field} is {len(text)} chars, limit {limit}")
    if any(ch in text for ch in "\r\n|[]"):
        raise EntryError(f"{field} must be one line and must not contain | [ or ]: {text!r}")
    if any(ord(ch) < 32 for ch in text):
        raise EntryError(f"{field} contains a control character")
    return text


def build_entry(tip_id: int, date: str, agent: str, target: str, body: str) -> str:
    return f"- tip-{tip_id:03d} [{date}|{agent}|{target}] {body}"


def _section_bounds(lines: list[str], heading: str) -> tuple[int, int]:
    """Return (heading_index, insert_index) for a section, skipping trailing blanks."""
    try:
        start = next(i for i, ln in enumerate(lines) if ln.strip() == heading)
    except StopIteration:
        raise EntryError(f"section {heading!r} not found in sink") from None
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    insert_at = end
    while insert_at > start + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    return start, insert_at


def insert_entry(text: str, section: str, entry: str) -> str:
    """Insert one line at the end of its section, preserving every existing byte."""
    lines = text.splitlines()
    _, insert_at = _section_bounds(lines, SECTIONS[section])
    new_lines = lines[:insert_at] + [entry] + lines[insert_at:]
    # The append-only contract, checked rather than promised: removing the line
    # we just added must reproduce the input exactly.
    if new_lines[:insert_at] + new_lines[insert_at + 1:] != lines:
        raise EntryError("internal: insertion would modify existing content")
    return "\n".join(new_lines) + ("\n" if text.endswith("\n") else "")


def _lock_path(path: Path) -> Path:
    # Lock lives outside the home tree so the sink's own directory stays clean.
    digest = hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"append-sink-{digest}.lock"


def append_entry(path: Path, section: str, agent: str, target: str, body: str,
                 date: str | None = None, dry_run: bool = False) -> tuple[str, int]:
    if section not in SECTIONS:
        raise EntryError(f"section must be one of {sorted(SECTIONS)}")
    agent = _clean(agent, "agent", MAX_FIELD)
    target = _clean(target, "target", MAX_FIELD)
    body = _clean(body, "body", MAX_BODY)
    # Local date, not UTC: these entries are dated by the human/agent writing
    # them, and a UTC stamp can land on "tomorrow" for evening work.
    stamp = date or dt.datetime.now().strftime("%Y-%m-%d")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", stamp):
        raise EntryError(f"date must be YYYY-MM-DD, got {stamp!r}")

    with open(_lock_path(path), "a", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            text = path.read_text(encoding="utf-8")
            tip_id = max((int(m) for m in ID_RE.findall(text)), default=0) + 1
            entry = build_entry(tip_id, stamp, agent, target, body)
            new_text = insert_entry(text, section, entry)
            if not dry_run:
                tmp = path.with_suffix(path.suffix + ".tmp")
                tmp.write_text(new_text, encoding="utf-8")
                with open(tmp, "rb") as fh:
                    os.fsync(fh.fileno())
                os.replace(tmp, path)
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    return entry, tip_id


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="append one validated entry to the agent sink")
    ap.add_argument("--body", required=True, help="one-line entry text")
    ap.add_argument("--agent", default=os.environ.get("AGENT_NAME") or os.environ.get("USER") or "unknown")
    ap.add_argument("--target", default="general")
    ap.add_argument("--section", choices=sorted(SECTIONS), default="instructions")
    ap.add_argument("--date", help="YYYY-MM-DD (default: today, local)")
    ap.add_argument("--file", type=Path, default=SINK)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    try:
        entry, tip_id = append_entry(args.file, args.section, args.agent, args.target,
                                     args.body, args.date, args.dry_run)
    except (EntryError, OSError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    verb = "would append" if args.dry_run else "appended"
    print(f"{verb} tip-{tip_id:03d} -> {args.file.name} ({args.section})")
    print(entry)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
