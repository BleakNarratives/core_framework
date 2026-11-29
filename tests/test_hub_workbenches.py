from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = REPO_ROOT / "hub_launcher.py"
API_WORKBENCH = REPO_ROOT / "NO_FAKE_WORKBENCH" / "workbench.py"
PORTABLE_WORKBENCH = REPO_ROOT / "core_framework" / "PORTABLE_WORKBENCH" / "workbench.py"


def run_command(arguments: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *map(str, arguments)],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


class HubWorkbenchCliTests(unittest.TestCase):
    def test_listing_finds_tools_without_traversing_excluded_trees(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in (
                "tools/introspection/humane_cannibal.py",
                "tools/coding/code_visualizer2.py",
                "tools/workbench.py",
                "MikeySwarm/archive/workbench.py",
                ".config/tooling/workbench.py",
                "NAT-Recovery-Kernel/workbench.py",
            ):
                source = root / relative
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_text("# fixture\n", encoding="utf-8")

            result = run_command([LAUNCHER, "--root", root, "--list"], cwd=root)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("humane_cannibal (1 found)", result.stdout)
            self.assertIn("workbench (1 found)", result.stdout)
            self.assertIn("tools/workbench.py [default]", result.stdout)
            self.assertNotIn("MikeySwarm", result.stdout)
            self.assertNotIn(".config", result.stdout)
            self.assertNotIn("NAT-Recovery-Kernel", result.stdout)

    def test_api_workbench_cli_writes_report_or_streams_to_stdout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scope = root / "scope"
            scope.mkdir()
            (scope / "first.py").write_text(
                "def inspect(value):\n    return value.read_text().splitlines()\n",
                encoding="utf-8",
            )
            (scope / "second.py").write_text(
                "def inspect(value):\n    return value.read_text().splitlines()\n",
                encoding="utf-8",
            )
            report_path = root / "reports" / "overlap.md"
            prefix = [
                LAUNCHER,
                "--root", REPO_ROOT,
                "--source", "NO_FAKE_WORKBENCH/workbench.py",
                "workbench", "--scan-root", root, "--scope", "scope",
            ]

            saved = run_command([*prefix, "--output", report_path], cwd=root)
            self.assertEqual(saved.returncode, 0, saved.stderr)
            self.assertEqual(saved.stdout, "")
            self.assertIn("hub_launcher: executing", saved.stderr)
            report = report_path.read_text(encoding="utf-8")
            self.assertIn("Python files discovered: **2**", report)
            self.assertIn("`inspect`", report)
            self.assertIn("scope/first.py", report)
            self.assertIn("scope/second.py", report)

            streamed = run_command([*prefix, "--output", "-"], cwd=root)
            self.assertEqual(streamed.returncode, 0, streamed.stderr)
            self.assertIn("Python files discovered: **2**", streamed.stdout)
            self.assertIn("`inspect`", streamed.stdout)

    def test_api_workbench_cli_rejects_escaping_scope_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "should-not-exist.md"
            result = run_command(
                [
                    LAUNCHER, "--root", REPO_ROOT,
                    "--source", "NO_FAKE_WORKBENCH/workbench.py", "workbench",
                    "--scan-root", root, "--scope", "../outside",
                    "--output", output,
                ],
                cwd=root,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("scope escapes scan root", result.stderr)
            self.assertFalse(output.exists())

    def test_portable_workbench_inspect_cli_returns_metrics_from_fixture(self):
        if not PORTABLE_WORKBENCH.is_file():
            self.skipTest("portable workbench implementation is not present")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = root / "memory.json"
            store.write_text(json.dumps({
                "version": 1,
                "records": {
                    "fixture::query": {
                        "runs": 2,
                        "payload_bytes_total": 60,
                        "high_alpha_yield_count": 1,
                        "pheromone": 0.75,
                    },
                },
            }), encoding="utf-8")
            result = run_command(
                [LAUNCHER, "--source", PORTABLE_WORKBENCH, "workbench", "inspect", "--memory", store],
                cwd=root,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["record_count"], 1)
            self.assertEqual(payload["totals"]["runs"], 2)
            self.assertEqual(payload["totals"]["payload_bytes"], 60)
            self.assertEqual(payload["totals"]["high_alpha_yield"], 1)
            self.assertEqual(payload["totals"]["pheromone"], 0.75)
            self.assertEqual(payload["records"][0]["key"], "fixture::query")
            self.assertIn("core_framework/PORTABLE_WORKBENCH/workbench.py", result.stderr)

    def test_portable_workbench_gossip_cli_filters_fixture_events(self):
        if not PORTABLE_WORKBENCH.is_file():
            self.skipTest("portable workbench implementation is not present")
        if importlib.util.find_spec("core_framework") is None:
            self.skipTest("core_framework package is unavailable")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            from datetime import datetime, timezone

            now = datetime.now(timezone.utc).isoformat()
            journal = root / "messages.jsonl"
            journal.write_text(
                json.dumps({"timestamp": now, "channel": "wanted", "payload": 1}) + "\n"
                + json.dumps({"timestamp": now, "channel": "other", "payload": 2}) + "\n",
                encoding="utf-8",
            )
            # The temporary journal isolates the test from live home-directory data.
            result = run_command(
                [
                    LAUNCHER, "--source", PORTABLE_WORKBENCH, "workbench", "gossip",
                    "--store", journal, "--channel", "wanted", "--active-within-hours", "1",
                ],
                cwd=root,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["scanned_events"], 2)
            self.assertEqual(payload["active_count"], 1)
            self.assertEqual(payload["returned_count"], 1)
            self.assertEqual(payload["events"][0]["channel"], "wanted")


if __name__ == "__main__":
    unittest.main()
