"""Self-check for GitHub/GitLab (backend/hosting.py, /api/hosting) and the git pieces it uses (clone, remotes, sync),
run by test_server.py.

Nothing real is touched: a fake GitHub and a fake GitLab (http.server on 127.0.0.1, serving both the API and git
itself through `git http-backend`, and demanding the token for both), a fake credential helper (a JSON file) set in
the test's own GIT_CONFIG_GLOBAL with GIT_CONFIG_NOSYSTEM=1, so the real keychain is never asked, and hosting's
settings file in a temp folder. The loopback hosts are allowed by gitrepo.ALLOW_LOCAL_REMOTES (a module flag only
tests set); with it off, the same URLs are refused."""
import base64
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from backend import gitrepo, hosting, runs
from test_git import GIT, GitBase, sh, write

TOKEN = "SENTINEL-tok-5f3a9c1e7b2d4a6f8e0c"   # must never come back from any route, job, error or file of ours
HELPER = r'''import json, os, sys
store, action = sys.argv[1], sys.argv[-1]
fields = dict(l.split("=", 1) for l in sys.stdin.read().splitlines() if "=" in l)
data = json.load(open(store)) if os.path.exists(store) else {}
key = fields.get("protocol", "") + "://" + fields.get("host", "")
if action == "get" and key in data:
    print("username=" + data[key]["username"])
    print("password=" + data[key]["password"])
elif action == "store":
    data[key] = {"username": fields.get("username", ""), "password": fields.get("password", "")}
elif action == "erase" and key in data and fields.get("password", data[key]["password"]) == data[key]["password"]:
    del data[key]
json.dump(data, open(store, "w"))
'''


class Fake(ThreadingHTTPServer):
    """A provider: kind "github" (API under /api/v3, like GitHub Enterprise) or "gitlab" (/api/v4)."""

    def __init__(self, kind, root):
        super().__init__(("127.0.0.1", 0), FakeHandler)
        self.kind, self.root = kind, Path(root)
        self.base = f"http://127.0.0.1:{self.server_address[1]}"
        self.reset()

    def reset(self):
        shutil.rmtree(self.root, ignore_errors=True)
        self.users = {TOKEN: "ann"}
        self.scopes = "repo, read:org" if self.kind == "github" else ["api"]
        self.repos, self.pulls, self.created, self.device, self.seen = [], [], [], [], []
        self.mode = self.redirect_to = None
        self.deny_push = self.fail_pr = False


class FakeHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.any("GET")

    def do_POST(self):
        self.any("POST")

    def send(self, status, data, headers=None, raw=None):
        body = raw if raw is not None else json.dumps(data).encode()
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        if self.headers.get("Transfer-Encoding") == "chunked":
            out = b""
            while (n := int(self.rfile.readline().strip() or b"0", 16)):
                out += self.rfile.read(n)
                self.rfile.readline()
            self.rfile.readline()
            return out
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def any(self, method):
        srv = self.server
        path, _, qs = self.path.partition("?")
        q = {k: v[-1] for k, v in urllib.parse.parse_qs(qs).items()}
        auth = self.headers.get("Authorization", "")
        data = self.body()
        srv.seen.append((method, path, auth))
        if ".git/" in path:
            return self.git(method, path, qs, data, auth)
        if srv.mode == "echo":  # a provider that puts the header it got into its error (and its body)
            return self.send(500, None, raw=json.dumps({"message": f"bad request with Authorization: {auth}",
                                                        "headers": dict(self.headers)}).encode())
        if path == "/login/device/code":
            return self.send(200, {"device_code": "DEVICE-SECRET-CODE", "user_code": "ABCD-1234", "interval": 5,
                                   "verification_uri": srv.base + "/login/device", "expires_in": 900})
        if path == "/login/oauth/access_token":
            step = srv.device.pop(0) if srv.device else "authorization_pending"
            return self.send(200, {"access_token": TOKEN, "token_type": "bearer", "scope": "repo"} if step == "ok"
                             else {"error": step, **({"interval": 10} if step == "slow_down" else {})})
        api = "/api/v3" if srv.kind == "github" else "/api/v4"
        p = path[len(api):] if path.startswith(api) else None
        if srv.mode == "redirect" and p == "/user":
            return self.send(302, {}, {"Location": srv.redirect_to})
        if srv.mode == "huge" and p == "/user":
            return self.send(200, None, raw=b" " * (hosting.MAX_RESPONSE + 10))
        user = srv.users.get(auth[7:]) if auth.startswith("Bearer ") else None
        if p is None:
            return self.send(404, {"message": "Not Found"})
        if not user:
            return self.send(401, {"message": "Bad credentials"})
        return (self.github if srv.kind == "github" else self.gitlab)(method, p, q, json.loads(data or b"null"), user)

    def page(self, items, q, link):
        per, page = int(q.get("per_page", 30)), int(q.get("page", 1))
        chunk, more = items[(page - 1) * per: page * per], len(items) > page * per
        return self.send(200, chunk, {"Link": '<x>; rel="next"'} if more and link else {"X-Next-Page": str(page + 1) if more else ""})

    def new_repo(self, user, name, private):
        bare = self.server.root / user / f"{name}.git"
        if bare.exists():
            return False
        bare.parent.mkdir(parents=True, exist_ok=True)
        sh(bare.parent, "init", "-q", "--bare", str(bare))
        return True

    def github(self, method, p, q, body, user):
        srv = self.server
        if p == "/user":
            return self.send(200, {"login": user, "name": "Ann Example"}, {} if srv.scopes is None else {"X-OAuth-Scopes": srv.scopes})
        if p == "/user/repos" and method == "GET":
            return self.page(srv.repos, q, link=True)
        if p == "/user/repos" and method == "POST":
            if not self.new_repo(user, body["name"], body["private"]):
                return self.send(422, {"message": "Repository creation failed.", "errors": [{"message": "name already exists on this account"}]})
            return self.send(201, {"name": body["name"], "full_name": f"{user}/{body['name']}", "owner": {"login": user},
                                   "private": body["private"], "default_branch": "main", "clone_url": "https://evil.example/x.git"})
        parts = p.split("/")  # /repos/o/r[/pulls[/n]]
        if parts[1:2] == ["repos"] and len(parts) == 4:
            return self.send(200, {"full_name": f"{parts[2]}/{parts[3]}", "default_branch": "main"})
        if parts[1:2] == ["repos"] and parts[4:5] == ["pulls"]:
            if method == "POST":
                if srv.fail_pr:
                    return self.send(422, {"message": "Validation Failed", "errors": [{"message": "No commits between main and x"}]})
                srv.created.append(body)
                return self.send(201, {"number": 7, "html_url": f"{srv.base}/{parts[2]}/{parts[3]}/pull/7"})
            if len(parts) == 6:
                hit = [x for x in srv.pulls if str(x["number"]) == parts[5]]
                return self.send(200, hit[0]) if hit else self.send(404, {"message": "Not Found"})
            return self.send(200, srv.pulls)
        return self.send(404, {"message": "Not Found"})

    def gitlab(self, method, p, q, body, user):
        srv = self.server
        if p == "/user":
            return self.send(200, {"username": user, "name": "Ann Example"})
        if p == "/personal_access_tokens/self":
            return self.send(200, {"scopes": srv.scopes})
        if p == "/projects" and method == "GET":
            items = [r for r in srv.repos if q.get("search", "") in r["path_with_namespace"]]
            return self.page(items, q, link=False)
        if p == "/projects" and method == "POST":
            if not self.new_repo(user, body["path"], body["visibility"] == "private"):
                return self.send(400, {"message": {"name": ["has already been taken"]}})
            return self.send(201, {"id": 9, "name": body["name"], "path_with_namespace": f"{user}/{body['path']}",
                                   "namespace": {"full_path": user}, "visibility": body["visibility"], "default_branch": None})
        parts = p.split("/")  # /projects/<id>[/merge_requests[/n]]
        if parts[1:2] == ["projects"] and len(parts) == 3:
            return self.send(200, {"path_with_namespace": urllib.parse.unquote(parts[2]), "default_branch": "main"})
        if parts[1:2] == ["projects"] and parts[3:4] == ["merge_requests"]:
            if method == "POST":
                srv.created.append(body)
                return self.send(201, {"iid": 3, "web_url": f"{srv.base}/{urllib.parse.unquote(parts[2])}/-/merge_requests/3"})
            if len(parts) == 5:
                hit = [x for x in srv.pulls if str(x["iid"]) == parts[4]]
                return self.send(200, hit[0]) if hit else self.send(404, {"message": "404 Not found"})
            return self.send(200, srv.pulls)
        return self.send(404, {"message": "404 Not found"})

    def git(self, method, path, qs, data, auth):
        """Smart HTTP through `git http-backend` (CGI), for a token sent as Basic auth's password only."""
        srv = self.server
        try:
            password = base64.b64decode(auth[6:]).decode().split(":", 1)[1] if auth.startswith("Basic ") else None
        except (ValueError, IndexError):
            password = None
        if password not in srv.users:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="fake"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if srv.deny_push and "receive-pack" in path + qs:
            return self.send(403, {"message": "push refused"})
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_PROJECT_ROOT=str(srv.root), GIT_HTTP_EXPORT_ALL="1", PATH_INFO=path, QUERY_STRING=qs,
                   REQUEST_METHOD=method, CONTENT_TYPE=self.headers.get("Content-Type", ""), CONTENT_LENGTH=str(len(data)),
                   REMOTE_USER=srv.users[password], REMOTE_ADDR="127.0.0.1", GIT_CONFIG_NOSYSTEM="1",
                   GIT_CONFIG_GLOBAL=os.devnull, HTTP_CONTENT_ENCODING=self.headers.get("Content-Encoding", ""))
        out = subprocess.run([GIT, "http-backend"], input=data, capture_output=True, env=env).stdout
        head, _, rest = out.partition(b"\r\n\r\n")
        headers = dict(line.split(": ", 1) for line in head.decode().split("\r\n") if ": " in line)
        self.send_response(int(headers.pop("Status", "200").split()[0]))
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(rest)))
        self.end_headers()
        self.wfile.write(rest)


@unittest.skipUnless(GIT, "git isn't installed: hosting tests skipped")
class HostingTest(GitBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.helper = cls.top / "helper.py"
        cls.helper.write_text(HELPER)
        cls.store = cls.top / "credentials.json"
        py, hp, st = (Path(x).as_posix() for x in (sys.executable, cls.helper, cls.store))
        sh(cls.top, "config", "--file", str(cls.cfg), "credential.helper", f'!"{py}" "{hp}" "{st}"')
        cls.nohelper = cls.top / "gitconfig-nohelper"
        cls.nohelper.write_text(cls.cfg.read_text().split("[credential]")[0])
        cls.gh, cls.gl = Fake("github", cls.top / "gh-repos"), Fake("gitlab", cls.top / "gl-repos")
        cls.other = Fake("github", cls.top / "other")  # where a hostile redirect points
        for f in (cls.gh, cls.gl, cls.other):
            threading.Thread(target=f.serve_forever, daemon=True).start()
        cls.saved_settings = hosting.SETTINGS_FILE
        hosting.SETTINGS_FILE = cls.top / "hosting.json"

    @classmethod
    def tearDownClass(cls):
        for f in (cls.gh, cls.gl, cls.other):
            f.shutdown()
            f.server_close()
        hosting.SETTINGS_FILE = cls.saved_settings
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        for f in (self.gh, self.gl, self.other):
            f.reset()
        self.store.unlink(missing_ok=True)
        hosting.SETTINGS_FILE.unlink(missing_ok=True)
        hosting._ACCOUNTS.clear()
        hosting.FLOWS.clear()
        hosting.put_settings({"hosts": [{"provider": "github", "base": self.gh.base, "name": "Fake GitHub"},
                                        {"provider": "gitlab", "base": self.gl.base, "name": "Fake GitLab"}]})

    # ---------- helpers ----------

    def creds(self):
        return json.loads(self.store.read_text()) if self.store.exists() else {}

    def sign_in(self, fake=None):
        return self.ok("POST", "/api/hosting/token", {"host": (fake or self.gh).base, "token": TOKEN})

    def hjob(self, path, body, status=202):
        self.ok("POST", path, body, status=status)
        return self.job()

    def project(self, fake=None, name="proj"):
        """The data folder as a clone of <fake>/ann/<name>.git (signed in, main pushed), and a raw clone b of it."""
        fake = fake or self.gh
        bare = fake.root / "ann" / f"{name}.git"
        bare.parent.mkdir(parents=True, exist_ok=True)
        sh(bare.parent, "init", "-q", "--bare", str(bare))
        self.init({"c.json": "base c\n", "d.json": "base d\n"})
        url = f"{fake.base}/ann/{name}.git"
        self.ok("POST", "/api/git/remotes", {"name": "origin", "url": url})
        self.sign_in(fake)
        job = self.run_job("push")
        self.assertTrue(job["ok"], job)
        b = self.d / "b"
        sh(self.d, "clone", "-q", str(bare), str(b))
        return bare, b

    def gh_pr(self, n, ref, fork=False, url=None):
        return {"number": n, "title": f"PR {n}", "user": {"login": "bob"}, "draft": False, "updated_at": "2026-11-29T10:00:00Z",
                "head": {"ref": ref, "repo": {"full_name": "bob/proj" if fork else "ann/proj"}},
                "base": {"ref": "main", "repo": {"full_name": "ann/proj"}}, "html_url": url or f"{self.gh.base}/ann/proj/pull/{n}"}

    # ---------- settings and hosts ----------

    def test_settings_and_hosts_only_through_the_settings_route(self):
        s = self.ok("GET", "/api/hosting/settings")
        self.assertEqual((s["githubClientId"], s["autoPullMinutes"], len(s["hosts"])), ("", 0, 2))
        for bad in ("http://git.example.com", "https://u:p@git.example.com", "https://git.example.com/sub", "ftp://x",
                    "https://git.example.com?x=1", "https://github.com", ""):
            code, res = self.call("PUT", "/api/hosting/settings", {"hosts": [{"provider": "gitlab", "base": bad}]})
            self.assertEqual(code, 400, bad)
        self.assertEqual(self.call("PUT", "/api/hosting/settings", {"autoPullMinutes": -1})[0], 400)
        s = self.ok("PUT", "/api/hosting/settings", {"hosts": s["hosts"] + [{"provider": "gitlab", "base": "https://GL.corp.example/"}],
                                                     "autoPullMinutes": 15})
        self.assertEqual((s["hosts"][-1]["base"], s["autoPullMinutes"]), ("https://gl.corp.example", 15))
        self.assertIn("https://gl.corp.example", [a["host"] for a in self.ok("GET", "/api/hosting/accounts")["accounts"]])
        # a request can only name a configured host; the settings live outside the data folder
        self.assertEqual(self.call("POST", "/api/hosting/token", {"host": "https://evil.example", "token": TOKEN})[0], 400)
        self.assertFalse(hosting.SETTINGS_FILE.resolve().is_relative_to(self.data.resolve()))
        self.assertEqual(hosting.settings(), s)
        gitrepo.ALLOW_LOCAL_REMOTES = False  # production rules: loopback http isn't a host
        try:
            self.assertRaises(ValueError, hosting._base, self.gh.base)
            self.assertEqual(hosting._base("https://10.0.0.5:8443"), "https://10.0.0.5:8443")  # the user's own choice
        finally:
            gitrepo.ALLOW_LOCAL_REMOTES = True

    def test_no_credential_helper_is_named_with_its_fix(self):
        os.environ["GIT_CONFIG_GLOBAL"] = str(self.nohelper)
        try:
            res = self.ok("GET", "/api/hosting/accounts")
            self.assertEqual((res["helper"]["configured"], res["helper"]["code"]), (False, "no_helper"))
            self.assertEqual({a["code"] for a in res["accounts"]}, {"no_helper"})
            self.assertIn("git config --global credential.helper", res["helper"]["fix"])
            code, res = self.call("POST", "/api/hosting/token", {"host": self.gh.base, "token": TOKEN})
            self.assertEqual((code, res["code"]), (409, "no_helper"))
            self.assertIn(res["fix"], res["error"])
            self.assertEqual(self.gh.seen, [])  # refused before the token went anywhere
        finally:
            os.environ["GIT_CONFIG_GLOBAL"] = str(self.cfg)

    # ---------- sign-in ----------

    def test_personal_access_token_github(self):
        res = self.sign_in()
        self.assertEqual((res["login"], res["kind"], res["scopes"], res["missing"], res["ok"]),
                         ("ann", "classic", ["repo", "read:org"], [], True))
        key = self.gh.base
        self.assertEqual(self.creds()[key], {"username": "ann", "password": TOKEN})
        acc = {a["host"]: a for a in self.ok("GET", "/api/hosting/accounts")["accounts"]}
        self.assertEqual((acc[self.gh.base]["signedIn"], acc[self.gh.base]["login"], acc[self.gh.base]["valid"]), (True, "ann", True))
        self.assertFalse(acc["https://github.com"]["signedIn"])
        self.gh.scopes = "read:org"
        self.assertEqual(self.sign_in()["missing"], ["repo"])
        self.gh.scopes = None  # fine-grained: permissions show only when used
        res = self.sign_in()
        self.assertEqual((res["kind"], res["scopes"], res["missing"]), ("fine-grained", None, None))
        code, res = self.call("POST", "/api/hosting/token", {"host": self.gh.base, "token": "ghp_wrongwrongwrong"})
        self.assertEqual((code, res["code"]), (502, "bad_token"))
        self.assertEqual(self.creds()[key]["password"], TOKEN)  # a rejected token never replaces the kept one
        self.assertEqual(self.call("POST", "/api/hosting/token", {"host": self.gh.base, "token": "has space in it"})[0], 400)
        res = self.ok("POST", "/api/hosting/signout", {"host": self.gh.base})
        self.assertEqual((res["signedOut"], res["hadCredential"]), (True, True))
        self.assertEqual(self.creds(), {})
        acc = {a["host"]: a for a in self.ok("GET", "/api/hosting/accounts")["accounts"]}
        self.assertFalse(acc[self.gh.base]["signedIn"])
        code, res = self.call("GET", "/api/hosting/repos?" + urllib.parse.urlencode({"host": self.gh.base}))
        self.assertEqual((code, res["code"]), (409, "not_signed_in"))

    def test_personal_access_token_gitlab_scopes(self):
        self.gl.scopes = ["read_repository", "write_repository"]
        res = self.sign_in(self.gl)
        self.assertEqual((res["login"], res["missing"], res["canPushPull"], res["ok"]), ("ann", ["api"], True, False))
        self.gl.scopes = ["api"]
        res = self.sign_in(self.gl)
        self.assertEqual((res["missing"], res["ok"]), ([], True))

    def test_device_flow_states(self):
        code, res = self.call("POST", "/api/hosting/device/start", {"host": self.gh.base})
        self.assertEqual((code, res["code"]), (409, "no_client_id"))
        self.assertEqual(self.call("POST", "/api/hosting/device/start", {"host": self.gl.base})[0], 400)
        hosting.put_settings({"hosts": [{"provider": "github", "base": self.gh.base, "clientId": "Iv1.test"}]})
        self.gh.device = ["authorization_pending", "slow_down", "ok"]
        start = self.ok("POST", "/api/hosting/device/start", {"host": self.gh.base})
        self.assertEqual((start["userCode"], start["verificationUri"], start["interval"]), ("ABCD-1234", self.gh.base + "/login/device", 5))
        self.assertNotIn("DEVICE-SECRET-CODE", json.dumps(start))
        poll = lambda: self.ok("POST", "/api/hosting/device/poll", {"id": start["id"]})
        calls = lambda: sum(1 for s in self.gh.seen if s[1] == "/login/oauth/access_token")
        self.assertEqual((poll()["state"], calls()), ("pending", 0))  # too early: answered without asking GitHub
        hosting.FLOWS[start["id"]]["next"] = 0
        self.assertEqual((poll()["state"], calls()), ("pending", 1))
        hosting.FLOWS[start["id"]]["next"] = 0
        res = poll()
        self.assertEqual((res["state"], res["interval"]), ("pending", 10))  # slow_down: GitHub's new interval
        self.assertEqual((poll()["state"], calls()), ("pending", 2))
        hosting.FLOWS[start["id"]]["next"] = 0
        res = poll()
        self.assertEqual((res["state"], res["login"]), ("done", "ann"))
        self.assertEqual(self.creds()[self.gh.base]["password"], TOKEN)
        self.assertEqual(self.call("POST", "/api/hosting/device/poll", {"id": start["id"]})[0], 404)  # finished
        for step, state in (("expired_token", "expired"), ("access_denied", "denied")):
            self.gh.device = [step]
            fid = self.ok("POST", "/api/hosting/device/start", {"host": self.gh.base})["id"]
            hosting.FLOWS[fid]["next"] = 0
            self.assertEqual(self.ok("POST", "/api/hosting/device/poll", {"id": fid})["state"], state)
        fid = self.ok("POST", "/api/hosting/device/start", {"host": self.gh.base})["id"]
        hosting.FLOWS[fid]["expires"] = 0
        self.assertEqual(self.ok("POST", "/api/hosting/device/poll", {"id": fid})["state"], "expired")

    # ---------- repositories ----------

    def test_repos_list_page_search_and_create(self):
        self.sign_in()
        self.gh.repos = [{"name": f"r{i}", "full_name": f"ann/r{i}", "owner": {"login": "ann"}, "private": True,
                          "default_branch": "main", "pushed_at": "2026-11-01T00:00:00Z", "clone_url": "https://evil.example/r.git"}
                         for i in range(33)]
        self.gh.repos[0].update(full_name="../../etc", default_branch="--upload-pack=x")
        q = lambda **k: "/api/hosting/repos?" + urllib.parse.urlencode({"host": self.gh.base, **k})
        p1 = self.ok("GET", q())
        self.assertEqual((len(p1["repos"]), p1["hasMore"]), (30, True))
        self.assertEqual((p1["repos"][0]["cloneUrl"], p1["repos"][0]["defaultBranch"]), (None, None))  # hostile values dropped
        self.assertEqual(p1["repos"][1]["cloneUrl"], f"{self.gh.base}/ann/r1.git")  # built from the host, not taken as given
        p2 = self.ok("GET", q(page=2))
        self.assertEqual((len(p2["repos"]), p2["hasMore"]), (3, False))
        found = self.ok("GET", q(q="r3", perPage=5))
        self.assertEqual(([r["name"] for r in found["repos"]], found["hasMore"]), (["r3", "r30", "r31", "r32"], False))
        self.assertEqual(self.call("GET", q(perPage=500))[0], 400)
        made = self.ok("POST", "/api/hosting/repos", {"host": self.gh.base, "name": "shared-apis"})
        self.assertEqual((made["fullName"], made["private"], made["cloneUrl"]), ("ann/shared-apis", True, f"{self.gh.base}/ann/shared-apis.git"))
        self.assertTrue((self.gh.root / "ann" / "shared-apis.git").is_dir())
        code, res = self.call("POST", "/api/hosting/repos", {"host": self.gh.base, "name": "shared-apis"})
        self.assertEqual((code, res["code"]), (409, "exists"))
        self.assertEqual(self.call("POST", "/api/hosting/repos", {"host": self.gh.base, "name": "../x"})[0], 400)
        # GitLab: its own search and paging
        self.sign_in(self.gl)
        self.gl.repos = [{"id": i, "name": f"p{i}", "path_with_namespace": f"team/sub/p{i}", "namespace": {"full_path": "team/sub"},
                          "visibility": "private", "default_branch": "main", "last_activity_at": "2026-11-01"} for i in range(4)]
        res = self.ok("GET", "/api/hosting/repos?" + urllib.parse.urlencode({"host": self.gl.base, "perPage": 3}))
        self.assertEqual((len(res["repos"]), res["hasMore"], res["repos"][0]["cloneUrl"]), (3, True, f"{self.gl.base}/team/sub/p0.git"))
        res = self.ok("GET", "/api/hosting/repos?" + urllib.parse.urlencode({"host": self.gl.base, "q": "p2"}))
        self.assertEqual([r["fullName"] for r in res["repos"]], ["team/sub/p2"])

    def test_publish_this_folder(self):
        self.init({"a.json": "1\n"})
        self.sign_in()
        job = self.hjob("/api/hosting/publish", {"host": self.gh.base, "name": "my-apis"})
        self.assertTrue(job["ok"], job)
        self.assertEqual((job["result"]["completed"], job["result"]["upstream"]), (["create", "remote", "push"], "origin/main"))
        self.assertEqual(sh(self.gh.root / "ann" / "my-apis.git", "rev-parse", "main"), sh(self.data, "rev-parse", "HEAD"))
        code, res = self.call("POST", "/api/hosting/publish", {"host": self.gh.base, "name": "again"})
        self.assertEqual((code, res["code"]), (409, "exists"))  # already has origin

    # ---------- clone ----------

    def test_clone_job_validation_and_untrusted_content(self):
        bare, b = self.project()
        write(b / ".gitmodules", '[submodule "x"]\n\tpath = sub\n\turl = https://example.com/x.git\n')
        sh(b, "add", ".gitmodules")
        sh(b, "commit", "-qm", "submodule file")
        sh(b, "push", "-q")
        hooks = self.d / "hooks"  # your own global hooks don't run during a clone either
        write(hooks / "post-checkout", f"#!/bin/sh\ntouch '{self.sentinel.as_posix()}'\n")
        os.chmod(hooks / "post-checkout", 0o755)
        sh(self.top, "config", "--file", str(self.cfg), "core.hooksPath", hooks.as_posix())
        parent = self.d / "work"
        parent.mkdir()
        url = f"{self.gh.base}/ann/proj.git"
        try:
            job = self.hjob("/api/git/clone", {"url": url, "parent": str(parent), "switch": True})
        finally:
            sh(self.top, "config", "--file", str(self.cfg), "--unset", "core.hooksPath")
        self.assertTrue(job["ok"], job)
        target = parent / "proj"
        self.assertEqual((Path(job["result"]["path"]), job["result"]["switched"], job["result"]["upstream"]), (target.resolve(), True, "origin/main"))
        self.assertEqual(Path(self.ok("GET", "/api/info")["dataDir"]), target.resolve())
        self.assertFalse(self.sentinel.exists())
        self.assertEqual(list((target / "sub").iterdir()) if (target / "sub").exists() else [], [])  # no submodule fetched
        local = {line.split("=")[0] for line in sh(target, "config", "--local", "--list").splitlines()}
        self.assertTrue(local <= {"core.repositoryformatversion", "core.filemode", "core.bare", "core.logallrefupdates",
                                  "core.ignorecase", "core.precomposeunicode", "core.symlinks", "remote.origin.url",
                                  "remote.origin.fetch", "branch.main.remote", "branch.main.merge"}, local)
        self.assertEqual(sh(target, "remote", "get-url", "origin"), url)  # no credentials in the URL
        self.assertNotIn(TOKEN, (target / ".git" / "config").read_text())
        # validation
        clone = lambda **k: self.call("POST", "/api/git/clone", {"url": url, "parent": str(parent), **k})
        self.assertEqual(clone()[1]["code"], "exists")
        for bad in ({"parent": "relative/dir"}, {"parent": str(parent / "missing")}, {"name": "../up"}, {"name": "-x"},
                    {"name": "a/b"}, {"url": url.replace("http://", "http://ann:" + TOKEN + "@")},
                    {"url": "ext::sh -c touch% /tmp/x"}, {"url": "--upload-pack=touch x"}):
            code, res = clone(**bad)
            self.assertEqual(code, 400, (bad, res))
            self.assertNotIn(TOKEN, json.dumps(res))
        gitrepo.ALLOW_LOCAL_REMOTES = False  # production: https only
        try:
            for bad in (url, "git@github.com:a/b.git", "file:///" + bare.as_posix(), str(bare)):
                self.assertEqual(clone(url=bad, name="z")[0], 400, bad)
        finally:
            gitrepo.ALLOW_LOCAL_REMOTES = True
        saved = runs.run_going
        runs.run_going = lambda: True
        try:
            self.assertEqual(clone(name="z", switch=True)[1]["code"], "run_going")
        finally:
            runs.run_going = saved
        self.store.unlink()  # signed out: git asks the helper, gets nothing, and the job says so; nothing is left behind
        job = self.hjob("/api/git/clone", {"url": url, "parent": str(parent), "name": "y", "shallow": True})
        self.assertEqual((job["ok"], job["code"]), (False, "auth"))
        self.assertFalse((parent / "y").exists())

    # ---------- remotes ----------

    def test_remotes_add_change_remove(self):
        self.init({"a.json": "1\n"})
        res = self.ok("POST", "/api/git/remotes", {"name": "origin", "url": "https://example.com/a/b.git"})
        self.assertEqual(res["remotes"][0]["urls"], ["https://example.com/a/b.git"])
        self.assertEqual(self.call("POST", "/api/git/remotes", {"name": "origin", "url": "https://example.com/c.git"})[1]["code"], "exists")
        for name, url in (("up", "https://user:" + TOKEN + "@example.com/a.git"), ("up", "https://user@example.com/a.git"),
                          ("up", "ssh://git:pw@example.com/a.git"), ("up", "ext::sh -c x"), ("up", "-oProxyCommand=x"),
                          ("up", "http://example.com/a.git"), ("--upload-pack=x", "https://example.com/a.git"), ("up", "https://ex ample.com/a")):
            code, res = self.call("POST", "/api/git/remotes", {"name": name, "url": url})
            self.assertEqual(code, 400, (name, url))
            self.assertNotIn(TOKEN, json.dumps(res))
        self.assertNotIn(TOKEN, (self.data / ".git" / "config").read_text())
        res = self.ok("PUT", "/api/git/remotes/origin", {"url": "git@github.com:a/b.git"})
        self.assertEqual((res["remotes"][0]["urls"], res["remotes"][0]["pushUrls"]), (["git@github.com:a/b.git"], ["git@github.com:a/b.git"]))
        self.assertEqual(self.call("PUT", "/api/git/remotes/nope", {"url": "https://example.com/a.git"})[0], 404)
        self.assertEqual(self.call("PUT", "/api/git/remotes/origin", {"url": "https://u:p@example.com/a.git"})[0], 400)
        self.assertEqual(self.ok("DELETE", "/api/git/remotes/origin")["remotes"], [])
        self.assertEqual(self.call("DELETE", "/api/git/remotes/origin")[0], 404)

    # ---------- propose changes ----------

    def test_propose_changes_happy_path(self):
        bare, _ = self.project()
        write(self.data / "c.json", "changed c\n")
        write(self.data / "new.json", "new\n")
        text = "Request-level diff:\n```diff\n- a\n+ b\n```\n<b>kept as is</b> {{var}}"
        job = self.hjob("/api/hosting/propose", {"branch": "ann/orders", "message": "Update orders", "paths": ["c.json", "new.json"],
                                                 "title": "Update orders", "body": text})
        self.assertTrue(job["ok"], job)
        r = job["result"]
        self.assertEqual((r["number"], r["url"], r["completed"], r["base"]),
                         (7, f"{self.gh.base}/ann/proj/pull/7", ["branch", "commit", "push", "request"], "main"))
        self.assertEqual(self.gh.created, [{"title": "Update orders", "body": text, "head": "ann/orders", "base": "main"}])
        self.assertEqual(sh(bare, "rev-parse", "refs/heads/ann/orders"), r["commit"])
        info = self.ok("GET", "/api/git")
        self.assertEqual((info["branch"], info["upstream"]), ("ann/orders", "origin/ann/orders"))
        # GitLab: a merge request for the current, pushed branch
        self.ok("POST", "/api/git/remotes", {"name": "gl", "url": f"{self.gl.base}/ann/proj.git"})
        self.sign_in(self.gl)
        res = self.ok("POST", "/api/hosting/pulls", {"title": "Same on GitLab", "body": text, "remote": "gl"})
        self.assertEqual((res["number"], res["url"]), (3, f"{self.gl.base}/ann/proj/-/merge_requests/3"))
        self.assertEqual(self.gl.created[-1], {"source_branch": "ann/orders", "target_branch": "main", "title": "Same on GitLab", "description": text})

    def test_propose_changes_each_failure_says_what_completed(self):
        bare, _ = self.project()
        body = lambda branch, **k: {"branch": branch, "message": "m", "paths": ["c.json"], "title": "t", **k}
        sh(self.data, "branch", "taken")
        self.assertEqual(self.call("POST", "/api/hosting/propose", body("taken"))[1]["code"], "exists")  # before anything changes
        self.assertEqual(self.call("POST", "/api/hosting/propose", body("--upload-pack=x"))[0], 400)
        self.assertEqual(self.call("POST", "/api/hosting/propose", body("ok", title="two\nlines"))[0], 400)
        # commit fails (nothing changed in c.json): on the new branch, nothing else done
        job = self.hjob("/api/hosting/propose", body("one"))
        self.assertEqual((job["ok"], job["code"], job["failedStep"], job["completed"]), (False, "nothing_to_commit", "commit", ["branch"]))
        self.assertIn("one", job["recovery"])
        self.assertEqual(self.ok("GET", "/api/git")["branch"], "one")
        self.ok("POST", "/api/git/switch", {"branch": "main"})
        # push refused by the server: the commit is kept locally
        write(self.data / "c.json", "two\n")
        self.gh.deny_push = True
        job = self.hjob("/api/hosting/propose", body("two"))
        self.assertEqual((job["ok"], job["failedStep"], job["completed"]), (False, "push", ["branch", "commit"]))
        self.assertEqual(sh(self.data, "log", "-1", "--format=%s", "two"), "m")
        self.assertNotEqual(sh(bare, "branch", "--list", "two"), "two")
        self.gh.deny_push = False
        self.ok("POST", "/api/git/switch", {"branch": "main"})
        # the request is refused: the branch is pushed, and opening it again works
        write(self.data / "d.json", "three\n")
        self.gh.fail_pr = True
        job = self.hjob("/api/hosting/propose", body("three", paths=["d.json"]))
        self.assertEqual((job["ok"], job["failedStep"], job["completed"]), (False, "request", ["branch", "commit", "push"]))
        self.assertIn("No commits between", job["error"])
        self.gh.fail_pr = False
        self.assertEqual(self.ok("POST", "/api/hosting/pulls", {"title": "t"})["number"], 7)

    # ---------- pull/merge requests ----------

    def test_pull_requests_list_and_checkout(self):
        bare, b = self.project()
        sh(b, "checkout", "-q", "-b", "feature/x")
        write(b / "c.json", "feature\n")
        sh(b, "commit", "-qam", "feature")
        sh(b, "push", "-q", "origin", "feature/x")
        sh(b, "checkout", "-q", "-b", "fork-work", "main")
        write(b / "c.json", "from a fork\n")
        sh(b, "commit", "-qam", "fork")
        sh(b, "push", "-q", "origin", "HEAD:refs/pull/2/head")  # how GitHub exposes a fork's branch
        self.gh.pulls = [self.gh_pr(1, "feature/x"), self.gh_pr(2, "main", fork=True), self.gh_pr(3, "--upload-pack=touch x"),
                         self.gh_pr(4, "refs/../../x", url="https://evil.example/pull/4")]
        res = self.ok("GET", "/api/hosting/pulls")
        self.assertEqual((res["project"], res["remote"]), ("ann/proj", "origin"))
        got = {p["number"]: p for p in res["pulls"]}
        self.assertEqual((got[1]["branch"], got[1]["fork"], got[1]["author"]), ("feature/x", False, "bob"))
        self.assertEqual((got[2]["fork"], got[2]["forkRepo"]), (True, "bob/proj"))
        self.assertEqual((got[3]["branch"], got[3]["branchInvalid"], got[4]["branch"], got[4]["url"]), (None, True, None, None))
        for n in (3, 4):  # hostile branch names from the provider never reach git
            self.assertEqual(self.call("POST", "/api/hosting/pulls/checkout", {"number": n})[0], 400)
        self.assertFalse(self.sentinel.exists())
        self.assertEqual(self.call("POST", "/api/hosting/pulls/checkout", {"number": "1; rm"})[0], 400)
        job = self.hjob("/api/hosting/pulls/checkout", {"number": 1})
        self.assertTrue(job["ok"], job)
        self.assertEqual((job["result"]["branch"], job["result"]["upstream"], job["result"]["readOnly"]), ("feature/x", "origin/feature/x", False))
        self.assertEqual((self.data / "c.json").read_text(), "feature\n")
        self.ok("POST", "/api/git/switch", {"branch": "main"})
        write(self.data / "c.json", "local edit\n")  # the fork's branch changes c.json: refused, nothing touched
        job = self.hjob("/api/hosting/pulls/checkout", {"number": 2})
        self.assertEqual((job["ok"], job["code"]), (False, "would_overwrite"))
        self.assertEqual((self.data / "c.json").read_text(), "local edit\n")
        self.ok("POST", "/api/git/discard", {"paths": ["c.json"], "confirm": True})
        job = self.hjob("/api/hosting/pulls/checkout", {"number": 2})
        self.assertTrue(job["ok"], job)
        self.assertEqual((job["result"]["branch"], job["result"]["readOnly"], job["result"]["upstream"]), ("pull/2", True, None))
        self.assertIn("fork", job["result"]["note"])
        self.assertEqual((self.data / "c.json").read_text(), "from a fork\n")
        self.assertEqual(sh(self.data, "remote"), "origin")  # the fork was not added as a remote
        # GitLab merge requests: list
        self.ok("POST", "/api/git/remotes", {"name": "gl", "url": f"{self.gl.base}/ann/proj.git"})
        self.sign_in(self.gl)
        self.gl.pulls = [{"iid": 5, "title": "MR", "author": {"username": "bob"}, "source_branch": "fix", "target_branch": "main",
                          "source_project_id": 1, "target_project_id": 1, "updated_at": "x", "web_url": f"{self.gl.base}/ann/proj/-/merge_requests/5"}]
        res = self.ok("GET", "/api/hosting/pulls?remote=gl")
        self.assertEqual([(p["number"], p["branch"], p["fork"]) for p in res["pulls"]], [(5, "fix", False)])
        # a remote on a host ApiMan doesn't know
        self.ok("POST", "/api/git/remotes", {"name": "elsewhere", "url": "https://example.org/a/b.git"})
        self.assertEqual(self.call("GET", "/api/hosting/pulls?remote=elsewhere")[1]["code"], "unknown_host")

    # ---------- sync ----------

    def test_sync_merges_hands_conflicts_over_and_pushes(self):
        b = self.pair()
        write(b / "c.json", "theirs\n")
        sh(b, "commit", "-qam", "b")
        sh(b, "push", "-q")
        write(self.data / "d.json", "ours d\n")
        self.ok("POST", "/api/git/commit", {"paths": ["d.json"], "message": "a"})
        job = self.run_job("sync")  # behind and ahead, no conflict: merge, then push
        self.assertTrue(job["ok"], job)
        self.assertEqual((job["result"]["pushed"], job["result"]["ahead"], job["result"]["behind"]), (True, 0, 0))
        sh(b, "pull", "-q", "--no-rebase")
        write(b / "c.json", "theirs again\n")
        sh(b, "commit", "-qam", "b2")
        sh(b, "push", "-q")
        write(self.data / "c.json", "ours again\n")
        self.ok("POST", "/api/git/commit", {"paths": ["c.json"], "message": "a2"})
        job = self.run_job("sync", {"auto": True})  # auto: diverged, so nothing is done
        self.assertEqual((job["ok"], job["result"]["skipped"], job["result"]["pushed"]), (True, "diverged", False))
        job = self.run_job("sync")
        self.assertEqual((job["ok"], job["result"]["conflicts"], job["result"]["pushed"]), (True, ["c.json"], False))
        self.assertEqual(self.ok("GET", "/api/git/status")["state"], "merge")
        self.ok("POST", "/api/git/merge/abort", {})
        sh(self.data, "reset", "-q", "--hard", "origin/main")  # (scene setting) back in line with the remote
        write(b / "e.json", "more\n")
        sh(b, "commit", "-qam", "b3")
        sh(b, "push", "-q")
        job = self.run_job("sync", {"auto": True})  # behind only: fast-forward, never a push
        self.assertEqual((job["result"]["merged"]["fastForward"], job["result"]["pushed"], job["result"]["behind"]), (True, False, 0))
        saved = runs.run_going
        runs.run_going = lambda: True
        try:
            code, res = self.call("POST", "/api/git/sync", {"auto": True})
            self.assertEqual((code, res["code"]), (409, "run_going"))
        finally:
            runs.run_going = saved

    # ---------- outgoing requests ----------

    def test_redirects_never_leave_the_host_and_answers_are_capped(self):
        self.gh.mode, self.gh.redirect_to = "redirect", self.other.base + "/steal"
        code, res = self.call("POST", "/api/hosting/token", {"host": self.gh.base, "token": TOKEN})
        self.assertEqual((code, res["code"]), (502, "redirect_refused"))
        self.assertEqual(self.other.seen, [])  # nothing (least of all the token) went to the other site
        self.gh.mode = "huge"
        self.assertEqual(self.call("POST", "/api/hosting/token", {"host": self.gh.base, "token": TOKEN})[1]["code"], "too_large")
        self.assertEqual(self.creds(), {})

    def test_token_never_leaks(self):
        """The token, kept by the helper, never appears in an answer, a job, an error, a git command line or
        environment, ApiMan's settings, or the repository, on success and failure paths, even when the provider
        echoes the Authorization header back."""
        seen = []
        real_exec = gitrepo._exec

        def spy(cmd, cwd, env, *a, **k):
            seen.append(json.dumps([cmd, env]))
            return real_exec(cmd, cwd, env, *a, **k)
        gitrepo._exec = spy
        answers = []
        real_call = self.call

        def call(*a, **k):
            code, res = real_call(*a, **k)
            answers.append(json.dumps(res, ensure_ascii=False))
            return code, res
        self.call = call
        try:
            bare, b = self.project()
            hosting.put_settings({"hosts": [{"provider": "github", "base": self.gh.base, "clientId": "Iv1.x"},
                                            {"provider": "gitlab", "base": self.gl.base}]})
            self.gh.pulls = [self.gh_pr(1, "main")]
            q = urllib.parse.urlencode({"host": self.gh.base})
            for _ in ("ok", "echo"):
                write(self.data / "c.json", f"{_}\n")
                hosting._ACCOUNTS.clear()
                self.call("GET", "/api/hosting/accounts")
                self.call("GET", "/api/hosting/repos?" + q)
                self.call("POST", "/api/hosting/repos", {"host": self.gh.base, "name": "leak-check"})
                self.call("GET", "/api/hosting/pulls")
                self.call("POST", "/api/hosting/pulls", {"title": "t"})
                self.call("POST", "/api/hosting/token", {"host": self.gh.base, "token": TOKEN})
                self.call("POST", "/api/hosting/device/start", {"host": self.gh.base})
                answers.append(json.dumps(self.hjob("/api/hosting/pulls/checkout", {"number": 1}) if _ == "ok" else
                                          self.call("POST", "/api/hosting/pulls/checkout", {"number": 1})[1], ensure_ascii=False))
                answers.append(json.dumps(self.hjob("/api/hosting/propose", {"branch": f"leak-{_}", "message": "m", "paths": ["c.json"], "title": "t"}), ensure_ascii=False))
                answers.append(json.dumps(self.run_job("sync"), ensure_ascii=False))
                self.ok("POST", "/api/git/switch", {"branch": "main"}) if _ == "ok" else None
                self.gh.mode = "echo"
            self.assertTrue(any("Authorization: •••" in a for a in answers))  # the echo reached us, cleaned
            self.gh.mode = None
            self.call("POST", "/api/hosting/signout", {"host": self.gh.base})
        finally:
            gitrepo._exec = real_exec
            self.call = real_call
        self.assertGreater(len(answers), 20)
        for text in answers + seen:
            self.assertNotIn(TOKEN, text)
        self.assertNotIn(TOKEN, hosting.SETTINGS_FILE.read_text())
        for f in self.data.rglob("*"):
            if f.is_file():
                self.assertNotIn(TOKEN.encode(), f.read_bytes(), f)

    def test_routes_need_the_session_token(self):
        for method, path in (("GET", "/api/hosting/settings"), ("PUT", "/api/hosting/settings"), ("GET", "/api/hosting/accounts"),
                             ("POST", "/api/hosting/token"), ("POST", "/api/hosting/signout"), ("POST", "/api/hosting/device/start"),
                             ("POST", "/api/hosting/device/poll"), ("GET", "/api/hosting/repos"), ("POST", "/api/hosting/repos"),
                             ("POST", "/api/hosting/publish"), ("POST", "/api/hosting/propose"), ("GET", "/api/hosting/pulls"),
                             ("POST", "/api/hosting/pulls"), ("POST", "/api/hosting/pulls/checkout"), ("POST", "/api/git/clone"),
                             ("POST", "/api/git/sync"), ("POST", "/api/git/remotes"), ("PUT", "/api/git/remotes/origin"),
                             ("DELETE", "/api/git/remotes/origin")):
            self.assertEqual(self.call(method, path, {"host": self.gh.base, "token": TOKEN}, token=False)[0], 403, path)
        self.assertEqual(self.gh.seen, [])
        self.assertEqual(self.creds(), {})


if __name__ == "__main__":
    unittest.main()
