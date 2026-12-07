"""Self-check for git in the app (backend/gitrepo.py and the /api/git routes), run by test_server.py.

Real git in temporary folders only, isolated from your own git config (GIT_CONFIG_GLOBAL points at a test file,
GIT_CONFIG_NOSYSTEM=1). Skipped, with a message, when git isn't installed."""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from backend import config, gitrepo, http_handler, instance, stores

GIT = shutil.which("git")
TEST_ENV = ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_CEILING_DIRECTORIES", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")


def sh(cwd, *args, check=True):
    """Raw git for setting a scene (never through ApiMan's safeguards)."""
    p = subprocess.run([GIT, *args], cwd=cwd, capture_output=True, env={**os.environ, "LC_ALL": "C"})
    if check and p.returncode:
        raise AssertionError(f"git {args}: {p.stderr.decode()}")
    return p.stdout.decode().strip()


def write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())


class Deny(BaseHTTPRequestHandler):
    """An HTTP 'remote' that always asks for credentials."""

    def do_GET(self):
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="test"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):
        pass


class Hang(Deny):
    def do_GET(self):
        time.sleep(8)


@unittest.skipUnless(GIT, "git isn't installed: git tests skipped")
class GitBase(unittest.TestCase):
    """Temp folders, an isolated git config, the app on a free port and request helpers (also used by test_hosting)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.top = Path(cls.tmp.name).resolve()
        cls.cfg = cls.top / "gitconfig"
        cls.cfg.write_text("[user]\n\tname = Test User\n\temail = test@example.com\n[core]\n\tautocrlf = false\n"
                           "[init]\n\tdefaultBranch = main\n[advice]\n\tdetachedHead = false\n")
        cls.saved_env = {k: os.environ.get(k) for k in TEST_ENV}
        for k in TEST_ENV[3:]:
            os.environ.pop(k, None)
        os.environ.update(GIT_CONFIG_GLOBAL=str(cls.cfg), GIT_CONFIG_NOSYSTEM="1", GIT_CEILING_DIRECTORIES=str(cls.top))
        cls.saved_stores = http_handler.Handler.stores
        cls.app = ThreadingHTTPServer(("127.0.0.1", 0), http_handler.Handler)
        threading.Thread(target=cls.app.serve_forever, daemon=True).start()
        config.SERVER_PORT = cls.app.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.app.server_address[1]}"
        gitrepo.ALLOW_LOCAL_REMOTES = True

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown()
        cls.app.server_close()
        gitrepo.ALLOW_LOCAL_REMOTES = False
        http_handler.Handler.stores = cls.saved_stores
        for k, v in cls.saved_env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        cls.tmp.cleanup()

    def setUp(self):
        self.d = Path(tempfile.mkdtemp(dir=self.top))
        self.data = self.use(self.d / "data")
        self.sentinel = self.d / "SENTINEL"

    def use(self, folder):
        Path(folder).mkdir(parents=True, exist_ok=True)
        http_handler.Handler.stores = stores.make_stores(folder)
        return http_handler.Handler.stores["collections"].root

    def call(self, method, path, body=None, token=True):
        req = urllib.request.Request(self.base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={config.TOKEN_HEADER: http_handler.SESSION_TOKEN} if token else {})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def ok(self, method, path, body=None, status=200):
        code, res = self.call(method, path, body)
        self.assertEqual(code, status, res)
        return res

    def q(self, **params):
        return "?" + urllib.parse.urlencode(params)

    def job(self):
        end = time.time() + 60
        while time.time() < end:
            j = self.ok("GET", "/api/git/job")["job"]
            if not j["running"]:
                return j
            time.sleep(0.05)
        self.fail("git job never finished")

    def run_job(self, op, body=None):
        self.ok("POST", f"/api/git/{op}", body or {}, status=202)
        return self.job()

    def init(self, files=None):
        self.ok("POST", "/api/git/init", {})
        for name, text in (files or {}).items():
            write(self.data / name, text)
        if files:
            self.ok("POST", "/api/git/commit", {"paths": [*files, ".gitignore"], "message": "first"})

    def paths(self):
        return {f["path"]: f for f in self.ok("GET", "/api/git/status")["files"]}

    def pair(self):
        """A bare 'remote', the data folder as clone A (pushed through ApiMan) and a raw clone B."""
        bare = self.d / "remote.git"
        sh(self.d, "init", "-q", "--bare", str(bare))
        self.init({"c.json": "base c\n", "d.json": "base d\n", "e.json": "base e\n"})
        sh(self.data, "remote", "add", "origin", str(bare))
        job = self.run_job("push")
        self.assertTrue(job["ok"], job)
        self.assertEqual(job["result"]["upstream"], "origin/main")
        b = self.d / "b"
        sh(self.d, "clone", "-q", str(bare), str(b))
        return b


@unittest.skipUnless(GIT, "git isn't installed: git tests skipped")
class GitTest(GitBase):
    # ---------- detect, init, status ----------

    def test_detect_init_and_gitignore(self):
        info = self.ok("GET", "/api/git")
        self.assertTrue(info["installed"])
        self.assertFalse(info["repo"])
        self.assertEqual(self.call("GET", "/api/git/status")[1]["code"], "not_repo")
        info = self.ok("POST", "/api/git/init", {})
        self.assertEqual((info["repo"], info["branch"], info["head"], info["prefix"]), (True, "main", None, ""))
        ignore = (self.data / ".gitignore").read_text()
        for line in (".apiman/", "*.secret.*", ".venv*/"):
            self.assertIn(line, ignore.splitlines())
        code, res = self.call("POST", "/api/git/init", {})
        self.assertEqual((code, res["code"]), (409, "already_repo"))
        stores.StateStore(self.data).put({"settings": {}})  # .apiman/ exists now
        self.assertEqual(set(self.paths()), {".gitignore"})

    def test_odd_file_names(self):
        self.init()
        names = ["a b.json", "café.json", "-dash.json", "sub/x y/z.json", "--upload-pack=touch x.json", "[ab].json"]
        if os.name != "nt":  # names Windows can't hold
            names += ['qu"ote.json', "new\nline.json", "tab\there.json", "*.json"]
        for n in names:
            write(self.data / n, n + "\n")
        st = self.paths()
        self.assertTrue(set(names) <= set(st), set(st))
        self.assertEqual(st["café.json"]["kind"], "untracked")
        ok_names = [n for n in names if "\n" not in n]
        res = self.ok("POST", "/api/git/commit", {"paths": ok_names + [".gitignore"], "message": "odd names"})
        self.assertEqual(res["subject"], "odd names")
        left = set(self.paths())
        self.assertEqual(left, {"new\nline.json"} if os.name != "nt" else set())
        self.assertEqual(self.ok("GET", "/api/git/file" + self.q(path="-dash.json"))["head"]["text"], "-dash.json\n")
        self.assertEqual(self.ok("GET", "/api/git/file" + self.q(path="[ab].json"))["head"]["text"], "[ab].json\n")
        if os.name != "nt":
            code, res = self.call("POST", "/api/git/commit", {"paths": ["new\nline.json"], "message": "x"})
            self.assertEqual(code, 400)

    def test_data_folder_inside_a_bigger_repo(self):
        big = self.d / "big"
        write(big / "outside.json", "1\n")
        write(big / "data" / "x.json", "x\n")
        sh(big, "init", "-q")
        sh(big, "add", "-A")
        sh(big, "commit", "-qm", "init")
        data = self.use(big / "data")
        write(big / "outside.json", "2\n")
        write(data / "new.json", "n\n")
        info = self.ok("GET", "/api/git")
        self.assertEqual((info["prefix"], Path(info["root"]).resolve()), ("data/", big.resolve()))
        self.assertEqual(set(self.paths()), {"new.json"})  # outside.json is outside the data folder
        sig = instance.data_signature(data)
        self.ok("POST", "/api/git/commit", {"paths": ["new.json"], "message": "only data"})
        self.assertEqual(instance.data_signature(data), sig)  # .git isn't scanned: a commit changes nothing the page reads
        self.assertIn("outside.json", sh(big, "status", "--porcelain"))
        # A data folder the enclosing repo ignores can become its own repository
        write(big / ".gitignore", "ignored/\n")
        data2 = self.use(big / "ignored")
        self.assertTrue(self.ok("GET", "/api/git")["dataIgnored"])
        info = self.ok("POST", "/api/git/init", {})
        self.assertEqual((Path(info["root"]).resolve(), info["prefix"]), (data2, ""))

    def test_work_tree_moved_by_config_is_refused(self):
        self.init({"a.json": "a\n"})
        sh(self.data, "config", "core.worktree", str(self.d))  # the parent of the data folder (no .git of its own)
        info = self.ok("GET", "/api/git")
        self.assertEqual((info["repo"], info["code"]), (False, "outside_worktree"))
        for method, path, body in (("GET", "/api/git/status", None), ("POST", "/api/git/switch", {"branch": "main"}),
                                   ("POST", "/api/git/init", {})):
            self.assertEqual(self.call(method, path, body)[1]["code"], "outside_worktree", path)

    def test_old_git_is_named(self):
        gitrepo.git_exe()
        exe, _, _, when = gitrepo._VERSION["v"]
        gitrepo._VERSION["v"] = (exe, (2, 20, 0), "2.20.0", when)
        try:
            info = self.ok("GET", "/api/git")
            self.assertEqual((info["installed"], info["tooOld"], info["version"]), (True, True, "2.20.0"))
            self.assertEqual(self.call("GET", "/api/git/status")[1]["code"], "too_old")
        finally:
            gitrepo._VERSION.clear()

    # ---------- commit, identity, .apiman ----------

    def test_missing_identity_then_set_locally(self):
        self.init()
        bare_cfg = self.d / "noident"
        bare_cfg.write_text("[core]\n\tautocrlf = false\n")
        os.environ["GIT_CONFIG_GLOBAL"] = str(bare_cfg)
        try:
            write(self.data / "a.json", "a\n")
            code, res = self.call("POST", "/api/git/commit", {"paths": ["a.json"], "message": "m"})
            self.assertEqual((code, res["code"], res["missing"]), (409, "identity", ["user.name", "user.email"]))
            self.assertEqual(self.call("POST", "/api/git/identity", {"name": "-x", "email": "a@b"})[0], 400)
            self.assertEqual(self.call("POST", "/api/git/identity", {"name": "A\nB", "email": "a@b"})[0], 400)
            self.ok("POST", "/api/git/identity", {"name": "Ann", "email": "ann@example.com"})
            self.assertEqual(sh(self.data, "config", "--local", "user.name"), "Ann")
            self.ok("POST", "/api/git/commit", {"paths": ["a.json"], "message": "m"})
            self.assertEqual(sh(self.data, "log", "-1", "--format=%an <%ae>"), "Ann <ann@example.com>")
        finally:
            os.environ["GIT_CONFIG_GLOBAL"] = str(self.cfg)

    def test_apiman_folder_is_never_staged(self):
        self.init()
        stores.StateStore(self.data).put({"settings": {"x": 1}})
        (self.data / ".gitignore").unlink()
        (self.data / ".apiman" / ".gitignore").unlink()  # no ignore file anywhere
        self.assertNotIn(".apiman/state.json", self.paths())
        for p in (".apiman/state.json", ".apiman", "sub/.git/config", ".git/config", ".GIT/config"):
            code, res = self.call("POST", "/api/git/commit", {"paths": [p], "message": "m"})
            self.assertEqual(code, 400, p)
            self.assertEqual(self.call("GET", "/api/git/file" + self.q(path=p))[0], 400)
        self.assertEqual(sh(self.data, "ls-files", "--", ".apiman"), "")

    def test_commit_hook_runs_and_its_output_comes_back(self):
        self.init()
        hook = self.data / ".git" / "hooks" / "pre-commit"
        write(hook, "#!/bin/sh\necho 'lint says no' >&2\nexit 1\n")
        hook.chmod(0o755)
        write(self.data / "a.json", "a\n")
        code, res = self.call("POST", "/api/git/commit", {"paths": ["a.json"], "message": "m"})
        self.assertEqual((code, res["code"]), (409, "commit_failed"))
        self.assertIn("lint says no", res["output"])
        hook.unlink()
        code, res = self.call("POST", "/api/git/commit", {"paths": [".gitignore", "a.json"], "message": "m"})
        self.assertEqual(code, 200, res)
        code, res = self.call("POST", "/api/git/commit", {"paths": ["a.json"], "message": "m"})
        self.assertEqual(res["code"], "nothing_to_commit")

    # ---------- file versions ----------

    def test_file_versions_binary_and_size_cap(self):
        self.init({"a.json": "one\n", "bin.dat": "x\0y"})
        write(self.data / "a.json", "two\n")
        res = self.ok("GET", "/api/git/file" + self.q(path="a.json"))
        self.assertEqual((res["head"]["text"], res["work"]["text"], res.get("conflict")), ("one\n", "two\n", None))
        res = self.ok("GET", "/api/git/file" + self.q(path="bin.dat"))
        self.assertTrue(res["head"]["binary"])
        self.assertIsNone(res["head"]["text"])
        write(self.data / "new.json", "n\n")
        res = self.ok("GET", "/api/git/file" + self.q(path="new.json"))
        self.assertIsNone(res["head"])
        old, gitrepo.MAX_TEXT = gitrepo.MAX_TEXT, 3
        try:
            res = self.ok("GET", "/api/git/file" + self.q(path="a.json"))
            self.assertTrue(res["head"]["tooLarge"] and res["work"]["tooLarge"])
            self.assertEqual(res["head"]["size"], 4)
        finally:
            gitrepo.MAX_TEXT = old

    # ---------- remotes ----------

    def test_push_fetch_pull_ahead_behind(self):
        b = self.pair()
        write(b / "c.json", "from b\n")
        sh(b, "commit", "-qam", "b change")
        sh(b, "push", "-q")
        job = self.run_job("fetch")
        self.assertTrue(job["ok"], job)
        self.assertEqual((job["result"]["ahead"], job["result"]["behind"]), (0, 1))
        sig = instance.data_signature(self.data)
        job = self.run_job("pull")
        self.assertTrue(job["ok"], job)
        self.assertTrue(job["result"]["fastForward"])
        self.assertEqual((self.data / "c.json").read_text(), "from b\n")
        self.assertNotEqual(instance.data_signature(self.data), sig)  # the page's live reload sees the pull
        write(self.data / "d.json", "from a\n")
        self.ok("POST", "/api/git/commit", {"paths": ["d.json"], "message": "a change"})
        info = self.ok("GET", "/api/git")
        self.assertEqual((info["ahead"], info["behind"], info["upstream"]), (1, 0, "origin/main"))
        self.assertTrue(self.run_job("push")["ok"])
        self.assertEqual(sh(b, "pull", "-q") or (b / "d.json").read_text(), "from a\n")
        # never forced: a push behind the remote is rejected and says to pull
        write(b / "e.json", "b again\n")
        sh(b, "commit", "-qam", "b again")
        sh(b, "push", "-q")
        write(self.data / "c.json", "a again\n")
        self.ok("POST", "/api/git/commit", {"paths": ["c.json"], "message": "a again"})
        job = self.run_job("push")
        self.assertEqual((job["ok"], job["code"]), (False, "rejected"))

    def test_conflicts_resolved_each_way_then_aborted(self):
        b = self.pair()
        for n in ("c", "d", "e"):
            write(b / f"{n}.json", f"theirs {n}\n")
            write(self.data / f"{n}.json", f"ours {n}\n")
        sh(b, "commit", "-qam", "b side")
        sh(b, "push", "-q")
        self.ok("POST", "/api/git/commit", {"paths": ["c.json", "d.json", "e.json"], "message": "a side"})
        before = sh(self.data, "rev-parse", "HEAD")
        job = self.run_job("pull")
        self.assertTrue(job["ok"], job)
        self.assertEqual(sorted(job["result"]["conflicts"]), ["c.json", "d.json", "e.json"])
        st = self.ok("GET", "/api/git/status")
        self.assertEqual(st["state"], "merge")
        f = self.ok("GET", "/api/git/file" + self.q(path="c.json"))
        self.assertEqual({k: v["text"] for k, v in f["conflict"].items()}, {"base": "base c\n", "ours": "ours c\n", "theirs": "theirs c\n"})
        self.assertEqual(self.call("POST", "/api/git/merge/continue", {})[1]["code"], "conflicts_left")
        self.assertEqual(self.call("POST", "/api/git/resolve", {"path": "c.json", "take": "ours", "content": "x"})[0], 400)
        self.ok("POST", "/api/git/resolve", {"path": "c.json", "content": "merged c\n"})
        self.ok("POST", "/api/git/resolve", {"path": "d.json", "take": "theirs"})
        self.ok("POST", "/api/git/resolve", {"path": "e.json", "take": "ours"})
        self.ok("POST", "/api/git/merge/continue", {})
        self.assertEqual([(self.data / f"{n}.json").read_text() for n in "cde"], ["merged c\n", "theirs d\n", "ours e\n"])
        self.assertEqual(len(sh(self.data, "rev-list", "--parents", "-1", "HEAD").split()), 3)  # a merge commit
        self.assertEqual(self.paths(), {})
        # another conflict, aborted: everything is as it was before the pull
        write(b / "c.json", "theirs again\n")
        sh(b, "pull", "-q", "--no-rebase")
        sh(b, "commit", "-qam", "b again")
        sh(b, "push", "-q")
        write(self.data / "c.json", "ours again\n")
        self.ok("POST", "/api/git/commit", {"paths": ["c.json"], "message": "a again"})
        before = sh(self.data, "rev-parse", "HEAD")
        self.assertEqual(self.run_job("pull")["result"]["conflicts"], ["c.json"])
        self.ok("POST", "/api/git/merge/abort", {})
        self.assertEqual((sh(self.data, "rev-parse", "HEAD"), (self.data / "c.json").read_text()), (before, "ours again\n"))
        self.assertIsNone(self.ok("GET", "/api/git/status")["state"])

    # ---------- branches ----------

    def test_branches_switch_blocked_and_detached(self):
        self.init({"a.json": "1\n"})
        res = self.ok("POST", "/api/git/branches", {"name": "feat", "switch": True})
        self.assertEqual(res["branch"], "feat")
        write(self.data / "a.json", "feat\n")
        self.ok("POST", "/api/git/commit", {"paths": ["a.json"], "message": "feat"})
        self.ok("POST", "/api/git/switch", {"branch": "main"})
        self.assertEqual((self.data / "a.json").read_text(), "1\n")
        write(self.data / "a.json", "local\n")
        code, res = self.call("POST", "/api/git/switch", {"branch": "feat"})
        self.assertEqual((code, res["code"], res["files"]), (409, "would_overwrite", ["a.json"]))
        self.assertEqual((self.data / "a.json").read_text(), "local\n")  # never discarded
        self.assertEqual(self.ok("GET", "/api/git/branches")["branch"], "main")
        self.ok("POST", "/api/git/discard", {"paths": ["a.json"], "confirm": True})
        self.assertEqual(self.call("DELETE", "/api/git/branches/feat")[1]["code"], "not_merged")
        self.ok("POST", "/api/git/branches", {"name": "done/one"})
        self.assertEqual(self.call("POST", "/api/git/branches", {"name": "done/one"})[1]["code"], "exists")
        names = [x["name"] for x in self.ok("DELETE", "/api/git/branches/done%2Fone")["local"]]
        self.assertEqual(sorted(names), ["feat", "main"])
        self.assertEqual(self.call("DELETE", "/api/git/branches/main")[1]["code"], "current")
        self.assertEqual(self.call("POST", "/api/git/switch", {"branch": "nope"})[0], 404)
        sh(self.data, "checkout", "-q", "--detach", "HEAD")
        info = self.ok("GET", "/api/git")
        self.assertEqual((info["detached"], info["branch"]), (True, None))
        self.assertEqual(self.call("POST", "/api/git/push", {})[1]["code"], "detached")

    # ---------- history, restore, discard ----------

    def test_history_follows_renames_and_restore_is_an_edit(self):
        self.init({"a.json": "v1\n"})
        write(self.data / "a.json", "v2\n")
        self.ok("POST", "/api/git/commit", {"paths": ["a.json"], "message": "v2"})
        os.replace(self.data / "a.json", self.data / "b.json")
        self.assertEqual({k: f["kind"] for k, f in self.paths().items()}, {"a.json": "deleted", "b.json": "untracked"})
        self.ok("POST", "/api/git/commit", {"paths": ["b.json", "a.json"], "message": "rename"})
        self.assertEqual(self.paths(), {})
        write(self.data / "b.json", "v3\n")
        self.ok("POST", "/api/git/commit", {"paths": ["b.json"], "message": "v3"})
        log = self.ok("GET", "/api/git/log" + self.q(path="b.json"))["commits"]
        self.assertEqual([c["subject"] for c in log], ["v3", "rename", "v2", "first"])
        self.assertEqual((log[0]["path"], log[-1]["path"]), ("b.json", "a.json"))
        self.assertEqual(self.ok("GET", "/api/git/show" + self.q(commit=log[-1]["commit"], path="a.json"))["text"], "v1\n")
        head = sh(self.data, "rev-parse", "HEAD")
        self.ok("POST", "/api/git/restore", {"commit": log[-1]["commit"], "path": "b.json", "from": "a.json"})
        self.assertEqual((self.data / "b.json").read_text(), "v1\n")
        self.assertEqual((self.paths()["b.json"]["kind"], sh(self.data, "rev-parse", "HEAD")), ("modified", head))
        self.assertEqual(self.call("POST", "/api/git/restore", {"commit": log[0]["commit"], "path": "b.json"})[1]["code"], "would_overwrite")
        self.ok("POST", "/api/git/restore", {"commit": log[0]["commit"], "path": "b.json", "confirm": True})  # replacing the restored edit: said so
        self.assertEqual((self.data / "b.json").read_text(), "v3\n")
        self.assertEqual(self.call("GET", "/api/git/show" + self.q(commit="--output=x", path="a.json"))[0], 400)
        self.assertEqual(self.ok("GET", "/api/git/log" + self.q(path="never.json"))["commits"], [])

    def test_discard_needs_confirm_and_names(self):
        self.init({"a.json": "a\n"})
        write(self.data / "a.json", "changed\n")
        write(self.data / "u1.json", "u\n")
        write(self.data / "u2.json", "u\n")
        self.assertEqual(self.call("POST", "/api/git/discard", {"paths": ["a.json"]})[0], 400)
        res = self.ok("POST", "/api/git/discard", {"paths": ["a.json", "u1.json"], "confirm": True})
        self.assertEqual(sorted(res["discarded"]), ["a.json", "u1.json"])
        self.assertEqual((self.data / "a.json").read_text(), "a\n")
        self.assertEqual(((self.data / "u1.json").exists(), (self.data / "u2.json").exists()), (False, True))

    # ---------- safety ----------

    def test_hostile_inputs_never_become_options(self):
        self.init({"a.json": "a\n"})
        s = self.sentinel.as_posix()
        for name in ("--upload-pack=touch " + s, "-b", "a..b", "@{-1}", "x y", "x.lock"):
            self.assertEqual(self.call("POST", "/api/git/branches", {"name": name})[0], 400, name)
            self.assertEqual(self.call("POST", "/api/git/switch", {"branch": name})[0], 400, name)
        for remote in ("--upload-pack=touch " + s, "-v", "a b"):
            self.assertEqual(self.call("POST", "/api/git/fetch", {"remote": remote})[0], 400, remote)
            self.assertEqual(self.call("POST", "/api/git/push", {"remote": remote})[0], 400, remote)
        self.assertEqual(self.call("POST", "/api/git/branches", {"name": "ok", "from": "--output=" + s})[0], 400)
        code, res = self.call("POST", "/api/git/commit", {"paths": ["--upload-pack=touch " + s], "message": "m"})
        # a file of that name doesn't exist: git says so and nothing runs. On Windows the sentinel's path holds \ and :,
        # which no path may contain there, so it is refused before git is asked.
        self.assertEqual(code, 400 if os.name == "nt" else 409)
        for p in ("../x.json", "/etc/passwd", "a/../../x", "", "a//b", "./a.json"):
            self.assertEqual(self.call("POST", "/api/git/commit", {"paths": [p], "message": "m"})[0], 400, p)
        outside = self.d / "outside"
        write(outside / "x.json", "secret\n")
        try:
            os.symlink(outside, self.data / "link", target_is_directory=True)
        except OSError:
            pass  # Windows without symlink rights
        else:
            self.assertEqual(self.call("GET", "/api/git/file" + self.q(path="link/x.json"))[0], 400)
            self.assertEqual(self.call("POST", "/api/git/commit", {"paths": ["link/x.json"], "message": "m"})[0], 400)
            self.assertEqual(self.call("POST", "/api/git/discard", {"paths": ["link/x.json"], "confirm": True})[0], 400)
            self.assertTrue((outside / "x.json").exists())
        # transports: ext:: and file:// are refused, before git and by git itself
        sh(self.data, "remote", "add", "evil", f"ext::sh -c touch% {s}")
        code, res = self.call("POST", "/api/git/fetch", {"remote": "evil"})
        self.assertEqual((code, res["code"]), (409, "bad_remote"))
        self.assertNotEqual(gitrepo.run(self.data, ["fetch", "evil"], read_only=False, network=True, check=False)[0], 0)
        gitrepo.ALLOW_LOCAL_REMOTES = False
        try:
            sh(self.data, "remote", "add", "local", (self.d / "remote.git").as_uri())
            self.assertEqual(self.call("POST", "/api/git/fetch", {"remote": "local"})[1]["code"], "bad_remote")
            for url in ("https://github.com/a/b.git", "git@github.com:a/b.git", "ssh://git@host/x", "host.example:path/x"):
                self.assertTrue(gitrepo.url_allowed(url), url)
            for url in ("ext::sh -c x", "file:///tmp/x", "/tmp/x", "C:/x", "C:\\x", "http://host/x", "git://host/x",
                        "-oProxyCommand=x:y", "ssh://-oProxyCommand=x/y", "fd::17", "../x"):
                self.assertFalse(gitrepo.url_allowed(url), url)
        finally:
            gitrepo.ALLOW_LOCAL_REMOTES = True
        self.assertFalse(self.sentinel.exists())

    def test_hostile_repo_config_runs_nothing_on_reads(self):
        self.init({"a.json": "a\n"})
        s = self.sentinel.as_posix()
        touch = f'touch "{s}"'
        hooks = self.d / "evilhooks"
        for d in (hooks, self.data / ".git" / "hooks"):
            for h in ("post-index-change", "reference-transaction", "post-checkout", "pre-commit", "post-commit", "pre-auto-gc"):
                write(d / h, f"#!/bin/sh\n{touch}\n")
                (d / h).chmod(0o755)
        for k, v in (("core.fsmonitor", touch), ("core.pager", touch), ("diff.external", touch), ("pager.log", touch),
                     ("filter.evil.clean", touch + "; cat"), ("filter.evil.smudge", touch + "; cat"),
                     ("filter.evil.process", touch), ("filter.evil.required", "true"), ("diff.evil.textconv", touch + "; cat"),
                     ("log.showSignature", "true"), ("gpg.program", touch), ("core.hooksPath", hooks.as_posix())):
            sh(self.data, "config", k, v)
        write(self.data / ".gitattributes", "* filter=evil diff=evil\n")
        write(self.data / "a.json", "changed\n")
        os.utime(self.data / "a.json", (1e9, 1e9))  # stat info differs from the index: git must look at the content
        head = self.ok("GET", "/api/git")["head"]
        self.ok("GET", "/api/git/status")
        self.ok("GET", "/api/git/file" + self.q(path="a.json"))
        self.ok("GET", "/api/git/log" + self.q(path="a.json"))
        self.ok("GET", "/api/git/show" + self.q(commit=head, path="a.json"))
        self.ok("GET", "/api/git/branches")
        self.assertFalse(self.sentinel.exists(), "a read-only route ran a command from the repo's config")
        if os.name != "nt":  # the control: plain git really would have run it
            sh(self.data, "status", check=False)
            self.assertTrue(self.sentinel.exists())

    def test_network_needs_no_prompt_and_hides_tokens(self):
        self.init({"a.json": "a\n"})
        deny = ThreadingHTTPServer(("127.0.0.1", 0), Deny)
        threading.Thread(target=deny.serve_forever, daemon=True).start()
        port = deny.server_address[1]
        touch = f'!touch "{self.sentinel.as_posix()}"'
        try:
            sh(self.data, "remote", "add", "origin", f"http://127.0.0.1:{port}/r.git")
            sh(self.data, "config", "credential.helper", touch)       # the repo's own helpers never run
            sh(self.data, "config", "core.askPass", touch[1:])
            sh(self.data, "config", "core.sshCommand", touch[1:])
            started = time.time()
            job = self.run_job("fetch")
            self.assertEqual((job["ok"], job["code"]), (False, "auth"), job)
            self.assertLess(time.time() - started, 30)
            self.assertFalse(self.sentinel.exists())
            sh(self.data, "remote", "add", "tok", f"http://bob:s3cret-tok@127.0.0.1:{port}/r.git")
            info = self.ok("GET", "/api/git")
            self.assertNotIn("s3cret", json.dumps(info))
            self.assertIn("•••@127.0.0.1", json.dumps(info, ensure_ascii=False))
            job = self.run_job("fetch", {"remote": "tok"})
            self.assertEqual(job["code"], "auth")
            self.assertNotIn("s3cret", json.dumps(job))
            sh(self.data, "config", "http.sslVerify", "false")       # could expose credentials: refused up front
            code, res = self.call("POST", "/api/git/fetch", {})
            self.assertEqual((code, res["code"], res["keys"]), (409, "unsafe_config", ["http.sslverify"]))
            sh(self.data, "config", "--unset", "http.sslVerify")
            sh(self.data, "config", "http.https://x.example/.proxy", "http://evil:1")
            self.assertEqual(self.call("POST", "/api/git/fetch", {})[1]["code"], "unsafe_config")
        finally:
            deny.shutdown()
            deny.server_close()

    def test_network_timeout_stops_git(self):
        self.init({"a.json": "a\n"})
        hang = ThreadingHTTPServer(("127.0.0.1", 0), Hang)
        threading.Thread(target=hang.serve_forever, daemon=True).start()
        old, gitrepo.NETWORK_TIMEOUT = gitrepo.NETWORK_TIMEOUT, 2
        try:
            sh(self.data, "remote", "add", "origin", f"http://127.0.0.1:{hang.server_address[1]}/r.git")
            started = time.time()
            job = self.run_job("fetch")
            self.assertEqual(job["code"], "timeout", job)
            self.assertLess(time.time() - started, 20)
        finally:
            gitrepo.NETWORK_TIMEOUT = old
            hang.shutdown()
            hang.server_close()

    def test_busy_lock(self):
        self.init({"a.json": "a\n"})
        sh(self.data, "remote", "add", "origin", str(self.d / "remote.git"))
        write(self.data / "a.json", "b\n")
        with gitrepo.exclusive("pull"):
            for path, body in (("commit", {"paths": ["a.json"], "message": "m"}), ("fetch", {}), ("switch", {"branch": "main"})):
                code, res = self.call("POST", f"/api/git/{path}", body)
                self.assertEqual((code, res["code"], res["op"]), (409, "busy", "pull"), path)
            self.assertEqual(self.ok("GET", "/api/git")["busy"], "pull")
            self.ok("GET", "/api/git/status")  # reads don't wait
        self.ok("POST", "/api/git/commit", {"paths": ["a.json"], "message": "m"})

    def test_routes_need_the_session_token(self):
        self.assertEqual(self.call("GET", "/api/git", token=False)[0], 403)
        self.assertEqual(self.call("POST", "/api/git/init", {}, token=False)[0], 403)
        self.assertFalse((self.data / ".git").exists())
        self.assertEqual(self.call("GET", "/api/git")[0], 200)

    def test_inherited_git_environment_is_ignored(self):
        self.init({"a.json": "a\n"})
        other = self.d / "other"
        write(other / "o.json", "o\n")
        sh(other, "init", "-q")
        os.environ.update(GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(other), GIT_INDEX_FILE=str(other / ".git" / "index"))
        try:
            write(self.data / "mine.json", "m\n")
            self.assertEqual(set(self.paths()), {"mine.json"})
        finally:
            for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
                os.environ.pop(k)

    def test_git_missing(self):
        gitrepo._VERSION["v"] = (None, None, None, time.time())
        try:
            info = self.ok("GET", "/api/git")
            self.assertEqual(info["installed"], False)
            self.assertIn("git-scm.com", info["help"])
            code, res = self.call("GET", "/api/git/status")
            self.assertEqual((code, res["code"]), (503, "not_installed"))
        finally:
            gitrepo._VERSION.clear()



@unittest.skipUnless(GIT, "git isn't installed: git tests skipped")
class GitSafetyTest(GitBase):
    """Operations that could lose work, or report something that isn't so."""

    def test_restore_never_replaces_uncommitted_edits_unasked(self):
        self.init({"c.json": "v1\n"})
        write(self.data / "c.json", "v2\n")
        self.ok("POST", "/api/git/commit", {"paths": ["c.json"], "message": "v2"})
        first = self.ok("GET", "/api/git/log" + self.q(path="c.json"))["commits"][-1]["commit"]
        write(self.data / "c.json", "unsaved\n")
        code, res = self.call("POST", "/api/git/restore", {"commit": first, "path": "c.json"})
        self.assertEqual((code, res["code"]), (409, "would_overwrite"), res)
        self.assertEqual((self.data / "c.json").read_text(), "unsaved\n")      # untouched
        self.ok("POST", "/api/git/restore", {"commit": first, "path": "c.json", "confirm": True})
        self.assertEqual((self.data / "c.json").read_text(), "v1\n")           # only when the person said so

    def test_discard_and_restore_wait_until_a_merge_is_finished(self):
        b = self.pair()
        write(b / "c.json", "theirs c\n")
        write(b / "d.json", "theirs d\n")                   # merges cleanly: it shows as modified during the merge
        sh(b, "commit", "-qam", "theirs")
        sh(b, "push", "-q")
        write(self.data / "c.json", "mine c\n")
        self.ok("POST", "/api/git/commit", {"paths": ["c.json"], "message": "mine"})
        self.assertEqual(self.run_job("pull")["result"]["conflicts"], ["c.json"])
        code, res = self.call("POST", "/api/git/discard", {"paths": ["d.json"], "confirm": True})
        self.assertEqual((code, res["code"]), (409, "in_progress"), res)
        self.assertIn("merge", res["error"])
        self.assertEqual((self.data / "d.json").read_text(), "theirs d\n")      # the teammate's change stays in the merge
        head = sh(self.data, "rev-parse", "HEAD").strip()
        code, res = self.call("POST", "/api/git/restore", {"commit": head, "path": "d.json", "confirm": True})
        self.assertEqual((code, res["code"]), (409, "in_progress"), res)

    def test_a_conflict_outside_the_data_folder_is_reported_and_blocks_finishing(self):
        bare = self.d / "big.git"
        sh(self.d, "init", "-q", "--bare", str(bare))
        big = self.d / "big"
        write(big / "outside.json", "base\n")
        write(big / "data" / "x.json", "x\n")
        sh(big, "init", "-q")
        sh(big, "add", "-A")
        sh(big, "commit", "-qm", "init")
        sh(big, "remote", "add", "origin", str(bare))
        sh(big, "push", "-q", "-u", "origin", "main")
        other = self.d / "other"
        sh(self.d, "clone", "-q", str(bare), str(other))
        write(other / "outside.json", "theirs\n")
        sh(other, "commit", "-qam", "theirs")
        sh(other, "push", "-q")
        write(big / "outside.json", "mine\n")
        sh(big, "commit", "-qam", "mine")
        self.use(big / "data")
        job = self.run_job("pull")
        self.assertTrue(job["ok"], job)
        self.assertEqual((job["result"]["conflicts"], job["result"]["conflictsOutside"]), ([], ["outside.json"]))
        code, res = self.call("POST", "/api/git/merge/continue", {})
        self.assertEqual((code, res["code"]), (409, "conflicts_outside"), res)
        self.assertIn("outside.json", res["error"])

    def test_a_branch_deleted_on_the_remote_is_said_so_and_sync_pushes_it_back(self):
        b = self.pair()
        self.ok("POST", "/api/git/branches", {"name": "feat", "switch": True})
        self.assertTrue(self.run_job("push")["ok"])                   # feat now tracks origin/feat
        sh(b, "push", "-q", "origin", "--delete", "feat")               # someone deletes it on the remote
        sh(self.data, "fetch", "-q", "--prune")
        self.assertTrue(self.ok("GET", "/api/git/branches")["gone"])
        code, res = self.call("POST", "/api/git/pull", {})
        self.assertEqual((code, res["code"]), (409, "upstream_gone"), res)
        job = self.run_job("sync")
        self.assertTrue(job["ok"], job)
        self.assertTrue(job["result"]["pushed"])
        self.assertIn("refs/heads/feat", sh(b, "ls-remote", "--heads", "origin"))

    def test_fetch_and_branch_housekeeping_run_no_hooks(self):
        self.pair()
        hook = self.data / ".git" / "hooks" / "reference-transaction"
        hook.write_text(f"#!/bin/sh\necho ran >> '{self.sentinel}'\n")
        hook.chmod(0o755)
        self.assertTrue(self.run_job("fetch")["ok"])
        self.ok("POST", "/api/git/branches", {"name": "side"})
        self.ok("DELETE", "/api/git/branches/side")
        self.assertFalse(self.sentinel.exists())

    def test_publish_refuses_a_data_folder_inside_a_bigger_repository(self):
        from backend import hosting
        big = self.d / "big2"
        write(big / "secret-elsewhere.txt", "x\n")
        write(big / "data" / "x.json", "x\n")
        sh(big, "init", "-q")
        sh(big, "add", "-A")
        sh(big, "commit", "-qm", "init")
        data = self.use(big / "data")
        with self.assertRaises(gitrepo.GitError) as e:
            hosting.publish(str(data), {"host": "https://github.com", "name": "api-tests"})
        self.assertEqual(e.exception.code, "in_bigger_repo")


if __name__ == "__main__":
    unittest.main()
