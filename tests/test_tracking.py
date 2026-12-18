"""Exercise scheduled GitHub job intake with an on-disk worker restart."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ci_inbox import monitor
from ci_inbox.server import follow_next, import_jobs, summaries
from inbox import connect, read_incident, run_worker
from test_monitor import NAME, RUN


JOB = dict(id=1, name="Test", run_attempt=1, run_id=27, conclusion="failure",
           steps=[{"name": "Run unit suite", "conclusion": "failure"}])
RETRY = dict(JOB, id=2, run_attempt=2, conclusion="success", steps=[])


def response(*jobs):
    return {"jobs": list(jobs), "total_count": len(jobs)}


class Tracking(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "inbox.sqlite"
        self.db = connect(self.path)
        self.addCleanup(lambda: self.db.close())
        self.db.executescript(monitor.SCHEMA)
        self.db.execute("""INSERT INTO repositories(name,branch,scope,synced,checked)
                           VALUES(?, 'main','all',1,1)""", (NAME,))
        self.db.commit()
        clock = patch("time.time", return_value=100)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        api = patch.object(monitor, "github")
        self.github = api.start()
        self.addCleanup(api.stop)
        logs = patch.object(monitor, "public_job_log", return_value=None)
        self.logs = logs.start()
        self.addCleanup(logs.stop)

    def observe(self, **changes):
        run = dict(RUN, event="pull_request", head_sha="a" * 40, run_attempt=1)
        run.update(changes)
        with self.db:
            monitor.save_rows(self.db, NAME, [monitor.workflow(run)])

    def drain(self):
        run_worker(self.db, 3600, None, once=True)

    def test_auto_intake_duplicate_restart_and_resolution(self):
        monitor.update(self.db, NAME, "watch")
        self.observe()
        self.observe()
        self.github.return_value = response(JOB)
        follow_next(self.db)
        self.drain()
        incident, = summaries(self.db)
        self.assertEqual(incident["status"], "waiting")
        self.db.close()
        self.db = connect(self.path)
        self.clock.return_value = 705
        self.github.return_value = response(RETRY, JOB)
        follow_next(self.db)
        self.drain()
        result, = summaries(self.db)
        self.assertEqual(result["case_id"], incident["case_id"])
        self.assertEqual(result["status"], "passed_on_rerun")
        history = read_incident(self.db, result["case_id"])["timeline"]
        self.assertEqual([item["run_attempt"] for item in history], [1, 2])
        self.clock.return_value = 1400
        self.observe(conclusion="success", run_attempt=2)
        follow_next(self.db)
        self.assertEqual(self.github.call_count, 2)
        self.logs.assert_called_once_with(NAME, 1)

    def test_public_log_supplies_cited_evidence_instead_of_summary(self):
        self.observe()
        self.github.return_value = response(JOB)
        self.logs.return_value = "setup\n\nAssertionError: expected 200, got 500"
        import_jobs(self.db, NAME, "27")
        self.drain()
        result, = summaries(self.db)
        event = read_incident(self.db, result["case_id"])["timeline"][0]
        self.assertNotIn("summary", event)
        self.assertEqual(event["diagnosis"], {"label":"test_failure", "line_ids":[3]})

    def test_historical_push_and_paused_runs_do_not_start_incidents(self):
        self.observe()
        follow_next(self.db)
        monitor.update(self.db, NAME, "watch")
        self.observe(updated_at="1970-01-01T00:00:01Z", id=29)
        self.observe(event="push", id=30)
        self.observe(conclusion="success", id=31)
        follow_next(self.db)
        self.observe(id=32)
        monitor.update(self.db, NAME, "pause")
        follow_next(self.db)
        monitor.update(self.db, NAME, "unwatch")
        monitor.update(self.db, NAME, "resume")
        follow_next(self.db)
        self.github.assert_not_called()

    def test_operator_log_preserves_line_numbers_and_redacts_before_storage(self):
        self.observe(event="push")
        self.github.return_value = response(JOB)
        raw = (b"token=secret\n\n2026-12-18T09:56:57.8329077Z \x1b[31mAssertionError: wrong name\x1b[0m")
        def reader(name, job):
            self.assertEqual((name, job), (NAME, 1))
            return raw
        self.assertEqual(import_jobs(self.db, NAME, "27", log_reader=reader), 1)
        self.logs.assert_not_called()
        log, = self.db.execute("SELECT log FROM delivery").fetchone()
        self.assertEqual(log, "token=[REDACTED]\n\nAssertionError: wrong name")
        self.assertIsNone(monitor.sanitize_job_log(b"x" * 1048577))
        self.assertIsNone(monitor.sanitize_job_log(b"\xff"))

    def test_manual_tracking_survives_api_error_and_hands_off_unknown_retry(self):
        self.observe()
        self.github.return_value = response(JOB)
        import_jobs(self.db, NAME, "27")
        self.drain()
        self.clock.return_value = 701
        self.github.side_effect = ValueError("limited")
        follow_next(self.db)
        self.assertIn("limited", monitor.workspace(self.db,"")["repositories"][0]["watch_error"])
        self.github.side_effect = None
        self.github.return_value = response(JOB, dict(RETRY, conclusion="failure"))
        self.clock.return_value = 1302
        follow_next(self.db)
        self.drain()
        self.assertIsNone(monitor.workspace(self.db,"")["repositories"][0]["watch_error"])
        result, = summaries(self.db)
        self.assertEqual(result["status"], "needs_review")

    def test_disconnect_in_flight_cancels_import(self):
        self.observe()
        def disconnect(route):
            monitor.update(self.db, NAME, "disconnect")
            return response(JOB)
        self.github.side_effect = disconnect
        with self.assertRaisesRegex(ValueError, "Monitoring changed"):
            import_jobs(self.db, NAME, "27")
        self.assertFalse(self.db.execute("SELECT * FROM events").fetchall())

    def test_rerun_in_second_page_processed_once(self):
        self.observe()
        first = [JOB] + [dict(JOB, id=i, name=str(i), conclusion="success") for i in range(3,102)]
        self.github.side_effect = [dict(response(*first), total_count=101), response(RETRY)]
        self.assertEqual(import_jobs(self.db, NAME, "27"), 2)
        self.drain()
        result, = summaries(self.db)
        self.assertEqual(result["status"], "passed_on_rerun")
