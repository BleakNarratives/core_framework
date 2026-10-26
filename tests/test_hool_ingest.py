"""HOOL phase 1: the log poller reads only new bytes and never leaks log text.

These tests pin the properties the roadmap depends on: offsets survive restarts,
rotation and truncation restart at zero instead of replaying, a half-written line
is not emitted twice, ingest is bounded, and delivery failures are reported rather
than swallowed or raised.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from src.skill.hool_ingest import LogPoller, event_hash, level_of  # noqa: E402


class StubBus:
    def __init__(self, blocked=(), fail=False):
        self.sent = []
        self.ensured = []
        self.blocked = set(blocked)
        self.fail = fail

    def ensure_recipient(self, recipient):
        self.ensured.append(recipient)

    def send(self, recipient, message_type, payload):
        if self.fail:
            raise RuntimeError("bus down")
        self.sent.append((recipient, message_type, payload))
        return {"dedup_blocked": payload["event_hash"] in self.blocked}


class PollerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.log = self.dir / "app.log"
        self.state = self.dir / "state" / "ingest.json"

    def poller(self, **kw):
        kw.setdefault("sources", (str(self.log),))
        kw.setdefault("state_path", self.state)
        return LogPoller(**kw)

    def write(self, text, mode="w"):
        with open(self.log, mode, encoding="utf-8") as fh:
            fh.write(text)


class Reading(PollerCase):
    def test_only_error_and_warning_lines_are_events(self):
        self.write("INFO started\nERROR boom\nWARNING low disk\nDEBUG noise\n")
        events = self.poller().poll()
        self.assertEqual([e["excerpt"] for e in events], ["ERROR boom", "WARNING low disk"])
        self.assertEqual([e["level"] for e in events], ["error", "warning"])

    def test_all_lines_mode_keeps_unmarked_lines(self):
        self.write("INFO started\nERROR boom\n")
        events = self.poller(levels=None).poll()
        self.assertEqual([e["level"] for e in events], ["info", "error"])

    def test_second_poll_without_changes_returns_nothing(self):
        self.write("ERROR boom\n")
        poller = self.poller()
        self.assertEqual(len(poller.poll()), 1)
        self.assertEqual(poller.poll(), [])

    def test_only_the_appended_line_is_read(self):
        self.write("ERROR one\n")
        poller = self.poller()
        self.assertEqual([e["excerpt"] for e in poller.poll()], ["ERROR one"])
        self.write("ERROR two\n", mode="a")
        self.assertEqual([e["excerpt"] for e in poller.poll()], ["ERROR two"])

    def test_half_written_line_is_not_emitted_then_completes_once(self):
        self.write("ERROR: half")
        poller = self.poller()
        self.assertEqual(poller.poll(), [])
        self.write(" done\n", mode="a")
        self.assertEqual([e["excerpt"] for e in poller.poll()], ["ERROR: half done"])
        self.assertEqual(poller.poll(), [])

    def test_rotation_restarts_at_zero(self):
        self.write("ERROR old\n")
        poller = self.poller()
        self.assertEqual(len(poller.poll()), 1)
        rotated = self.dir / "rotated.log"
        rotated.write_text("ERROR fresh\n", encoding="utf-8")
        os.replace(rotated, self.log)   # new inode
        self.assertEqual([e["excerpt"] for e in poller.poll()], ["ERROR fresh"])

    def test_truncation_restarts_at_zero(self):
        self.write("ERROR first line is long\n")
        poller = self.poller()
        self.assertEqual(len(poller.poll()), 1)
        self.write("ERROR x\n")          # same inode, shorter
        self.assertEqual([e["excerpt"] for e in poller.poll()], ["ERROR x"])

    def test_ingest_is_bounded_to_the_tail(self):
        self.write("INFO: quiet\nERROR: boom\n")
        events = self.poller(max_bytes=13).poll()
        self.assertEqual([e["excerpt"] for e in events], ["ERROR: boom"])

    def test_old_files_are_skipped(self):
        self.write("ERROR ancient\n")
        old = 1_600_000_000
        os.utime(self.log, (old, old))
        poller = self.poller(max_age_days=14.0, clock=lambda: old + 90 * 86400)
        self.assertEqual(poller.poll(), [])

    def test_missing_source_is_not_an_error(self):
        self.assertEqual(self.poller(sources=(str(self.dir / "nope.log"),)).poll(), [])

    def test_glob_sources_are_expanded(self):
        self.write("ERROR one\n")
        other = self.dir / "second.log"
        other.write_text("ERROR two\n", encoding="utf-8")
        events = self.poller(sources=(str(self.dir / "*.log"),)).poll()
        self.assertEqual({e["excerpt"] for e in events}, {"ERROR one", "ERROR two"})


class State(PollerCase):
    def test_offsets_survive_a_new_poller_instance(self):
        self.write("ERROR boom\n")
        self.assertEqual(self.poller().run_once()["events"], 1)
        self.assertTrue(self.state.exists())
        self.assertEqual(self.poller().poll(), [])

    def test_corrupt_state_starts_over_instead_of_raising(self):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text("{not json", encoding="utf-8")
        self.write("ERROR boom\n")
        self.assertEqual(len(self.poller().poll()), 1)

    def test_state_for_deleted_logs_is_pruned(self):
        self.write("ERROR boom\n")
        poller = self.poller()
        poller.poll()
        self.assertTrue(poller.state)
        self.log.unlink()
        poller.poll()
        self.assertEqual(poller.state, {})


class Delivery(PollerCase):
    def test_events_go_out_as_task_dispatch(self):
        bus = StubBus()
        self.write("ERROR boom\n")
        self.poller(bus=bus).run_once()
        self.assertEqual(bus.ensured, ["hool-brain"])
        recipient, message_type, payload = bus.sent[0]
        self.assertEqual((recipient, message_type), ("hool-brain", "task.dispatch"))
        self.assertEqual(payload["level"], "error")
        self.assertEqual(payload["path"], str(self.log.resolve()))
        self.assertIn("event_hash", payload)

    def test_excerpt_is_truncated(self):
        self.write("ERROR " + "x" * 900 + "\n")
        bus = StubBus()
        self.poller(bus=bus, excerpt_chars=50).run_once()
        self.assertEqual(len(bus.sent[0][2]["excerpt"]), 50)

    def test_blocked_duplicates_are_counted_not_delivered(self):
        self.write("ERROR boom\n")
        key = event_hash(str(self.log.resolve()), "ERROR boom")
        summary = self.poller(bus=StubBus(blocked=[key])).run_once()
        self.assertEqual(summary["blocked"], 1)
        self.assertEqual(summary["delivered"], 0)

    def test_send_failure_is_reported_and_state_still_saved(self):
        self.write("ERROR boom\n")
        summary = self.poller(bus=StubBus(fail=True)).run_once()
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["delivered"], 0)
        self.assertEqual(summary["events"], 1)
        self.assertTrue(self.state.exists())

    def test_no_bus_still_reads_and_reports(self):
        self.write("ERROR boom\n")
        summary = self.poller().run_once()
        self.assertEqual(summary["events"], 1)
        self.assertEqual(summary["reason"], "no bus")
        self.assertTrue(self.state.exists())

    def test_quiet_poll_reports_zeroes(self):
        summary = self.poller(bus=StubBus()).run_once()
        self.assertEqual((summary["events"], summary["delivered"]), (0, 0))


class ScriptEntryPoint(unittest.TestCase):
    """The systemd unit runs the file directly, from an arbitrary cwd."""

    def test_runs_as_a_script_from_another_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "app.log"
            log.write_text("ERROR boom\n", encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(ROOT / "src" / "skill" / "hool_ingest.py"),
                 "--once", "--no-deliver", "--source", str(log),
                 "--state", str(Path(tmp) / "state.json")],
                cwd=tmp, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout.strip())["events"], 1)

    def test_bus_symbol_is_importable_without_touching_live_state(self):
        # Import only: constructing a dispatcher would register in ~/.whorl.
        proc = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, %r); "
             "from src.skill.hool_ingest import build_bus; "
             "print('ok' if callable(build_bus) else 'not callable')"
             % str(ROOT)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("ok", proc.stdout)


class Helpers(unittest.TestCase):
    def test_level_mapping(self):
        self.assertEqual(level_of("ERROR x"), "error")
        self.assertEqual(level_of("Critical failure"), "error")
        self.assertEqual(level_of("Traceback (most recent call last):"), "error")
        self.assertEqual(level_of("WARN low"), "warning")
        self.assertEqual(level_of("warning: low"), "warning")
        self.assertIsNone(level_of("all good"))

    def test_hash_ignores_whitespace_noise_but_not_the_file(self):
        self.assertEqual(event_hash("/a.log", "ERROR  boom  "), event_hash("/a.log", "ERROR boom"))
        self.assertNotEqual(event_hash("/a.log", "ERROR boom"), event_hash("/b.log", "ERROR boom"))

    def test_state_file_is_json_with_offsets(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "x.log"
            log.write_text("ERROR boom\n", encoding="utf-8")
            state = Path(tmp) / "s.json"
            LogPoller(sources=(str(log),), state_path=state).run_once()
            data = json.loads(state.read_text(encoding="utf-8"))
            entry = data[str(log.resolve())]
            self.assertEqual(entry["offset"], log.stat().st_size)
            self.assertIn("ino", entry)


if __name__ == "__main__":
    unittest.main()
