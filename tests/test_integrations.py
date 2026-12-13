from contextlib import closing
from io import BytesIO
import hmac
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agents import inspect
from ci_inbox.providers import OpenAI
from ci_inbox.server import github_event, summaries
from inbox import connect, read_incident, submit, tick


ROOT = Path(__file__).resolve().parents[1]


class Recovery(unittest.TestCase):
    def test_process_exit_before_commit_replays_once(self):
        # Exit after the timeline INSERT while the event and incident writes are uncommitted.
        crash = """
import os
import sys
import inbox

original_trace = inbox.trace
def crash_after_insert(*args):
    original_trace(*args)
    os._exit(42)

inbox.trace = crash_after_insert
inbox.tick(inbox.connect(sys.argv[1]), 100, 60)
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "recovery.sqlite"
            with closing(connect(path)) as db:
                submit(db, "initial", "incident", "failure", "runner", 100)
                process = subprocess.run([sys.executable, "-c", crash, str(path)], cwd=ROOT, timeout=5)
                self.assertEqual(process.returncode, 42)
                self.assertIsNone(read_incident(db, "incident"))
                self.assertEqual(db.execute("SELECT done FROM events").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM timeline").fetchone()[0], 0)
                subprocess.run([sys.executable, "-c",
                                "import inbox,sys; inbox.tick(inbox.connect(sys.argv[1]), 101, 60)",
                                str(path)], cwd=ROOT, check=True, timeout=5)
                self.assertFalse(tick(db, 102, 60))
                result = read_incident(db, "incident")
                self.assertEqual(result["status"], "waiting")
                self.assertEqual(len(result["timeline"]), 1)
                self.assertEqual(result["timeline"][0]["processing_attempt"], 2)
                attempts = db.execute("SELECT attempt,finished IS NOT NULL FROM processing ORDER BY attempt")
                self.assertEqual([tuple(row) for row in attempts], [(1, 0), (2, 1)])


class Webhook(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)

    def deliver(self, delivery, attempt=1, outcome="failure", *, repo="acme/api", key="test", now=100):
        body = json.dumps({
            "action": "completed", "repository": {"full_name": repo},
            "workflow_job": {"name": "Unit tests", "workflow_name": "CI", "run_id": 23,
                             "id": 3 + attempt, "run_attempt": attempt, "conclusion": outcome,
                             "steps": [{"name": "Install token=hidden", "conclusion": outcome}]},
        }).encode()
        headers = {"X-GitHub-Delivery": delivery, "X-GitHub-Event": "workflow_job",
                   "X-Hub-Signature-256": "sha256=" + hmac.digest(key.encode(), body, "sha256").hex()}
        return github_event(self.db, headers, body, "test", now)[0]

    def test_authentication_deduplication_and_payload_conflicts(self):
        self.assertEqual(self.deliver("a", key="wrong"), 401)
        self.assertEqual(self.deliver("a"), 202)
        self.assertEqual(self.deliver("a"), 200)
        self.assertEqual(self.deliver("a", repo="other/api"), 409)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)
        self.assertNotIn("hidden", self.db.execute("SELECT log FROM delivery").fetchone()[0])

    def test_out_of_order_delivery_and_isolated_repositories(self):
        self.assertEqual(self.deliver("retry", 2, "success"), 202)
        self.assertFalse(tick(self.db, 100, 60))
        self.deliver("other", repo="acme/web", now=101)
        self.deliver("initial", now=102)
        while tick(self.db, 103, 60):
            pass
        cases = {item["identity"]["repository"]: item for item in summaries(self.db)}
        self.assertEqual(cases["acme/web"]["status"], "waiting")
        self.assertEqual(cases["acme/api"]["status"], "passed_on_rerun")
        incident = read_incident(self.db, cases["acme/api"]["case_id"])
        self.assertEqual([e["run_attempt"] for e in incident["timeline"]], [1, 2])
        self.assertEqual(incident["timeline"][1]["identity"]["job_id"], 5)
        self.deliver("again", 3, "failure", now=104)
        tick(self.db, 104, 60)
        self.assertEqual(read_incident(self.db, incident["case_id"])["status"], "passed_on_rerun")

    def test_orphan_expiration(self):
        self.deliver("orphan", 2, "success")
        self.assertFalse(tick(self.db, 100, 60))
        self.assertTrue(tick(self.db, 100 + 86400, 60))
        details = self.db.execute("SELECT details FROM timeline").fetchone()[0]
        self.assertEqual(json.loads(details)["reason"], "missing_initial_failure")


class CloudAdapter(unittest.TestCase):
    def test_missing_key(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            with self.assertRaisesRegex(ValueError, "OPENAI_API_KEY"):
                OpenAI("gpt-6-luna")

    @patch.dict(os.environ, {"OPENAI_API_KEY": "test-only"})
    @patch("ci_inbox.providers.urlopen")
    def test_two_structured_calls_and_refusal(self, send):
        def response(value):
            message = {"type": "message", "content": [{"type": "output_text", "text": json.dumps(value)}]}
            return BytesIO(json.dumps({"status": "completed", "output": [message],
                                       "usage": {"input_tokens": 100, "output_tokens": 25,
                                                 "total_tokens": 125}}).encode())

        send.side_effect = [response({"line_ids": [2]}),
                            response({"label": "test_failure", "line_ids": [2]}),
                            BytesIO(b'{"status":"completed","output":[{"type":"message","content":[{"type":"refusal"}]}]}')]
        model = OpenAI("gpt-6-luna")
        result, fallback = inspect("setup\nAssertionError: token=sample", model)
        self.assertFalse(fallback)
        self.assertEqual(result["mode"], "openai")
        self.assertEqual(model.usage, {"input_tokens": 100, "output_tokens": 25})
        self.assertNotIn("test-only", json.dumps(result))
        request = send.call_args.args[0]
        body = json.loads(request.data)
        self.assertEqual(request.full_url, "https://api.openai.com/v1/responses")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-only")
        self.assertTrue(body["text"]["format"]["strict"])
        self.assertFalse(body["store"])
        self.assertEqual(json.loads(body["input"][1]["content"]), {"2": "AssertionError: token=[REDACTED]"})
        result, fallback = inspect("runner lost", model)
        self.assertTrue(fallback)
        self.assertEqual(result["mode"], "baseline")
        self.assertEqual(result["attempted_mode"], "openai")
