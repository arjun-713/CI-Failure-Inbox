"""Session discovery is scoped to connected, verified Git checkouts."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ci_inbox import discovery, handoffs, monitor
from inbox import connect, read_incident, submit, tick

REPO = "acme/checkout"
SID = "12345678-1234-1234-1234-123456789012"


class Discovery(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git","-C",str(self.path),*args], text=True).strip()

    def commit(self):
        self.git("-c","user.name=Test","-c","user.email=fixture@example.org","-c","commit.gpgsign=false",
                 "commit","--allow-empty","-qm","test")
        self.sha = self.git("rev-parse","HEAD")

    def index(self, rel, create, values):
        index = self.home / rel
        index.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(index)) as db:
            db.execute(create)
            for query, params in values:
                db.execute(query,params)
            db.commit()
        return index

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.path = self.home/"Projects/checkout"
        self.path.mkdir(parents=True)
        self.git("init","-q","-b","main")
        self.git("remote","add","origin","https://github.com/" + REPO + ".git")
        self.commit()
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(monitor.SCHEMA)
        with self.db:
            self.db.execute("INSERT INTO repositories(name,branch,scope,synced,checked) VALUES(?,'main','all',1,1)", (REPO,))
        self.claude = self.home/".claude/projects"/re.sub("[^a-zA-Z0-9]","-",str(self.path))/(SID+".jsonl")
        self.claude.parent.mkdir(parents=True)
        self.claude.write_text("Private text that should never appear")
        for p in [patch.object(Path,"home",return_value=self.home),
                  patch.dict(os.environ,{"CODEX_HOME":"","INBOX_CHECKOUT_ROOTS":str(self.home/"Projects"),
                                         "CLAUDE_CONFIG_DIR":"","XDG_DATA_HOME":""}),
                  patch.object(handoffs,"executable_for",return_value="/fixture/tool")]:
            p.start()
            self.addCleanup(p.stop)

    def scan(self):
        return discovery.handle(self.db,"workspace",REPO,{"action":"discover"})

    def selection(self):
        item, = self.scan()["sessions"]
        return dict(action="pair",token=item["token"],automatic=False,confirm=True)

    def test_all_tools_filter_by_folder_branch_parent_and_archive(self):
        self.index(".codex/state_5.sqlite",
                   "CREATE TABLE threads(id,cwd,updated_at,git_branch,git_sha,archived,git_origin_url,agent_role)",[
            ("INSERT INTO threads VALUES(?,?,?,?,?,?,NULL,NULL)", (sid,cwd,101,branch,self.sha,archived))
            for sid,cwd,branch,archived in [(SID,str(self.path),"main",0), ("2"+SID[1:],"/other","main",0),
                    ("3"+SID[1:],str(self.path),"other",0), ("4"+SID[1:],str(self.path),"main",1)]])
        self.index(".local/share/opencode/opencode.db",
                   "CREATE TABLE session_v2(id,directory,time_updated,parent_id,time_archived)",[
            ("INSERT INTO session_v2 VALUES(?,?,?,?,NULL)",("ses_abcdef",str(self.path),1794511323969,None)),
            ("INSERT INTO session_v2 VALUES(?,?,?,?,NULL)",("ses_other1",str(self.path),100,"parent"))])
        cursor = self.index("Library/Application Support/Cursor/User/workspaceStorage/abc/state.vscdb",
                            "CREATE TABLE ItemTable(key,value)",[
            ("INSERT INTO ItemTable VALUES('composer.composerData',?)",
             (json.dumps({"selectedComposerIds":[SID], "lastFocusedComposerIds":[SID]}),))])
        cursor.with_name("workspace.json").write_text(json.dumps({"folder":self.path.as_uri()}))
        view = self.scan()
        self.assertEqual(len(view["sessions"]),4)
        self.assertEqual({s["agent"] for s in view["sessions"]},set(handoffs.TOOLS))
        self.assertEqual(view["sessions"][0]["match"],"commit")
        self.assertNotIn(str(self.home),json.dumps(view))
        self.assertNotIn(SID,json.dumps(view))
        self.assertNotIn("Private text",json.dumps(view))
        self.assertFalse(handoffs.public_links(self.db))

    def test_connection_uses_only_server_metadata(self):
        payload = dict(self.selection(), checkout="/other",session="bad",agent="codex")
        discovery.handle(self.db,"workspace",REPO,payload)
        row, = self.db.execute("SELECT * FROM coding_sessions")
        self.assertEqual((row["checkout"],row["agent"],row["session"],row["automatic"]),
                         (str(self.path),"claude",SID,0))
        self.assertFalse(self.db.execute("SELECT * FROM repair_requests").fetchall())

    def test_recent_parent_commit_excludes_desktop_child_sessions(self):
        parent = self.sha
        self.commit()
        stamp = int(self.git("log","-1","--format=%ct"))
        index = self.index(".codex/state_5.sqlite",
            "CREATE TABLE threads(id,cwd,updated_at,git_branch,git_sha,archived,agent_role,source,attached_thread_parent_id)",[
            ("INSERT INTO threads VALUES(?,?,?,?,?,0,NULL,?,?)", (sid,str(self.path),stamp-31,"main",parent,source,attached))
            for sid,source,attached in [(SID,"vscode",None),("2"+SID[1:],'{"subagent":{}}',None),
                                        ("3"+SID[1:],"vscode",SID)]])
        choices = [m for m in self.scan()["sessions"] if m["agent"]=="codex"]
        self.assertEqual([(s["match"],s["recommended"]) for s in choices],[("parent",True)])
        with closing(sqlite3.connect(index)) as db, db:
            db.execute("UPDATE threads SET updated_at=?", (stamp-301,))
        self.assertFalse(any(s["recommended"] for s in self.scan()["sessions"]))
        self.assertFalse(handoffs.public_links(self.db))

    def test_coauthor_recommendation_requires_unique_session_and_explicit_pairing(self):
        self.assertFalse(self.scan()["sessions"][0]["recommended"])
        self.git("-c","user.name=Test","-c","user.email=fixture@example.org","-c","commit.gpgsign=false",
                 "commit","--allow-empty","-qm","test\n\nCo-authored-by: Claude Code <bot@example.org>")
        self.sha = self.git("rev-parse","HEAD")
        session, = self.scan()["sessions"]
        self.assertTrue(session["recommended"])
        self.assertEqual(session["match"], "coauthor")
        self.index(".codex/state_5.sqlite",
                   "CREATE TABLE threads(id,cwd,updated_at,git_branch,git_sha,archived,git_origin_url)",[
            ("INSERT INTO threads VALUES(?,?,?,?,?,0,NULL)", (sid,str(self.path),101,"main",self.sha))
            for sid in (SID,"2"+SID[1:])])
        sessions = self.scan()["sessions"]
        self.assertFalse(any(s["recommended"] for s in sessions))
        self.assertEqual([s["agent"] for s in sessions if s["recommendedForAgent"]], ["claude"])
        self.claude.with_name("2"+self.claude.name[1:]).touch()
        self.assertFalse(any(s["recommendedForAgent"] for s in self.scan()["sessions"]))
        self.assertFalse(handoffs.public_links(self.db))

    def test_stale_selection_or_different_workspace_cannot_pair(self):
        payload = self.selection()
        with self.assertRaises(ValueError):
            discovery.handle(self.db,"another",REPO,payload)
        self.commit()
        with self.assertRaises(ValueError):
            discovery.handle(self.db,"workspace",REPO,payload)
        self.assertFalse(handoffs.public_links(self.db))

    def test_local_probe_resumes_recommended_session_only_once(self):
        self.git("-c","user.name=Test","-c","user.email=fixture@example.org","-c","commit.gpgsign=false",
                 "commit","--allow-empty","-qm","test\n\nCo-authored-by: Claude Code <bot@example.org>")
        target, = [s for s in self.scan()["sessions"] if s["recommendedForAgent"]]
        discovery.handle(self.db, "workspace", REPO, dict(action="pair",token=target["token"],
                                                        confirm=True,automatic=True))
        log = "AssertionError: expected 2"
        identity = dict(repository=REPO,branch="main",head_sha=self.git("rev-parse","HEAD"),job="probe")
        event = dict(source="local_ci",identity=identity,run_attempt=1,log=log,digest="test")
        submit(self.db,"failed","probe","failure","job",time.time(),fixtures={"job":log},delivery=event)
        tick(self.db,time.time(),600)
        (self.path / "unfinished").write_text("original")
        binary = self.home / "fixture-claude"
        binary.write_text('#!/bin/sh\nset -eu\n[ "$2" = "--resume" ]\n'
                          'cat >> ../received\n'
                          'printf \'{"subtype":"success","is_error":false,"session_id":"%s"}\\n\' "$3"\n')
        binary.chmod(0o700)
        with patch.object(handoffs,"executable_for",return_value=str(binary)):
            handoffs.service(self.db,delivery_only=True)
            handoffs.service(self.db,delivery_only=True)
        row, = self.db.execute("SELECT * FROM repair_requests")
        self.assertEqual((row["status"], row["agent"]), ("sent","claude"))
        self.assertEqual((self.path / "unfinished").read_text(),"original")
        first = read_incident(self.db,"probe")["timeline"][0]
        self.assertEqual((self.path.parent / "received").read_text(), handoffs.prompt(first))

    def test_missing_tool_or_missing_index_cannot_pair(self):
        payload = self.selection()
        for failure in (dict(payload,confirm=False),dict(payload,automatic="false")):
            with self.assertRaises(ValueError):
                discovery.handle(self.db,"workspace",REPO,failure)
        with patch.object(handoffs,"executable_for",return_value=None), self.assertRaises(ValueError):
            discovery.handle(self.db,"workspace",REPO,payload)
        self.claude.unlink()
        with self.assertRaises(ValueError):
            discovery.handle(self.db,"workspace",REPO,payload)

    def test_wrong_origin_and_unconnected_repo_excluded(self):
        self.git("remote","set-url","origin","git@github.com:other/checkout.git")
        self.assertEqual(self.scan()["sessions"],[])
        with patch.object(discovery,"discover") as scan, self.assertRaises(ValueError):
            discovery.handle(self.db,"workspace","other/checkout",{"action":"discover"})
        scan.assert_not_called()
