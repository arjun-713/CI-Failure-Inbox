from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from ci_inbox import handoffs, monitor
from ci_inbox.server import queue_job, summaries
from inbox import connect, read_incident, tick


SESSION = "12345678-abcd-1234-abcd-123456789012"
REPO = "acme/checkout"


class Handoffs(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git","-C",str(self.root),*args],text=True).strip()

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "checkout"
        self.root.mkdir()
        self.git("init","-q","-b","main")
        self.git("remote","add","origin","git@github.com:acme/checkout.git")
        self.commit()
        self.path = Path(temp.name) / "inbox.sqlite"
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript(monitor.SCHEMA)
        with self.db:
            self.db.execute("INSERT INTO repositories(name,branch,scope,synced,checked) VALUES(?, 'main','all',1,1)", (REPO,))
        runner = patch.object(handoffs,"run_agent")
        self.agent = runner.start()
        self.addCleanup(runner.stop)

    def commit(self):
        self.git("-c","user.name=Fixture","-c","user.email=test@example.org","-c","commit.gpgsign=false",
                 "commit","-q","--allow-empty","-m","test")
        self.sha = self.git("rev-parse","HEAD")

    def incident(self, job_id=123, branch="main", sha=None, log="setup\nAssertionError: expected 1 token=private"):
        job = dict(run_id=17,id=job_id,name=f"Test {job_id}",workflow_name="CI",run_attempt=1,
                   head_branch=branch,head_sha=sha or self.sha,conclusion="failure")
        body = json.dumps({"action":"completed","repository":{"full_name":REPO},"workflow_job":job}).encode()
        queue_job(self.db, str(job_id), body, time.time(), job_log=log)
        def model(prompt, data, schema):
            if "label" in schema["properties"]:
                return {"line_ids":[2],"label":"test_failure"}
            return {"line_ids":[2]}
        tick(self.db,time.time(),3600,model)
        return next(item["case_id"] for item in summaries(self.db) if item["identity"]["job_id"] == job_id)

    def pair(self, agent="codex", auto=True, session=SESSION):
        return handoffs.pair(self.db,REPO,agent,self.root,session,auto)

    def view(self, case):
        return handoffs.describe(self.db, read_incident(self.db,case), True)

    def test_auto_delivers_at_most_once_per_commit_after_restart(self):
        self.pair()
        case = self.incident()
        self.incident(124)
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            handoffs.service(db)
        handoffs.service(self.db)
        self.agent.assert_called_once()
        link, prompt = self.agent.call_args.args
        self.assertEqual(link["session"],SESSION)
        self.assertEqual(prompt, (
            "Fix this CI failure and confirm the check passes.\n\n"
            f"{REPO}@{self.sha[:10]} (main)\n"
            'CI / Test 123 · test failure\n'
            'L2  "AssertionError: expected 1 token=[REDACTED]"\n'
            f"https://github.com/{REPO}/actions/runs/17/job/123"))
        self.assertIn("AssertionError",prompt)
        self.assertNotIn("private",prompt)
        self.assertNotIn("setup",prompt)
        self.assertEqual(self.view(case)["prompt"], prompt)
        self.assertEqual(self.view(case)["request"]["status"],"sent")
        self.assertEqual(read_incident(self.db,case)["status"],"waiting")

    def test_ambiguous_agents_require_explicit_selection(self):
        self.pair()
        self.pair("claude")
        case = self.incident()
        handoffs.service(self.db)
        self.agent.assert_not_called()
        choices = self.view(case)["targets"]
        self.assertEqual(len(choices),2)
        target = next(r["id"] for r in choices if r["agent"]=="claude")
        handoffs.request(self.db,case,target)
        with self.assertRaises(ValueError):
            handoffs.request(self.db,case,target)
        handoffs.service(self.db)
        self.assertEqual(self.agent.call_args.args[0]["agent"],"claude")

    def test_auto_does_not_guess_from_branch_summary_or_old_build(self):
        old = self.incident()
        self.pair()
        self.incident(2,branch="other")
        self.incident(3,sha="0"*40)
        self.incident(4,log=None)
        handoffs.service(self.db)
        self.agent.assert_not_called()
        self.assertEqual(len(self.view(old)["targets"]),1)

    def test_dirty_tree_blocks_and_is_never_replayed(self):
        self.pair()
        case = self.incident()
        (self.root / "in-progress").write_text("work")
        handoffs.service(self.db)
        self.assertEqual(self.view(case)["request"]["status"],"blocked")
        handoffs.service(self.db)
        self.agent.assert_not_called()

    def test_only_untracked_finder_metadata_is_ignored(self):
        (self.root / ".DS_Store").write_text("metadata")
        self.assertEqual(handoffs.checkout_state(self.root, REPO, clean=True), ("main", self.sha))
        unrelated = self.root / "notes\n?? .DS_Store"
        unrelated.write_text("work")
        with self.assertRaises(ValueError):
            handoffs.checkout_state(self.root, REPO, clean=True)
        unrelated.unlink()
        self.git("add", ".DS_Store")
        with self.assertRaises(ValueError):
            handoffs.checkout_state(self.root, REPO, clean=True)

    def test_local_probe_never_dispatches_through_normal_relay(self):
        self.pair("claude")
        case = self.incident()
        with self.db:
            self.db.execute("UPDATE timeline SET details=json_set(details,'$.source','local_ci')")
        handoffs.service(self.db)
        self.assertEqual(self.view(case)["request"]["status"], "blocked")
        self.agent.assert_not_called()

    def test_moved_checkout_and_paused_repository(self):
        self.pair()
        case = self.incident()
        monitor.update(self.db,REPO,"pause")
        handoffs.service(self.db)
        self.assertFalse(self.view(case)["targets"])
        monitor.update(self.db,REPO,"resume")
        self.commit()
        handoffs.service(self.db)
        self.assertEqual(self.view(case)["request"]["status"],"blocked")
        self.agent.assert_not_called()

    def test_completed_run_does_not_dispatch(self):
        self.pair(auto=False)
        case = self.incident()
        handoffs.request(self.db,case,self.view(case)["targets"][0]["id"])
        with self.db:
            self.db.execute("UPDATE incidents SET status='passed_on_rerun'")
        handoffs.service(self.db)
        self.agent.assert_not_called()

    def test_bad_origin_and_unsafe_session(self):
        with self.assertRaises(ValueError):
            self.pair(session="--last")
        self.git("remote","set-url","origin","https://github.com/acme/other")
        with self.assertRaises(ValueError):
            self.pair()

    def test_hook_requires_new_commit_in_exact_checkout(self):
        def hook(event):
            return handoffs.pair(self.db, REPO,"claude",self.root,hook={
                "cwd":str(self.root),"session_id":SESSION,"hook_event_name":event,"prompt":"unrelated"})
        hook("UserPromptSubmit")
        hook("Stop")
        self.assertFalse(handoffs.public_links(self.db))
        hook("UserPromptSubmit")
        self.commit()
        hook("Stop")
        link, = handoffs.public_links(self.db)
        self.assertEqual(link["sha"], self.sha)
        self.assertNotIn(SESSION,str(link))
        self.assertNotIn("unrelated",str(link))
        monitor.update(self.db,REPO,"disconnect")
        self.assertFalse(handoffs.public_links(self.db))

    def test_failure_after_launch_is_not_retried(self):
        self.pair()
        case = self.incident()
        self.agent.side_effect = subprocess.TimeoutExpired("agent",1)
        handoffs.service(self.db)
        handoffs.service(self.db)
        self.agent.assert_called_once()
        self.assertEqual(self.view(case)["request"]["status"],"failed")


class Commands(unittest.TestCase):
    def test_local_standin_receives_only_brief_on_stdin(self):
        with TemporaryDirectory() as temp:
            binary = Path(temp) / "fixture-agent"
            binary.write_text('#!/bin/sh\ncat > brief.txt\nprintf "%s\\n" "$@" > argv.txt\n')
            binary.chmod(0o700)
            with patch("ci_inbox.handoffs.shutil.which",return_value=str(binary)):
                link = dict(agent="codex",session=SESSION,checkout=temp)
                message = 'CI failed · fixture\nTest · test failure\nL2  "assert False"\nhttps://github.com/acme/checkout/actions/runs/17'
                handoffs.run_agent(link,message)
            self.assertEqual((Path(temp) / "brief.txt").read_text(),message)
            self.assertEqual((Path(temp) / "argv.txt").read_text().splitlines()[-3:], ["resume",SESSION,"-"])

    def test_summary_requests_a_fix_without_assuming_a_cause(self):
        first = {"identity": {"case_id": "build-1"}, "diagnosis": {"label":"unknown","line_ids":[]},
                 "summary": True, "evidence":{"1":"Tests exited with code 1"}}
        self.assertEqual(handoffs.prompt(first),
                         'Fix this CI failure and confirm the check passes.\n\n'
                         'build-1\ncause unclear\nContext  "Tests exited with code 1"')

    def test_runner_failure_allows_reporting_a_blocker(self):
        first = {"identity": {"case_id": "build-1"},
                 "diagnosis": {"label": "runner_error","line_ids": [1]},
                 "evidence": {"1": "runner disconnected"}}
        self.assertIn("report what's blocking the run", handoffs.prompt(first))
        resolved = {"timeline": [first], "status": "passed_on_rerun"}
        self.assertEqual(handoffs.describe(None, resolved, False)["prompt"],
                         'build-1\nrunner error\nL1  "runner disconnected"')

    @patch.dict(os.environ, {"CLERK_SECRET_KEY":"test","OPENAI_API_KEY":"test"})
    @patch("ci_inbox.handoffs.shutil.which",return_value="/fixtures/agent")
    @patch("ci_inbox.handoffs.subprocess.run")
    def test_prompt_is_data_and_env_is_minimal(self, run, which):
        run.return_value.stdout = json.dumps(dict(session_id=SESSION, is_error=False, subtype="success"))
        for agent in handoffs.TOOLS:
            link = dict(agent=agent,session=SESSION,checkout="/tmp/fixture")
            handoffs.run_agent(link, "untrusted log text")
            cmd, = run.call_args.args
            options = run.call_args.kwargs
            self.assertIn(SESSION,cmd)
            self.assertNotIn("untrusted log text",cmd)
            self.assertEqual(options["input"],"untrusted log text")
            self.assertNotIn("OPENAI_API_KEY",options["env"])
            self.assertNotIn("CLERK_SECRET_KEY",options["env"])
            self.assertFalse(options.get("shell"))

    @patch("ci_inbox.handoffs.executable_for", return_value="/fixtures/claude")
    @patch("ci_inbox.handoffs.subprocess.run")
    def test_delivery_check_disables_tools_and_verifies_session(self, run, which):
        link = dict(agent="claude",session=SESSION,checkout="/tmp/fixture")
        for response in ("invalid", "[]", json.dumps(dict(session_id="other",is_error=False,subtype="success")),
                         json.dumps(dict(session_id=SESSION,is_error=True,subtype="success"))):
            run.return_value.stdout = response
            with self.assertRaises(subprocess.SubprocessError):
                handoffs.run_agent(link, "brief", delivery_only=True)
        run.return_value.stdout = json.dumps(dict(session_id=SESSION,is_error=False,subtype="success"))
        handoffs.run_agent(link, "brief", delivery_only=True)
        cmd, = run.call_args.args
        self.assertEqual(cmd[cmd.index("--tools")+1], "")
        self.assertIn("--safe-mode", cmd)
        self.assertIn("--strict-mcp-config", cmd)
        self.assertEqual(cmd[cmd.index("--resume")+1], SESSION)
        self.assertEqual(run.call_args.kwargs["input"], "brief")
        with self.assertRaises(ValueError):
            handoffs.run_agent(dict(link,agent="cursor"), "brief", delivery_only=True)

    @patch("ci_inbox.handoffs.executable_for",return_value="/fixtures/codex")
    @patch("ci_inbox.handoffs.subprocess.run")
    def test_codex_probe_requires_session_and_brief_receipt(self, run, which):
        link = dict(agent="codex",session=SESSION,checkout="/tmp/fixture")
        data = [{"type":"thread.started","thread_id":SESSION},
                {"type":"item.completed","item":{"type":"agent_message","text":"CI_BRIEF_RECEIVED job-123"}},
                {"type":"turn.completed"}]
        output = "\n".join(map(json.dumps,data))
        run.return_value.stdout = output
        handoffs.run_agent(link,"brief\njob-123",delivery_only=True)
        cmd, = run.call_args.args
        self.assertIn("read-only",cmd)
        self.assertIn("--ignore-user-config",cmd)
        self.assertNotIn("workspace-write",cmd)
        self.assertEqual(cmd[-3:],["resume",SESSION,"-"])
        for bad in (output.replace(SESSION,"other"),output.replace("job-123","job-124"),
                    output.splitlines()[0],output.replace("turn.completed","turn.failed")):
            with self.assertRaises(subprocess.SubprocessError):
                handoffs.verify_codex_probe(bad,SESSION,"brief\njob-123")

    def test_codex_probe_accepts_linked_reply_only_for_exact_job(self):
        job = "https://github.com/acme/checkout/actions/runs/27/job/321"
        output = "\n".join(map(json.dumps, [
            {"type":"thread.started","thread_id":SESSION},
            {"type":"turn.started"},
            {"type":"item.completed","item":{"type":"agent_message","text":f"Read only. See [CI check]({job})."}},
            {"type":"turn.completed"},
        ]))
        handoffs.verify_codex_probe(output,SESSION,"brief\n"+job)
        for bad in (output.replace(job,job+"0"), output.replace(SESSION,"wrong"),
                    output.replace("agent_message","command_execution"),output+"\n"+output,
                    output.replace("turn.completed","turn.failed"),output.replace(job,"unrelated")):
            with self.assertRaises(subprocess.SubprocessError):
                handoffs.verify_codex_probe(bad,SESSION,"brief\n"+job)
