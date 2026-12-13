import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from agents import inspect
from inbox import connect, read_incident, submit, tick

ROOT = Path(__file__).resolve().parents[1]


class Incidents(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = str(Path(self.directory.name) / "inbox.sqlite")
        self.db = connect(self.path)
        self.addCleanup(self.db.close)

    def cli(self, *args):
        return [sys.executable, str(ROOT / "inbox.py"), "--db", self.path, *args]

    def run_cli(self, *args):
        return subprocess.check_output(self.cli(*args), text=True, timeout=5)

    def shown(self):
        return json.loads(self.run_cli("show", "case-1"))

    def test_killed_worker_and_two_types_of_duplicate(self):
        self.run_cli("event", "evt-1", "case-1", "failure", "test")
        with subprocess.Popen(self.cli("worker", "--wait-seconds", "60")) as worker:
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    row = self.db.execute("SELECT status FROM incidents").fetchone()
                    if row:
                        self.assertEqual(row["status"], "waiting")
                        break
                    time.sleep(0.05)
                else:
                    self.fail("worker did not create the incident")
            finally:
                worker.kill()
                worker.wait(timeout=5)
        self.run_cli("event", "evt-2", "case-1", "rerun", "pass")
        self.assertIn("duplicate", self.run_cli("event", "evt-2", "case-1", "rerun", "pass"))
        self.run_cli("event", "evt-3", "case-1", "rerun", "pass")
        self.run_cli("worker", "--once")
        state = self.shown()
        self.assertEqual(state["status"], "passed_on_rerun")
        self.assertEqual([e["step"] for e in state["timeline"]],
                         ["waiting_for_rerun", "rerun_recorded", "ignored_event"])
        with self.assertRaises(ValueError):
            submit(self.db, "evt-2", "case-1", "rerun", "test", 0)

    def test_late_event_cannot_overwrite_timeout(self):
        submit(self.db, "evt-1", "case-1", "failure", "test", 100)
        tick(self.db, 100, 3)
        submit(self.db, "evt-2", "case-1", "rerun", "pass", 104)
        tick(self.db, 104, 3)
        tick(self.db, 104, 3)
        self.assertEqual(self.shown()["status"], "needs_review")

    def test_imported_log_is_durable_and_redacted_before_queueing(self):
        path = Path(self.directory.name) / "build.log"
        path.write_text("setup\n\nAssertionError: token=example", encoding="utf-8")
        self.run_cli("event", "f-1", "case-1", "failure", "--log-file", str(path))
        path.unlink()
        self.assertNotIn("example", self.db.execute("SELECT log FROM delivery").fetchone()[0])
        self.run_cli("worker", "--once")
        entry = self.shown()["timeline"][0]
        self.assertEqual(entry["evidence"], {"3": "AssertionError: token=[REDACTED]"})
        self.assertEqual(entry["source"], "file")

    def test_on_time_event_processed_after_deadline(self):
        submit(self.db, "evt-1", "case-1", "failure", "test", 100)
        tick(self.db, 100, 3)
        submit(self.db, "evt-2", "case-1", "rerun", "pass", 102)
        tick(self.db, 200, 3)
        self.assertEqual(self.shown()["status"], "passed_on_rerun")

    def test_changed_failure_is_routed_to_review(self):
        submit(self.db, "evt-1", "case-1", "failure", "test", 100)
        tick(self.db, 100, 10)
        submit(self.db, "evt-2", "case-1", "rerun", "runner", 101)
        tick(self.db, 101, 10)
        self.assertEqual(self.shown()["status"], "needs_review")

    def test_incident_read_keeps_status_and_timeline_in_one_snapshot(self):
        self.db.execute("PRAGMA journal_mode=WAL")
        writer = connect(self.path)
        self.addCleanup(writer.close)
        submit(writer, "evt-1", "case-1", "failure", "test", 100)
        tick(writer, 100, 10)
        submit(writer, "evt-2", "case-1", "rerun", "pass", 101)

        row_factory = self.db.row_factory
        processed = False

        def commit_rerun_during_read(cursor, row):
            nonlocal processed
            if not processed:
                processed = tick(writer, 101, 10)
            return row_factory(cursor, row)

        self.db.row_factory = commit_rerun_during_read
        view = read_incident(self.db, "case-1")
        self.db.row_factory = row_factory
        self.assertTrue(processed)
        self.assertEqual(view["status"], "waiting")
        self.assertEqual([entry["step"] for entry in view["timeline"]], ["waiting_for_rerun"])
        self.assertEqual(self.shown()["status"], "passed_on_rerun")

    def test_model_roles_handoff_and_invalid_citation_fallback(self):
        log = "setup complete\nAssertionError: expected 200, got 500"
        calls = []

        def fake(prompt, data, schema):
            calls.append((prompt, data))
            if len(calls) == 1:
                return {"line_ids": [2]}
            return {"label": "test_failure", "line_ids": [2]}

        outcome, fallback = inspect(log, fake)
        self.assertFalse(fallback)
        self.assertEqual(outcome["diagnosis"]["line_ids"], [2])
        self.assertEqual(list(calls[1][1]), [2])
        outcome, fallback = inspect(log, lambda *args: {"line_ids": [999]})
        self.assertTrue(fallback)
        self.assertEqual(outcome["mode"], "baseline")

    def test_redaction_preserves_log_line_numbers(self):
        log = "TOKEN=\n\nAssertionError: expected 200, got 500; api_key=demo-secret"
        outcome, fallback = inspect(log)
        self.assertFalse(fallback)
        self.assertEqual(outcome["diagnosis"], {"label": "test_failure", "line_ids": [3]})
        self.assertEqual(outcome["evidence"], {
            3: "AssertionError: expected 200, got 500; api_key=[REDACTED]",
        })


if __name__ == "__main__":
    unittest.main()
