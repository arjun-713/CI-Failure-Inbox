import json
import unittest
from unittest.mock import patch

from ci_inbox import monitor, reviews
import test_monitor as fixture
from inbox import connect


PULL = dict(fixture.PR, head={"sha": "abc", "ref": "fix"}, base={"sha": "def", "repo": fixture.INFO},
            changed_files=2, additions=2, deletions=0)
FILES = [{"filename":"lib/main.py", "patch":"+assert value == 1"},
         {"filename":".env.local", "patch":"+secret"}]
OUTPUT = {"summary": "Adds a check", "coverage": "No tests shown", "checks": ["Run the unit suite"],
          "observations": [{"file":"lib/main.py", "kind":"change", "detail":"Adds an assertion."}]}


class Reviews(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(monitor.SCHEMA)
        self.db.execute("""INSERT INTO repositories(name,branch,scope,synced,checked)
                           VALUES(?, 'main','all',1,1)""", (fixture.NAME,))
        self.db.commit()
        self.payload = {"name":fixture.NAME, "number":12, "provider":"local", "action":"analyze"}
        configured = patch.object(reviews,"providers",return_value={"local":"test","openai":"test-cloud"})
        configured.start()
        self.addCleanup(configured.stop)

    @patch.object(reviews,"LlamaCpp")
    @patch.object(monitor,"github")
    def test_review_persists_and_reuses_revision(self, fetch, local):
        fetch.side_effect = [PULL, FILES, PULL]
        local.return_value.return_value = OUTPUT
        report = reviews.review(self.db,self.payload)
        self.assertTrue(report["partial"])
        self.assertEqual(report["files"],1)
        self.assertNotIn(".env.local",str(local.return_value.call_args))
        self.assertTrue(reviews.review(self.db,self.payload)["cached"])
        self.assertEqual(local.return_value.call_count,1)
        saved = reviews.history(self.db)[0]
        self.assertEqual(reviews.review(self.db,dict(self.payload,**saved,action="read")),report)
        self.assertEqual(self.db.execute("SELECT count(*) FROM activity").fetchone()[0],1)
        monitor.update(self.db,fixture.NAME,"disconnect")
        self.assertFalse(reviews.history(self.db))

    @patch.object(reviews,"OpenAI")
    @patch.object(monitor,"github")
    def test_cloud_is_explicit_and_invalid_citations_are_rejected(self,fetch,cloud):
        payload = dict(self.payload, provider="openai", confirmPaidModel="test-cloud")
        fetch.side_effect = [PULL, FILES, PULL, FILES, PULL]
        bad = dict(OUTPUT, observations=[dict(OUTPUT["observations"][0],file="unrelated.py")])
        cloud.return_value.side_effect = [bad, OUTPUT]
        cloud.return_value.usage = {"input_tokens": 900, "output_tokens": 300}
        with self.assertRaisesRegex(ValueError,"unsupported review"):
            reviews.review(self.db, payload)
        self.assertFalse(reviews.history(self.db))
        report = reviews.review(self.db, payload)
        self.assertEqual(report["provider"],"openai")
        self.assertEqual(report["usage"]["output_tokens"], 300)
        self.assertGreaterEqual(report["elapsed"], 0)
        self.assertTrue(reviews.review(self.db, payload)["cached"])
        self.assertEqual(cloud.return_value.call_count, 2)

    @patch.object(reviews, "OpenAI")
    @patch.object(monitor, "github")
    def test_cloud_requires_confirmation_for_current_model(self, fetch, cloud):
        for confirmation in (None, True, "previous-model"):
            with self.assertRaisesRegex(ValueError, "Confirm"):
                reviews.review(self.db, dict(self.payload, provider="openai", confirmPaidModel=confirmation))
        fetch.assert_not_called()
        cloud.assert_not_called()

    @patch.object(monitor,"github")
    def test_invalid_inputs_never_fetch(self,fetch):
        for values in ({"name":"not/connected"}, {"provider":"other"}, {"number":"../issues"},
                       {"action":"unknown"}, {"number":0}, {"number":"123?x"}):
            with self.assertRaises(ValueError):
                reviews.review(self.db,dict(self.payload,**values))
        fetch.assert_not_called()

    def test_sensitive_and_oversized_diffs(self):
        files = [{"filename":"main.js","patch":"+token=123\n" + ("x" * 23000)},
                 {"filename":"key.pem","patch":"secret"},{"filename":"logo.png"}]
        result = reviews.excerpts(files)
        self.assertEqual(len(result),1)
        self.assertNotIn("123",result[0]["patch"])
        self.assertTrue(result[0]["clipped"])
        with self.assertRaises(ValueError):
            reviews.excerpts(files[1:])


class ReviewRoutes(unittest.TestCase):
    setUp = fixture.WebRoutes.setUp
    request = fixture.WebRoutes.request

    def test_no_anonymous_or_sample_charges(self):
        path = "/api/pr-review"
        self.assertEqual(self.request(path,{}).status,401)
        session = self.request("/api/login", {"sample":True,"handle":"alex"})
        self.cookie = session.getheader("Set-Cookie").split(";")[0]
        self.assertEqual(self.request(path,{"provider":"openai","action":"analyze"}).status,403)
        workspace = json.load(self.request("/api/workspace"))
        self.assertFalse(workspace["providers"])
        self.assertFalse(workspace["reviews"])
