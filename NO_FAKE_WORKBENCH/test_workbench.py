import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from workbench import analyze_file, discover, inspect_overlap, overlap_groups, render_outline


class WorkbenchTests(unittest.TestCase):
    def test_overlap_uses_live_ast_identifiers_and_reports_locations(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "one" / "alpha.py"
            second = root / "two" / "beta.py"
            first.parent.mkdir()
            second.parent.mkdir()
            first.write_text(
                "def inspect(path):\n    text = path.read_text()\n    return text.splitlines()\n",
                encoding="utf-8",
            )
            second.write_text(
                "def inspect(path):\n    text = path.read_text()\n    return text.splitlines()\n",
                encoding="utf-8",
            )
            files, callables = discover(root, ["one", "two"])
            groups = overlap_groups(callables)
            self.assertEqual(len(files), 2)
            self.assertEqual(groups[0]["name"], "inspect")
            self.assertEqual(groups[0]["files"], 2)
            self.assertEqual(groups[0]["mean_similarity"], 1.0)
            self.assertEqual(
                {item.path for item in groups[0]["definitions"]},
                {"one/alpha.py", "two/beta.py"},
            )

    def test_report_counts_real_source_signals_and_parse_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "scope" / "tool.py"
            source.parent.mkdir()
            source.write_text(
                "# TODO: replace this later\n"
                "def export(path):\n"
                "    print(path)\n"
                "    path.write_text('actual output')\n",
                encoding="utf-8",
            )
            bad = root / "scope" / "broken.py"
            bad.write_text("def invalid(:\n", encoding="utf-8")
            files, callables = discover(root, ["scope"])
            report = render_outline(root, ["scope"], files, callables)
            tool = next(item for item in files if item.path.endswith("tool.py"))
            broken = next(item for item in files if item.path.endswith("broken.py"))
            self.assertEqual(tool.print_lines, [3])
            self.assertEqual(tool.persistence_lines, [4])
            self.assertEqual(len(tool.placeholder_lines), 1)
            self.assertIn("syntax error", broken.parse_error)
            self.assertIn("Python files discovered: **2** (1 parsed, 1 unreadable/invalid)", report)
            self.assertIn("### `scope/tool.py`", report)
            self.assertIn("marker at line 1", report)
            self.assertIn("### `scope/broken.py`", report)
            self.assertIn("export", {item.name for item in callables})

    def test_bad_or_escaping_scope_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "scope").mkdir()
            with self.assertRaises(ValueError):
                discover(root, ["../outside"])
            with self.assertRaises(ValueError):
                discover(root, ["missing"])

    def test_public_interface_returns_fresh_report_without_print_or_saved_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "scope" / "entry.py"
            source.parent.mkdir()
            source.write_text("def main():\\n    return 1\\n", encoding="utf-8")
            with patch("builtins.print") as print_mock:
                result = inspect_overlap(root, ["scope"])
            print_mock.assert_not_called()
            self.assertIn("Python files discovered: **1**", result)
            self.assertEqual(list(root.rglob("*.md")), [])

    def test_scan_does_not_modify_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "scope" / "tool.py"
            source.parent.mkdir()
            original = "def helper():\n    return 7\n"
            source.write_text(original, encoding="utf-8")
            evidence, _ = analyze_file(source, root)
            self.assertIsNone(evidence.parse_error)
            self.assertEqual(source.read_text(encoding="utf-8"), original)


if __name__ == "__main__":
    unittest.main()
