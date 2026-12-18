"""Local mode stays independent of personal Clerk databases."""
import json
import re
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

import test_clerk
import test_monitor as fixture
from ci_inbox import monitor, workspaces


class LocalRoutes(unittest.TestCase):
    request = fixture.WebRoutes.request
    auth = test_clerk.ClerkRoutes.auth
    token = test_clerk.ClerkRoutes.token

    @classmethod
    def setUpClass(cls):
        test_clerk.ClerkRoutes.setUpClass()
        cls.key = test_clerk.ClerkRoutes.key

    def setUp(self):
        fixture.WebRoutes.setUp(self)
        self.server.local = True
        self.server.worker = SimpleNamespace(is_alive=lambda:True)
        self.server.model = "Local rules"

    def test_local_workspace_without_clerk_or_cookies(self):
        self.assertEqual(self.request("/").getheader("Location"), "/overview")
        self.assertEqual(self.request("/login").getheader("Location"), "/overview")
        for route in ("/overview","/inbox","/repositories","/settings"):
            response = self.request(route)
            self.assertEqual(response.status,200)
            self.assertNotIn(b"clerk.js",response.read())
        result = json.load(self.request("/api/workspace"))
        self.assertTrue(result["local"] and result["worker"])
        self.assertFalse(result["githubConfigured"] or result["authenticated"] or result["sample"])
        self.assertEqual(result["pairing"]["workspace"], "local")
        self.assertEqual(self.request("/api/login",{"handle":"forged"}).status,404)
        self.assertEqual(self.request("/api/github/link",{"handle":"forged"}).status,400)
        self.assertFalse(list(workspaces.saved(self.server.path)))

    def test_public_repo_and_local_tools_keep_origin_and_scope_checks(self):
        repo = dict(action="connect",name=fixture.NAME,scope="all")
        path = "/api/repositories"
        self.assertEqual(self.request(path,repo,"https://example.org").status,403)
        self.assertEqual(self.request(path,dict(repo,scope="mine")).status,400)
        with patch.object(monitor,"github",side_effect=[fixture.INFO,[],[],{"workflow_runs":[]}]):
            self.assertEqual(self.request(path,repo).status,200)
        self.assertEqual(self.request(path,dict(repo,action="watch")).status,200)
        with patch("ci_inbox.discovery.discover",return_value=([],[])):
            self.assertEqual(self.request("/api/repair",dict(repo,action="discover")).status,200)
        self.assertEqual(self.request("/api/repair",dict(repo,action="discover"),"http://bad").status,403)

    def test_dashboard_assets_are_available_offline(self):
        for path in ("/instrument-sans.woff2", "/space-grotesk.woff2", "/jetbrains-mono.woff2"):
            response = self.request(path)
            self.assertEqual(response.status, 200)
            self.assertEqual(response.read()[:4], b"wOF2")
        for path in ("/icon.svg", "/select.svg", "/symbols.svg"):
            root = ElementTree.fromstring(self.request(path).read())
            self.assertEqual(root.tag, "{http://www.w3.org/2000/svg}svg")
        symbols = {child.attrib["id"] for child in root}
        for route in ("/overview", "/inbox"):
            page = self.request(route).read().decode()
            required = set(re.findall(r'data-(?:symbol|icon)="([^"]+)"', page))
            self.assertTrue(required)
            self.assertFalse(required - symbols)

    def test_only_verified_handle_persists_and_disconnect_resets_personal_scope(self):
        clerk = self.auth()
        self.assertNotIn(b"clerk.js",self.request("/overview").read())
        self.assertIn(b"clerk.js",self.request("/login").read())
        self.assertEqual(self.request("/api/github/link",{}).status,401)
        self.assertEqual(self.request("/api/github/link",{},headers=self.token()).status,409)
        clerk.github_account = lambda subject,minute: "verified"
        self.assertEqual(self.request("/api/github/link",{"handle":"forged"},headers=self.token()).status,200)
        self.assertEqual(json.load(self.request("/api/workspace"))["handle"],"verified")
        with patch.object(monitor,"github",side_effect=[fixture.INFO,[],[],{"workflow_runs":[]}]):
            repo = dict(action="connect",name=fixture.NAME,scope="mine")
            self.assertEqual(self.request("/api/repositories",repo).status,200)
        with patch.object(monitor,"public_repositories",return_value=[]) as picker:
            self.assertEqual(self.request("/api/github/repositories").status,200)
            picker.assert_called_once_with("verified")
        self.assertFalse(list(workspaces.saved(self.server.path)))
        self.assertEqual(self.request("/api/github/unlink",{}).status,200)
        view = json.load(self.request("/api/workspace"))
        self.assertEqual(view["handle"],"")
        self.assertEqual(view["repositories"][0]["scope"],"all")
