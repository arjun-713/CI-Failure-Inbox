from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ci_inbox import autopilot as auto
from inbox import connect, tick, read_incident

REPO = "acme/game"
RUN = dict(id=30, workflow_id=4, name="Checks", event="push", head_branch="fix-score",
           path=".github/workflows/tests.yml", head_repository={"full_name":REPO},
           head_sha="a"*40, actor={"login":"sam"}, conclusion="failure",run_attempt=1)
JOB = dict(id=100, run_id=30, name="Score", head_sha=RUN["head_sha"], run_attempt=1,
           conclusion="failure",steps=[])


class Autopilot(unittest.TestCase):
    def test_scope_and_run_filter(self):
        for branch, file in [("stable","lib/a.ts"),("main","lib/a.ts"),("master","lib/a.ts"),
                             ("fix-score","../lib/a.ts"),("fix-score",".github/workflows/a.yml"),
                             ("fix-score","lib/*"),("fix*","a.ts")]:
            with self.assertRaises(ValueError):
                auto.check_scope(branch,"tests.yml",file,"stable")
        auto.check_scope("fix-score","tests.yml","lib/a.ts","stable")
        for changes in (dict(event="pull_request"),dict(path="different.yml"),dict(head_sha="b"*40),
                        dict(actor={"login":"other"}),dict(head_branch="other"),
                        dict(head_repository={"full_name":"other/game"})):
            self.assertIsNone(auto.choose_run([dict(RUN,**changes)],REPO,"fix-score",
                                               "a"*40,"tests.yml","sam"))

    def test_only_exact_child_and_workflow_can_complete(self):
        state = dict(run=30, workflow_id=4, job="Score",fix="b"*40)
        run = dict(RUN,id=31,head_sha=state["fix"],conclusion="success")
        job = dict(JOB,id=101,run_id=31,head_sha=state["fix"],conclusion="success")
        for wrong in [dict(state,run=31),dict(state,workflow_id=9),dict(state,job="Other"),
                      dict(state,fix="c"*40)]:
            with self.assertRaises(ValueError):
                auto.verified_job(run,[job],wrong)
        for jobs in [[],[job,job],[dict(job,run_id=30)],[dict(job,conclusion="skipped")]]:
            with self.assertRaises(ValueError):
                auto.verified_job(run,jobs,state)
        self.assertEqual(auto.verified_job(run,[job],state),job)
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"watch.sqlite"
            db = connect(path)
            with patch.object(auto,"github",return_value="AssertionError: expected 6"):
                case = auto.enqueue(db,REPO,RUN,JOB)
            tick(db,1,3600)
            db.close()
            db = connect(path)
            self.addCleanup(db.close)
            for _ in range(2):
                self.assertEqual(auto.enqueue(db,REPO,run,job,(case,RUN["head_sha"])),case)
                tick(db,2,3600)
            item = read_incident(db,case)
            self.assertEqual(item["status"],"passed_on_rerun")
            self.assertEqual([entry["identity"]["run"] for entry in item["timeline"]],[30,31])
            self.assertEqual(item["timeline"][-1]["identity"]["repair_of"],RUN["head_sha"])

    def test_one_file_action_cannot_publish_unrelated_staged_data(self):
        with TemporaryDirectory() as tmp:
            git = lambda *args: auto.git(tmp,*args)
            git("init","-b","feature")
            git("config","user.name","Tester")
            git("config","user.email","tester@example.com")
            source = "return 8 - n\n"
            (Path(tmp)/"game.ts").write_text(source)
            git("add","game.ts")
            git("commit","--no-gpg-sign","-m","initial")
            original = git("rev-parse","HEAD")
            (Path(tmp)/"extra").write_text("keep local")
            git("add","extra")
            action = dict(action="commit_and_push",old="8",new="7",subject="Correct scoring")
            for fields in (dict(action="decline"),dict(old=""),dict(old="missing"),
                           dict(new="8"),dict(subject="bad\nmessage")):
                with self.assertRaises(ValueError):
                    auto.prepare(tmp,original,"game.ts",source,dict(action,**fields))
            fix = auto.prepare(tmp,original,"game.ts",source,action)
            self.assertEqual(git("rev-parse",fix+"^"),original)
            self.assertEqual(git("show",fix+":game.ts"),"return 7 - n")
            self.assertEqual(git("diff","--name-only",original,fix),"game.ts")
            self.assertEqual(git("diff","--cached","--name-only"),"extra")
            self.assertEqual(git("rev-parse","HEAD"),original)
