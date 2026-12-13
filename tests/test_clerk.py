"""Offline request-level checks for the Clerk/GitHub boundary."""
from base64 import urlsafe_b64encode
from io import BytesIO
import json
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from ci_inbox import monitor, workspaces
from ci_inbox.clerk_auth import ClerkAuth
import test_monitor as fixture


class ClerkRoutes(unittest.TestCase):
    setUp = fixture.WebRoutes.setUp
    request = fixture.WebRoutes.request

    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def auth(self, secret=None):
        key = urlsafe_b64encode(b"example.clerk.accounts.dev$").decode().strip("=")
        clerk = ClerkAuth("pk_test_" + key, secret)
        clerk.keys.get_signing_key_from_jwt = lambda _: SimpleNamespace(key=self.key.public_key())
        if not secret:
            clerk.github_account = lambda subject, minute: ""
        self.server.clerk = clerk
        return clerk

    def token(self, **changes):
        now = int(time.time())
        claims = dict(iss=self.server.clerk.issuer, azp="http://localhost:8765",
                      sub="user_one", sid="sess_test", exp=now + 60, iat=now, nbf=now)
        claims.update(changes)
        value = jwt.encode(claims, self.key, algorithm="RS256", headers={"kid":"test"})
        return "Authorization: Bearer " + value + "\r\n"

    def test_no_demo_bypass_and_isolated_sample(self):
        self.auth()
        self.assertEqual(self.request("/api/login", {"handle":"alex"}).status, 403)
        response = self.request("/api/login", {"handle":"alex", "sample":True})
        self.cookie = response.getheader("Set-Cookie").split(";")[0]
        self.assertTrue(json.load(self.request("/api/workspace"))["sample"])
        live = json.load(self.request("/api/workspace", headers=self.token()))
        self.assertFalse(live["sample"])
        self.assertTrue(live["authenticated"])
        self.assertEqual(live["repositories"], [])
        self.assertEqual(self.request("/api/workspace",headers=self.token(exp=1)).status, 401)

    def test_session_validation(self):
        self.auth()
        for claims in (dict(exp=1), dict(nbf=int(time.time()) + 500), dict(sts="pending"),
                       dict(iss="https://wrong.example"), dict(azp="http://localhost:4000"),
                       dict(sub="../wrong"), dict(sid=""), dict(azp=None)):
            self.assertEqual(self.request("/api/workspace",headers=self.token(**claims)).status,401)
        self.assertEqual(self.request("/api/workspace").status,401)
        self.assertEqual(self.request("/api/workspace", headers="Authorization: Bearer garbage\r\n").status,401)
        self.assertEqual(self.request("/api/workspace", headers=self.token()).status,200)

    def test_repair_requires_pairing_and_does_not_accept_arbitrary_commands(self):
        self.auth()
        body = {"action":"send","case_id":"unknown","link":"unknown","confirm":True}
        self.assertEqual(self.request("/api/repair",body).status,401)
        self.assertEqual(self.request("/api/repair",body,headers=self.token()).status,400)
        self.assertEqual(self.request("/api/repair",dict(body,action="pair"),headers=self.token()).status,400)
        a = json.load(self.request("/api/workspace",headers=self.token()))["pairing"]
        b = json.load(self.request("/api/workspace",headers=self.token(sub="user_two")))["pairing"]
        self.assertNotEqual(a["workspace"], b["workspace"])
        self.assertEqual(a["links"], [])
        self.assertEqual(b["links"], [])

    def test_discovery_is_scoped_to_the_signed_in_workspace(self):
        self.auth()
        path = "/api/repair"
        query = {"action":"discover","name":fixture.NAME}
        with patch("ci_inbox.discovery.discover",return_value=([],[])) as scan:
            self.assertEqual(self.request(path,query).status,401)
            session = self.request("/api/login",{"sample":True,"handle":"sample"})
            self.cookie = session.getheader("Set-Cookie").split(";")[0]
            self.assertEqual(self.request(path,query).status,403)
            self.cookie = ""
            body = dict(query,action="connect",scope="all")
            with patch.object(monitor,"github",side_effect=[fixture.INFO,[],[],{"workflow_runs":[]}]):
                self.assertEqual(self.request("/api/repositories",body,headers=self.token()).status,200)
            self.assertEqual(self.request(path,query,headers=self.token(sub="user_two")).status,400)
            scan.assert_not_called()
            response = self.request(path,query,headers=self.token())
            self.assertEqual(response.status,200)
            self.assertEqual(json.load(response)["sessions"],[])
            scan.assert_called_once_with(fixture.NAME)

    def test_user_isolation_and_connection(self):
        self.auth()
        body = {"action":"connect", "name":fixture.NAME, "scope":"all"}
        with patch.object(monitor, "github", side_effect=[fixture.INFO, [fixture.PR], [], {"workflow_runs":[]}]):
            self.assertEqual(self.request("/api/repositories", body, headers=self.token()).status, 200)
        read = lambda user: json.load(self.request("/api/workspace", headers=self.token(sub=user)))
        self.assertEqual(read("user_one")["repositories"][0]["name"], fixture.NAME)
        self.assertEqual(read("user_two")["repositories"], [])
        remove = dict(body, action="disconnect")
        self.assertEqual(self.request("/api/repositories", remove, headers=self.token(sub="user_two")).status, 400)
        self.assertEqual(len(read("user_one")["activity"]),1)
        self.assertEqual(len(list(workspaces.saved(self.server.path))),2)

    def test_server_verified_github_and_repo_picker(self):
        self.auth("backend-only-test-key")
        headers = self.token() + "X-GitHub-Filter: forged\r\n"
        account = {"provider":"oauth_github", "verification":{"status":"verified"}, "username":"octocat"}
        user = {"id":"user_one", "external_accounts":[account]}
        with patch("ci_inbox.clerk_auth.urlopen", return_value=BytesIO(json.dumps(user).encode())) as fetch:
            self.assertEqual(json.load(self.request("/api/session",headers=headers))["handle"], "octocat")
            self.assertEqual(fetch.call_args.args[0].full_url, "https://api.clerk.com/v1/users/user_one")
        with patch.object(monitor,"github_request",return_value=[fixture.INFO, dict(fixture.INFO,private=True)]) as get:
            result = json.load(self.request("/api/github/repositories",headers=headers))
            self.assertEqual(result["names"],[fixture.NAME])
            self.assertTrue(get.call_args.args[0].startswith("users/octocat/repos?"))
        for path in ("/login","/signup","/overview","/"):
            page = self.request(path).read()
            self.assertIn(b"clerk.browser.js",page)
            self.assertNotIn(b"backend-only-test-key",page)

    def test_unlinked_github_cannot_select_personal_scope(self):
        self.auth()
        body = {"action":"connect","name":fixture.NAME,"scope":"mine"}
        self.assertEqual(self.request("/api/repositories",body,headers=self.token()).status,400)
        self.assertNotIn(b"clerk.browser.js",self.request("/login?sample=1").read())

    def test_worker_discovers_personal_queues(self):
        from contextlib import closing
        from inbox import connect, run_worker, submit
        clerk = self.auth()
        path = workspaces.personal(self.server.path, clerk.issuer, "user_one")
        with closing(connect(path)) as db:
            submit(db, "id", "my-case", "failure", "test", time.time())
        with closing(connect(self.server.path)) as base:
            run_worker(base, 600, None, once=True, path=self.server.path)
            self.assertEqual(base.execute("SELECT count(*) FROM incidents").fetchone()[0], 0)
        case = "/api/incident?id=my-case"
        self.assertEqual(self.request(case, headers=self.token()).status, 200)
        self.assertEqual(self.request(case, headers=self.token(sub="user_two")).status, 404)
