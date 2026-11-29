#!/usr/bin/env python3
"""Build a live, evidence-linked outline of overlapping Python tooling.

Read-only with respect to scanned sources. `inspect_overlap()` returns the
current Markdown outline in memory; this module does not print or save it.
"""
from __future__ import annotations

import ast
import itertools
import os
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
DEFAULT_SCOPES = ("tools/introspection", "tools/curator")
PRUNED_DIRS = {
    ".git", ".hg", ".svn", "__pycache__", ".venv", "venv", "env",
    "node_modules", ".mypy_cache", ".pytest_cache", "build", "dist",
}
PLACEHOLDER_RE = re.compile(
    r"\b(TODO|FIXME|TBD|NotImplementedError|placeholder|stub)\b", re.IGNORECASE
)
IGNORED_SYMBOLS = {"main", "run", "cli", "__init__", "setUp", "tearDown"}


@dataclass
class CallableEvidence:
    name: str
    path: str
    line: int
    signature: str
    identifiers: frozenset[str]


@dataclass
class FileEvidence:
    path: str
    lines: int
    functions: int
    classes: int
    parse_error: str | None
    print_lines: list[int]
    persistence_lines: list[int]
    placeholder_lines: list[tuple[int, str]]


def _identifier_set(node: ast.AST) -> frozenset[str]:
    found = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            found.add(child.id)
        elif isinstance(child, ast.Attribute):
            found.add(child.attr)
        elif isinstance(child, ast.arg):
            found.add(child.arg)
    return frozenset(found)


def _call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    try:
        return f"{node.name}({ast.unparse(node.args)})"
    except (AttributeError, ValueError):
        return f"{node.name}(…)"


def analyze_file(path: Path, root: Path) -> tuple[FileEvidence, list[CallableEvidence]]:
    relative = path.relative_to(root).as_posix()
    try:
        source = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return FileEvidence(relative, 0, 0, 0, f"unreadable: {exc}", [], [], []), []

    lines = source.splitlines()
    placeholder_lines = [
        (number, text.strip()[:180])
        for number, text in enumerate(lines, 1)
        if PLACEHOLDER_RE.search(text)
    ]
    try:
        tree = ast.parse(source, filename=relative)
    except SyntaxError as exc:
        return FileEvidence(
            relative, len(lines), 0, 0,
            f"syntax error at line {exc.lineno}: {exc.msg}", [], [], placeholder_lines,
        ), []

    functions = [
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    classes = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    print_lines = []
    persistence_lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node)
        if name == "print":
            print_lines.append(node.lineno)
        if name in {"write", "write_text", "write_bytes", "dump", "dump_all", "writerow"}:
            persistence_lines.append(node.lineno)

    callables = []
    for node in functions:
        if node.name.startswith("test_") or node.name in IGNORED_SYMBOLS:
            continue
        callables.append(CallableEvidence(
            node.name, relative, node.lineno, _signature(node), _identifier_set(node),
        ))
    evidence = FileEvidence(
        relative, len(lines), len(functions), len(classes), None,
        sorted(print_lines), sorted(persistence_lines), placeholder_lines,
    )
    return evidence, callables


def discover(root: Path, scopes: list[str]) -> tuple[list[FileEvidence], list[CallableEvidence]]:
    files: list[FileEvidence] = []
    callables: list[CallableEvidence] = []
    for scope in scopes:
        candidate = (root / scope).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"scope escapes scan root: {scope}") from exc
        if not candidate.is_dir():
            raise ValueError(f"scope is not a directory: {scope}")
        for dirpath, dirnames, filenames in os.walk(candidate):
            dirnames[:] = sorted(
                name for name in dirnames
                if name not in PRUNED_DIRS and not name.startswith(".")
            )
            for filename in sorted(filenames):
                if filename.endswith(".py"):
                    evidence, found = analyze_file(Path(dirpath) / filename, root)
                    files.append(evidence)
                    callables.extend(found)
    files.sort(key=lambda item: item.path)
    callables.sort(key=lambda item: (item.name, item.path, item.line))
    return files, callables


def _jaccard(left: frozenset[str], right: frozenset[str]) -> float:
    union = left | right
    return len(left & right) / len(union) if union else 0.0


def overlap_groups(callables: list[CallableEvidence]) -> list[dict]:
    by_name: dict[str, list[CallableEvidence]] = defaultdict(list)
    for item in callables:
        by_name[item.name].append(item)
    groups = []
    for name, definitions in by_name.items():
        if len({item.path for item in definitions}) < 2:
            continue
        similarities = [
            _jaccard(left.identifiers, right.identifiers)
            for left, right in itertools.combinations(definitions, 2)
            if left.path != right.path
        ]
        mean = sum(similarities) / len(similarities) if similarities else 0.0
        groups.append({
            "name": name,
            "definitions": definitions,
            "files": len({item.path for item in definitions}),
            "mean_similarity": mean,
        })
    return sorted(
        groups,
        key=lambda group: (-group["files"], -group["mean_similarity"], group["name"]),
    )


def render_outline(root: Path, scopes: list[str], files: list[FileEvidence],
                   callables: list[CallableEvidence]) -> str:
    groups = overlap_groups(callables)
    parsed = [item for item in files if item.parse_error is None]
    syntax_errors = [item for item in files if item.parse_error]
    total_prints = sum(len(item.print_lines) for item in parsed)
    total_writes = sum(len(item.persistence_lines) for item in parsed)
    total_markers = sum(len(item.placeholder_lines) for item in files)
    generated = datetime.now(timezone.utc).isoformat(timespec="seconds")

    out = [
        "# LIVE OVERLAP OUTLINE — generated from this checkout",
        "",
        f"- Generated at: `{generated}`",
        f"- Scanned root: `{root}`",
        f"- Scope: {', '.join(f'`{scope}`' for scope in scopes)}",
        "- Method: Python AST inventory; repeated callable names across files;",
        "  identifier-set Jaccard similarity (a lead, not proof of equivalent behavior).",
        "- Safety: source files are read-only; the report is returned in memory and never saved here.",
        "",
        "## Observed inventory",
        "",
        f"- Python files discovered: **{len(files)}** ({len(parsed)} parsed, {len(syntax_errors)} unreadable/invalid)",
        f"- Callable definitions inspected: **{len(callables)}**; repeated cross-file names: **{len(groups)}**",
        f"- AST `print(...)` calls: **{total_prints}**; recognized persistence calls: **{total_writes}**",
        f"- Lines containing placeholder markers (heuristic): **{total_markers}**",
        "",
        "## Highest-ranked overlap leads",
        "",
    ]
    if groups:
        for rank, group in enumerate(groups[:12], 1):
            out.append(
                f"### {rank}. `{group['name']}` — {group['files']} files; "
                f"mean identifier overlap {group['mean_similarity']:.3f}"
            )
            for item in group["definitions"]:
                out.append(f"- `{item.path}:{item.line}` — `{item.signature}`")
            out.append("")
        lead = groups[0]
        out += [
            "### First review target",
            "",
            f"`{lead['name']}` is the strongest measured lead by cross-file occurrence, "
            "then identifier overlap. Compare its implementations and callers before "
            "extracting anything; shared names and tokens do not prove shared contracts.",
            "",
        ]
    else:
        out += [
            "No repeated non-generic callable names were observed across files in this scope.",
            "The result is a real zero for this scan, not evidence that the wider repository has no overlap.",
            "",
        ]

    out += [
        "## Output, persistence, and placeholder evidence",
        "",
        "Counts below are syntax/source observations only: a `print` call is not automatically fake,",
        "a persistence call is not proof of useful output, and a marker may occur in documentation.",
        "",
    ]
    for item in files:
        if not (item.print_lines or item.persistence_lines or item.placeholder_lines or item.parse_error):
            continue
        out.append(f"### `{item.path}`")
        if item.parse_error:
            out.append(f"- Parse status: **{item.parse_error}**")
        if item.print_lines:
            out.append("- `print` call lines: " + ", ".join(map(str, item.print_lines)))
        if item.persistence_lines:
            out.append("- recognized persistence call lines: " + ", ".join(map(str, item.persistence_lines)))
        for number, text in item.placeholder_lines:
            out.append(f"- marker at line {number}: `{text}`")
        out.append("")
    if not any(item.print_lines or item.persistence_lines or item.placeholder_lines or item.parse_error
               for item in files):
        out += ["No print, persistence, placeholder-marker, or parse-error signals were observed.", ""]

    out += [
        "## Per-file measurements",
        "",
        "| file | lines | functions | classes | print calls | persistence calls | markers |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for item in files:
        out.append(
            f"| `{item.path}` | {item.lines} | {item.functions} | {item.classes} | "
            f"{len(item.print_lines)} | {len(item.persistence_lines)} | {len(item.placeholder_lines)} |"
        )
    out += [
        "",
        "## Boundary",
        "",
        "This workbench returns evidence and a review order in memory. It does not rewrite,",
        "delete, import, execute, print, or save reports. Verify behavior and tests before",
        "turning any overlap lead into a shared module.",
        "",
    ]
    return "\n".join(out)


def inspect_overlap(root: str | Path = REPO_ROOT,
                    scopes: list[str] | None = None) -> str:
    """Return a fresh overlap outline without printing or writing any output."""
    root = Path(root).expanduser().resolve()
    selected_scopes = list(DEFAULT_SCOPES if scopes is None else scopes)
    if not root.is_dir():
        raise ValueError(f"scan root is not a directory: {root}")
    files, callables = discover(root, selected_scopes)
    return render_outline(root, selected_scopes, files, callables)
