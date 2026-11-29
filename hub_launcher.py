#!/usr/bin/env python3
"""Discover and invoke repository tooling without assuming fixed subfolders.

Examples:
  python hub_launcher.py --list
  python hub_launcher.py cannibal <scan-root> --dry-run
  python hub_launcher.py --source NO_FAKE_WORKBENCH/workbench.py workbench --help
  python hub_launcher.py --source NO_FAKE_WORKBENCH/workbench.py workbench \\
      --scan-root . --scope tools/introspection --output overlap.md
  python hub_launcher.py --source NO_FAKE_WORKBENCH/workbench.py workbench \\
      --scan-root . --scope tools/introspection --output -
  python hub_launcher.py code_visualizer2 path/to/module.py

The visualizer writes ``code_graph.html`` in the current working directory.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
from types import ModuleType
from typing import Sequence

ENTRYPOINTS = {
    "humane_cannibal": "humane_cannibal.py",
    "workbench": "workbench.py",
    "code_visualizer2": "code_visualizer2.py",
}
ALIASES = {"cannibal": "humane_cannibal", "humane_cannibal": "humane_cannibal"}
PRUNED_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", "env",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".cache", ".npm",
    ".cargo", ".rustup", "build", "dist", "archive", "archives",
    "_archive", ".archive", ".archives", "._archive", "unpacked",
}
EXCLUDED_TOP_LEVEL_DIRS = {
    ".config", ".npm-global", "MikeySwarm", "UNPACKED",
    "NAT-Recovery-Kernel", "._archive",
}
SEARCH_ROOTS = ("tools", "core_framework", "NO_FAKE_WORKBENCH", ".")
IGNORED_RELATIVE_DIRS = {
    ("UNPACKED",),
    ("._archive",),
    ("MikeySwarm", "archive"),
}
ARCHIVE_DIR_NAMES = {"archive", "archives", "_archive", ".archive", ".archives"}
PREFERRED_PATHS = {
    "humane_cannibal": ("tools/introspection/humane_cannibal.py",),
    # Prefer the runnable CLI; the alternate workbench exposes an in-memory API.
    "workbench": (
        "core_framework/PORTABLE_WORKBENCH/workbench.py",
        "NO_FAKE_WORKBENCH/workbench.py",
    ),
    "code_visualizer2": ("tools/coding/code_visualizer2.py",),
}


def discover(root: Path) -> dict[str, list[Path]]:
    """Find entrypoints from Git's Python-file inventory without walking the tree."""
    root = root.resolve()
    found = {name: [] for name in ENTRYPOINTS}
    wanted = {filename: name for name, filename in ENTRYPOINTS.items()}

    def add_relative(relative: str | Path) -> None:
        rel_path = Path(relative)
        if rel_path.is_absolute() or any(part in {"..", "."} for part in rel_path.parts):
            return
        parts = rel_path.parts
        if not parts or parts[0] in EXCLUDED_TOP_LEVEL_DIRS:
            return
        if any(part.lower() in PRUNED_DIRS for part in parts[:-1]):
            return
        if len(parts) >= 2 and parts[:2] == ("MikeySwarm", "archive"):
            return
        target = wanted.get(rel_path.name)
        if target is None:
            return
        candidate = (root / rel_path).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            return
        if candidate.is_file() and candidate not in found[target]:
            found[target].append(candidate)

    git_root = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, check=False,
    )
    if git_root.returncode == 0 and Path(git_root.stdout.strip()).resolve() == root:
        inventory = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.py"],
            capture_output=True, text=True, check=False,
        )
        if inventory.returncode != 0:
            raise RuntimeError(f"git ls-files failed: {inventory.stderr.strip()}")
        for relative in inventory.stdout.splitlines():
            add_relative(relative)

        # The canonical portable CLI is intentionally ignored by this repository's
        # broad root ignore rule; check this one known operational path directly.
        add_relative("core_framework/PORTABLE_WORKBENCH/workbench.py")
    else:
        # For non-Git roots, search only the named code roots, capped at two
        # directory levels. Never recursively walk an arbitrary home directory.
        for search_root in SEARCH_ROOTS:
            start = root if search_root == "." else root / search_root
            if not start.is_dir():
                continue
            start_depth = len(start.relative_to(root).parts)
            for current, directories, filenames in os.walk(start, followlinks=False):
                current_path = Path(current)
                depth = len(current_path.relative_to(root).parts)
                directories[:] = sorted(
                    name for name in directories
                    if name.lower() not in PRUNED_DIRS
                    and not (current_path / name).is_symlink()
                    and depth < start_depth + 2
                    and not (depth == 0 and name in EXCLUDED_TOP_LEVEL_DIRS)
                )
                for filename in filenames:
                    if filename in wanted:
                        add_relative((current_path / filename).relative_to(root))

    for paths in found.values():
        paths.sort()
    return found


def select_entrypoint(
    root: Path, name: str, candidates: dict[str, list[Path]], source: str | None,
) -> Path:
    available = candidates[name]
    if source:
        requested = Path(source).expanduser()
        if not requested.is_absolute():
            requested = root / requested
        requested = requested.resolve()
        if requested not in available:
            choices = "\n".join(f"  {item.relative_to(root)}" for item in available)
            detail = f"\nDiscovered candidates:\n{choices}" if choices else ""
            raise SystemExit(f"Not a discovered {name} entrypoint: {source}{detail}")
        return requested
    if not available:
        raise SystemExit(f"No {ENTRYPOINTS[name]} found beneath {root}")
    non_archive = [
        path for path in available
        if not any(part.lower() in ARCHIVE_DIR_NAMES for part in path.relative_to(root).parts[:-1])
    ]
    ordered = non_archive or available
    preferred = [root / relative for relative in PREFERRED_PATHS[name]]
    for path in preferred:
        resolved = path.resolve()
        if resolved in ordered:
            return resolved
    return ordered[0]


def load_module(path: Path, root: Path) -> ModuleType:
    """Load a selected module so API-only entrypoints can be adapted."""
    root_text = str(root)
    if root_text not in sys.path:
        sys.path.insert(0, root_text)
    module_name = f"_hub_target_{path.stem}_{abs(hash(path))}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load Python module: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def invoke_workbench(path: Path, root: Path, arguments: Sequence[str]) -> int:
    module = load_module(path, root)
    main = getattr(module, "main", None)
    if callable(main):
        result = main(list(arguments))
        return int(result or 0)

    inspect = getattr(module, "inspect_overlap", None)
    if callable(inspect):
        parser = argparse.ArgumentParser(
            prog="hub_launcher.py workbench",
            description="Inspect overlapping Python tooling and emit the Markdown outline.",
        )
        parser.add_argument(
            "--scan-root", "-r", type=Path, default=root,
            help="repository or fixture root to scan (default: %s)" % root,
        )
        parser.add_argument(
            "--scope", "-s", action="append", dest="scopes",
            help="relative directory scope to scan; repeat for multiple scopes (default: workbench scopes)",
        )
        parser.add_argument(
            "--output", "-o", type=Path,
            help="write the Markdown report to this path instead of stdout; use '-' for stdout",
        )
        options = parser.parse_args(list(arguments))
        try:
            report = inspect(options.scan_root, options.scopes)
            if options.output is None or str(options.output) == "-":
                print(report)
            else:
                output = options.output.expanduser()
                if not output.is_absolute():
                    output = Path.cwd() / output
                output = output.resolve()
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(report + "\n", encoding="utf-8")
                print(f"workbench: wrote report to {output}", file=sys.stderr)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        return 0
    # Unsupported implementations should fail clearly rather than silently no-op.
    raise SystemExit(f"Unsupported workbench interface in {path}: expected main() or inspect_overlap()")


def invoke_visualizer(path: Path, root: Path, arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="hub_launcher.py code_visualizer2",
        description="Visualize Python call dependencies for one source file.",
    )
    parser.add_argument("python_file", type=Path)
    options = parser.parse_args(list(arguments))
    source = options.python_file.expanduser().resolve()
    if not source.is_file():
        raise SystemExit(f"Python source file does not exist: {source}")
    module = load_module(path, root)
    visualizer_type = getattr(module, "CodeVisualizer", None)
    if visualizer_type is None:
        raise SystemExit(f"No CodeVisualizer class exported by {path}")
    output = visualizer_type().analyze_python_file(str(source))
    print(output)
    return 0


def list_entrypoints(root: Path, candidates: dict[str, list[Path]]) -> None:
    for name in ENTRYPOINTS:
        paths = candidates[name]
        print(f"{name} ({len(paths)} found)")
        if not paths:
            print("  (not found)")
            continue
        selected = select_entrypoint(root, name, candidates, None)
        for path in paths:
            marker = " [default]" if path == selected else ""
            print(f"  {path.relative_to(root)}{marker}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parent,
        help="tree to search (default: directory containing this launcher)",
    )
    parser.add_argument(
        "--source", help="select a discovered implementation by path relative to --root",
    )
    parser.add_argument("--list", action="store_true", help="list all discovered entrypoints and defaults")
    parser.add_argument("target", nargs="?", choices=tuple(ENTRYPOINTS) + tuple(ALIASES))
    parser.add_argument("arguments", nargs=argparse.REMAINDER, help="arguments forwarded to the selected tool")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    options = parser.parse_args(argv)
    root = options.root.expanduser().resolve()
    if not root.is_dir():
        parser.error(f"search root is not a directory: {root}")
    candidates = discover(root)
    if options.list:
        if options.target:
            parser.error("--list cannot be combined with a target")
        list_entrypoints(root, candidates)
        return 0
    if not options.target:
        parser.print_help()
        return 2

    target = ALIASES.get(options.target, options.target)
    path = select_entrypoint(root, target, candidates, options.source)
    print(f"hub_launcher: executing {path}", file=sys.stderr, flush=True)
    arguments = options.arguments
    if arguments and arguments[0] == "--":
        arguments = arguments[1:]

    if target == "humane_cannibal":
        environment = os.environ.copy()
        current_pythonpath = environment.get("PYTHONPATH")
        environment["PYTHONPATH"] = str(root) + (os.pathsep + current_pythonpath if current_pythonpath else "")
        return subprocess.run(
            [sys.executable, str(path), *arguments], env=environment, check=False,
        ).returncode
    if target == "workbench":
        if path.name == "workbench.py" and path.parent.name == "PORTABLE_WORKBENCH":
            return subprocess.run(
                [sys.executable, str(path), *arguments], cwd=root, check=False,
            ).returncode
        return invoke_workbench(path, root, arguments)
    return invoke_visualizer(path, root, arguments)


if __name__ == "__main__":
    raise SystemExit(main())
