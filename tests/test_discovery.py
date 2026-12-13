"""Session discovery is scoped to connected, verified Git checkouts."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ci_inbox import discovery, handoffs, monitor
from inbox import connect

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

    def test_stale_selection_or_different_workspace_cannot_pair(self):
        payload = self.selection()
        with self.assertRaises(ValueError):
            discovery.handle(self.db,"another",REPO,payload)
        self.commit()
        with self.assertRaises(ValueError):
            discovery.handle(self.db,"workspace",REPO,payload)
        self.assertFalse(handoffs.public_links(self.db))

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
