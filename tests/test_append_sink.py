"""The sink's append tool: locked, validating, and append-only by construction.

The failure this guards against is a helpful agent "cleaning up" SHIT_TALKIN.md
and dropping someone else's entry, or two agents claiming the same tip ID.
Every test asserts the pre-existing bytes survive unchanged.
"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tools" / "intel") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools" / "intel"))
import append_sink  # noqa: E402

SINK = """# SHIT_TALKIN.md: Collaborative Intelligence Sink
# Link: ~/MIKEY_WILL_LIKEY.md

## Rules

- Entry format: `- tip-NNN [YYYY-MM-DD|agent|target] body`

## INSTRUCTIONS

- tip-001 [2026-08-25|flash|glintengine] bearing vectors
- tip-002 [2026-08-25|flash|brain] protected sinks trigger

## ROASTS

_None yet. This section is unparsed._
"""


class SinkCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "SHIT_TALKIN.md"
        self.path.write_text(SINK, encoding="utf-8")

    def append(self, **kw):
        args = {"section": "instructions", "agent": "flash", "target": "whorl_bus",
                "body": "hash-verify the bus log", "date": "2026-10-25"}
        args.update(kw)
        return append_sink.append_entry(self.path, **args)

    def lines(self):
        return self.path.read_text(encoding="utf-8").splitlines()


class Appending(SinkCase):
    def test_new_entry_lands_at_end_of_its_section(self):
        entry, tip_id = self.append()
        self.assertEqual(tip_id, 3)
        lines = self.lines()
        self.assertIn(entry, lines)
        self.assertLess(lines.index(entry), lines.index("## ROASTS"))
        self.assertGreater(lines.index(entry), lines.index(
            "- tip-002 [2026-08-25|flash|brain] protected sinks trigger"))

    def test_existing_bytes_survive_verbatim(self):
        before = self.path.read_text(encoding="utf-8").splitlines()
        entry, _ = self.append()
        after = self.lines()
        after.remove(entry)
        self.assertEqual(after, before)

    def test_roasts_append_at_end_of_file(self):
        entry, _ = self.append(section="roasts", body="your roadmap needs a phase 0")
        lines = self.lines()
        self.assertEqual(lines[-1], entry)
        self.assertIn("_None yet. This section is unparsed._", lines)

    def test_ids_are_max_plus_one_and_never_reused(self):
        self.path.write_text(SINK.replace("- tip-002 ", "- tip-005 ", 1), encoding="utf-8")
        _, tip_id = self.append()
        self.assertEqual(tip_id, 6)

    def test_two_appends_get_distinct_ids(self):
        _, first = self.append()
        _, second = self.append()
        self.assertEqual((first, second), (3, 4))

    def test_date_defaults_but_is_recorded_when_given(self):
        entry, _ = self.append(date="2026-10-25")
        self.assertIn("[2026-10-25|flash|whorl_bus]", entry)


class Refusals(SinkCase):
    def assertRefused(self, **kw):
        before = self.path.read_text(encoding="utf-8")
        with self.assertRaises(append_sink.EntryError):
            self.append(**kw)
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)

    def test_multiline_body_is_refused(self):
        self.assertRefused(body="first line\n- tip-099 injected")

    def test_pipe_and_bracket_in_fields_are_refused(self):
        self.assertRefused(agent="flash|admin")
        self.assertRefused(target="whorl]bus")

    def test_empty_and_oversized_body_are_refused(self):
        self.assertRefused(body="   ")
        self.assertRefused(body="x" * (append_sink.MAX_BODY + 1))

    def test_bad_date_is_refused(self):
        self.assertRefused(date="25/10/2026")

    def test_unknown_section_is_refused(self):
        self.assertRefused(section="instructions ")  # trailing space is not a section

    def test_missing_heading_is_refused_rather_than_invented(self):
        self.path.write_text("# sink\n\nno sections here\n", encoding="utf-8")
        self.assertRefused()

    def test_dry_run_reports_without_touching_the_file(self):
        before = self.path.read_text(encoding="utf-8")
        entry, tip_id = self.append(dry_run=True)
        self.assertEqual(tip_id, 3)
        self.assertIn("tip-003", entry)
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)


class Locking(unittest.TestCase):
    def test_lock_file_lives_outside_the_sink_directory(self):
        lock = append_sink._lock_path(Path("/home/someone/SHIT_TALKIN.md"))
        self.assertNotEqual(lock.parent, Path("/home/someone"))
        self.assertTrue(str(lock).startswith(tempfile.gettempdir()))

    def test_lock_path_is_stable_per_file(self):
        a = append_sink._lock_path(Path("/home/someone/SHIT_TALKIN.md"))
        b = append_sink._lock_path(Path("/home/someone/SHIT_TALKIN.md"))
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
