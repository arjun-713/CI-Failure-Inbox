from contextlib import closing
from email.message import Message
from http.client import HTTPResponse
from io import BytesIO
import hmac
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ci_inbox import monitor
from ci_inbox.auth import DemoSessions
from ci_inbox.server import Handler, PAGES, github_event, import_jobs, summaries
from inbox import connect, read_incident, tick


NAME = "acme/api"
STAMP = "2026-01-01T01:00:00Z"
INFO = {"full_name": NAME, "default_branch": "main", "private": False}
PR = {"number": 12, "state": "open", "title": "Bug fix", "user": {"login": "Alex"},
      "head": {"ref": "fix"}, "updated_at": STAMP}
PUSH = {"type": "PushEvent", "actor": {"login": "alex"}, "created_at": STAMP,
        "payload": {"head": "ab" * 20, "ref": "refs/heads/fix"}}
RUN = {"id": 27, "name": "CI", "conclusion": "failure", "updated_at": STAMP,
       "actor": {"login": "elsewhere"}, "head_branch": "main"}


class Monitoring(unittest.TestCase):
    def test_status_for_default_branch_is_separate_from_workflows(self):
        monitor.update(self.db,NAME,"disconnect")
        sha = "ab" * 20
        push = dict(PUSH, payload={"ref":"refs/heads/main","head":sha})
        check = {"context":"Deploy","state":"success","updated_at":STAMP}
        responses = [INFO, [], [push], {"workflow_runs":[]}, {"sha":sha,"statuses":[check]}]
        with patch.object(monitor, "github", side_effect=responses):
            monitor.register(self.db, NAME, "all")
        result = monitor.workspace(self.db, "")
        self.assertEqual([row["kind"] for row in result["activity"]], ["push"])
        repo, = result["repositories"]
        self.assertEqual(repo["checkedCommit"], sha)
        self.assertEqual(repo["checks"][0]["name"], "Deploy")
        monitor.update(self.db,NAME,"scope","mine")
        self.assertNotIn("checks",monitor.workspace(self.db,"someone-else")["repositories"][0])
        monitor.update(self.db,NAME,"disconnect")
        self.assertEqual(self.db.execute("SELECT count(*) FROM commit_checks").fetchone()[0],0)

    def test_unavailable_commit_status_does_not_block_push_monitoring(self):
        row = monitor.push(PUSH["payload"], "alex", 1)
        with patch.object(monitor,"github",side_effect=ValueError("Limited")):
            self.assertIsNone(monitor.commit_checks(NAME,"fix",[row]))

    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(monitor.SCHEMA)
        with patch.object(monitor, "github", side_effect=[INFO, [PR], [PUSH], {"workflow_runs": [RUN]}]):
            monitor.register(self.db, "https://github.com/acme/api.git", "all")

    def rows(self, handle="alex"):
        return monitor.workspace(self.db, handle)["activity"]

    @patch.object(monitor, "urlopen")
    def test_job_logs_redact_limit_and_preserve_source_numbers(self, fetch):
        def log(raw, kind="text/plain"):
            stream = BytesIO(raw)
            stream.headers = Message()
            stream.headers["Content-Type"] = kind
            return stream
        fetch.side_effect = [log(b"token=keep-out\n\nAssertionError: 41 != 42\n"),
                             log(b"unauthorized", "text/html"), log(b"x" * 1048577),
                             OSError("unavailable")]
        self.assertEqual(monitor.public_job_log(NAME, 3), "token=[REDACTED]\n\nAssertionError: 41 != 42")
        self.assertFalse(fetch.call_args.args[0].has_header("Authorization"))
        for _ in range(3):
            self.assertIsNone(monitor.public_job_log(NAME, 3))

    def test_connection_validation_and_uniqueness(self):
        for value in ("https://example.com/acme/api", "acme/..", "acme/api/pulls", "acme/api?x", None):
            with self.assertRaises(ValueError):
                monitor.repository_name(value)
        with self.assertRaisesRegex(ValueError, "already connected"):
            monitor.register(self.db, NAME.upper(), "mine")
        with patch.object(monitor, "github", return_value=dict(INFO, private=True)):
            with self.assertRaisesRegex(ValueError, "public"):
                monitor.register(self.db, "acme/private", "mine")

    def test_scope_switch_and_removal(self):
        self.assertEqual(len(self.rows()), 3)
        for scope, kinds in [("mine", {"pull","push"}), ("pull", {"pull"}), ("push", {"push"})]:
            monitor.update(self.db, NAME, "scope", scope)
            self.assertEqual({row["kind"] for row in self.rows()}, kinds)
            self.assertEqual(self.rows("other"), [])
        monitor.update(self.db, NAME, "disconnect")
        self.assertEqual(self.db.execute("SELECT count(*) FROM activity").fetchone()[0], 0)

    def test_sync_error_preserves_activity_and_retry(self):
        with self.assertRaisesRegex(ValueError, "30 seconds"):
            monitor.sync(self.db, NAME)
        monitor.update(self.db, NAME, "resume")
        with patch.object(monitor, "snapshot", side_effect=ValueError("Limited")):
            with self.assertRaisesRegex(ValueError, "Limited"):
                monitor.sync(self.db, NAME)
        self.assertEqual(len(self.rows()), 3)
        self.assertEqual(monitor.workspace(self.db, "alex")["repositories"][0]["error"], "Limited")
        monitor.update(self.db, NAME, "resume")
        with patch.object(monitor, "snapshot", return_value=[monitor.pull(dict(PR, state="closed"))]):
            monitor.sync(self.db, NAME, automatic=True)
        self.assertEqual(next(r for r in self.rows() if r["kind"] == "pull")["status"], "closed")
        self.assertIsNone(monitor.workspace(self.db, "alex")["repositories"][0]["error"])

    def test_disconnect_during_request(self):
        def delayed(name):
            monitor.update(self.db, name, "disconnect")
            return [monitor.workflow(RUN)]
        monitor.update(self.db, NAME, "resume")
        with patch.object(monitor, "snapshot", side_effect=delayed):
            monitor.sync(self.db, NAME)
        self.assertEqual(self.db.execute("SELECT count(*) FROM activity").fetchone()[0], 0)

    def deliver(self, kind, delivery, payload):
        body = json.dumps({"repository": {"full_name": NAME}, **payload}).encode()
        headers = {"X-GitHub-Event": kind, "X-GitHub-Delivery": delivery,
                   "X-Hub-Signature-256": "sha256=" + hmac.digest(b"secret", body, "sha256").hex()}
        return github_event(self.db, headers, body, "secret", 1893456000)[0]

    def test_signed_activity_events(self):
        push = {"sender": {"login": "alex"}, "after": PUSH["payload"]["head"],
                "ref": "refs/heads/other", "head_commit": {"message": "Update"}}
        self.assertEqual(self.deliver("push", "d1", push), 202)
        self.assertEqual(self.deliver("push", "d1", push), 200)
        self.assertEqual(self.deliver("push", "d1", dict(push, after="123")), 409)
        self.assertEqual(len(self.rows()), 4)
        self.assertEqual(self.deliver("pull_request", "d2", {"pull_request": dict(PR, draft=True)}), 202)
        self.assertEqual(self.deliver("workflow_run", "d3", {"workflow_run": dict(RUN, conclusion="success")}), 202)
        self.assertEqual({r["status"] for r in self.rows()}, {"draft", "pushed", "success"})
        monitor.update(self.db, NAME, "pause")
        self.assertEqual(self.deliver("push", "d4", push), 204)
        with self.assertRaises(ValueError):
            monitor.sync(self.db, NAME)

    def test_commit_tracking_ignores_other_commits_and_late_updates(self):
        pr = dict(PR, head={"ref":"fix","sha":"abc"}, base={"sha":"base"})
        run = dict(RUN, head_sha="abc", run_attempt=2, head_branch="fix")
        with self.db:
            monitor.save_rows(self.db, NAME, [monitor.pull(pr), monitor.workflow(run),
                monitor.workflow(dict(run, id=42, head_sha="older")),
                monitor.workflow(dict(run, head_sha="late", updated_at="2025-01-01T00:00:00Z"))])
        row = next(row for row in self.rows() if row["kind"] == "pull")
        self.assertEqual((row["head"],row["base"]), ("abc","base"))
        self.assertEqual([(r["ref"],r["attempt"]) for r in row["runs"]], [("27",2)])
        monitor.update(self.db, NAME, "disconnect")
        self.assertFalse(monitor.commit_runs(self.db, NAME, "abc"))

    @patch.object(monitor, "public_job_log", return_value=None)
    def test_import_from_failed_run_with_rerun_and_ambiguous_step(self, read_log):
        job = {"id": 1, "name": "Package", "run_attempt": 1, "run_id": 27, "conclusion": "failure",
               "steps": [{"name": "Check required jobs", "conclusion": "failure"}]}
        jobs = [dict(job, run_attempt=2, id=2, conclusion="success"), job]
        with patch.object(monitor, "github", return_value={"jobs": jobs, "total_count": 2}) as fetch:
            with self.assertRaises(ValueError):
                import_jobs(self.db, NAME, "99")
            fetch.assert_not_called()
            self.assertEqual(import_jobs(self.db, NAME, "27"), 2)
            self.assertEqual(import_jobs(self.db, NAME, "27"), 0)
        guesses = iter([{"line_ids":[2]}, {"label":"test_failure", "line_ids":[2]}])
        while tick(self.db, 100, 3600, lambda *args: next(guesses)):
            pass
        case, = summaries(self.db)
        self.assertEqual(case["status"], "passed_on_rerun")
        self.assertEqual(case["diagnosis"], "unknown")
        initial = read_incident(self.db, case["case_id"])["timeline"][0]
        self.assertTrue(initial["summary"])
        self.assertIn("Check required jobs", initial["evidence"]["2"])


class WebRoutes(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.server = SimpleNamespace(secret=None, demo=False, sessions=DemoSessions(), server_port=8765,
                                      path=Path(temp.name)/"live", sample_path=Path(temp.name)/"example")
        for path in (self.server.path, self.server.sample_path):
            with closing(connect(path)) as db:
                db.executescript(monitor.SCHEMA)
                if path == self.server.sample_path:
                    monitor.seed_activity(db, 100)
        self.cookie = ""

    def request(self, path, data=None, origin="http://localhost:8765", headers=""):
        method = "POST" if data is not None else "GET"
        raw = json.dumps(data).encode() if data is not None else b""
        request = (f"{method} {path} HTTP/1.0\r\nHost: localhost:8765\r\nOrigin: {origin}\r\n"
                   f"{headers}Cookie: {self.cookie}\r\nContent-Type: application/json\r\n"
                   f"Content-Length: {len(raw)}\r\n\r\n").encode() + raw
        stream = BytesIO()
        socket = SimpleNamespace(settimeout=lambda _: None, makefile=lambda *_: BytesIO(request),
                                 sendall=stream.write)
        Handler(socket, ("127.0.0.1", 10), self.server)
        response = HTTPResponse(SimpleNamespace(makefile=lambda *_: BytesIO(stream.getvalue())))
        response.begin()
        return response

    def test_session_workspace_boundaries(self):
        self.assertEqual(self.request("/").status, 200)
        self.assertEqual(self.request("/inbox?incident=123").status, 303)
        self.assertEqual(self.request("/api/workspace").status, 401)
        self.assertEqual(self.request("/api/login", {"handle": "a"}, "https://example.org").status, 403)
        self.assertEqual(self.request("/api/login", {"handle": "bad handle"}).status, 400)
        session = self.request("/api/login", {"handle":"alex-dev", "sample":True})
        self.cookie = session.getheader("Set-Cookie").split(";")[0]
        for route in PAGES:
            self.assertEqual(self.request(route).status, 200)
        sample = json.load(self.request("/api/workspace"))
        self.assertEqual(len(sample["repositories"]), 5)
        self.assertEqual(self.request("/api/repositories", {"action":"connect","name":NAME}).status, 400)
        live = self.request("/api/login", {"handle":"alex"})
        self.assertEqual(self.request("/api/workspace").status, 401)
        self.cookie = live.getheader("Set-Cookie").split(";")[0]
        self.assertFalse(json.load(self.request("/api/workspace"))["repositories"])
        self.assertEqual(self.request("/api/logout", {}).status, 200)
        self.assertEqual(self.request("/api/workspace").status, 401)
