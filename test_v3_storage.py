"""Self-check for the git layout in the server (Postman v3 folders and YAML environments through stores.Store and the
/api routes), run by test_server.py. Real git in temporary folders, isolated from your own git config like test_git.py;
skipped when git isn't installed."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from backend import config, convert, headless_run, http_handler, instance, monitors, postman_v3, runs, stores
from test_git import GIT, TEST_ENV

HERE = Path(__file__).resolve().parent
FIX = HERE / "tests" / "fixtures" / "postman-v3"
SAMPLES = sorted(p.name for p in (FIX / "samples").iterdir() if p.is_dir())
SENTINEL = "S3NT1NEL-do-not-commit-7f3a"


def files_of(root, skip=(".git", ".apiman")):
    """{relative path: bytes} of every file under root, except in `skip` folders."""
    out = {}
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in skip]
        for f in fn:
            p = Path(dp, f)
            out[p.relative_to(root).as_posix()] = p.read_bytes()
    return out


def each_request(items, fn):
    for it in items:
        if isinstance(it.get("item"), list):
            each_request(it["item"], fn)
        else:
            fn(it)


def requests_of(coll):
    out = []
    each_request(coll["item"], out.append)
    return out


def set_url(item, url):
    u = item["request"]["url"]
    if isinstance(u, dict):
        u["raw"] = url
        u.pop("host", None), u.pop("path", None)
    else:
        item["request"]["url"] = url


class Echo(BaseHTTPRequestHandler):
    def do_GET(self):
        data = json.dumps({"path": self.path, "auth": self.headers.get("Authorization")}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@unittest.skipUnless(GIT, "git isn't installed: git-layout tests skipped")
class V3StorageTest(unittest.TestCase):
    """Collections as Postman v3 folders and environments as YAML, next to JSON, through the real HTTP handler, in a
    data folder that is a git repository."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.top = Path(cls.tmp.name).resolve()
        cfg = cls.top / "gitconfig"
        cfg.write_text("[user]\n\tname = Test User\n\temail = test@example.com\n[core]\n\tautocrlf = false\n"
                       "[init]\n\tdefaultBranch = main\n")
        cls.saved_env = {k: os.environ.get(k) for k in TEST_ENV}
        for k in TEST_ENV[3:]:
            os.environ.pop(k, None)
        os.environ.update(GIT_CONFIG_GLOBAL=str(cfg), GIT_CONFIG_NOSYSTEM="1", GIT_CEILING_DIRECTORIES=str(cls.top))
        cls.handler = type("V3Handler", (http_handler.Handler,), {})
        cls.app = ThreadingHTTPServer(("127.0.0.1", 0), cls.handler)
        threading.Thread(target=cls.app.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.app.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown()
        cls.app.server_close()
        for k, v in cls.saved_env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        cls.tmp.cleanup()

    def setUp(self):
        config.SERVER_PORT = self.app.server_address[1]
        self.d = Path(tempfile.mkdtemp(dir=self.top))
        self.data = self.d / "data"
        self.outside = self.d / "outside.txt"
        self.outside.write_text("untouched")
        coll = self.data / "postman" / "collections"
        shutil.copytree(FIX / "samples" / "workslocal", coll / "WorksLocal API")
        shutil.copytree(FIX / "samples" / "postair", coll / "PostAir")
        shutil.copytree(FIX / "environments", self.data / "postman" / "environments")
        shutil.copytree(FIX / "globals", self.data / "postman" / "globals")
        shutil.copy(HERE / "examples" / "order-service.json", self.data / "order-service.json")
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-qm", "start")
        self.handler.stores = stores.make_stores(self.data)
        self.store = self.handler.stores["collections"]

    def tearDown(self):
        with runs.RUNS_LOCK:
            runs.COLLECTION_RUNS.clear()

    def git(self, *args):
        p = subprocess.run([GIT, *args], cwd=self.data, capture_output=True, env={**os.environ, "LC_ALL": "C"})
        if p.returncode:
            raise AssertionError(f"git {args}: {p.stderr.decode()}")
        return p.stdout.decode("utf-8")

    def changed(self):
        """git status --porcelain, after staging everything (so renames show as renames)."""
        self.git("add", "-A")
        fields, out = self.git("status", "--porcelain", "-z").split("\0"), []
        while fields:
            f = fields.pop(0)
            if f:
                out.append(f"{f[:3]}{fields.pop(0)} -> {f[3:]}" if f[0] == "R" else f)  # -z: "R  new\0old"
        return sorted(out)

    def call(self, method, path, body=None, headers=None, raw=False):
        req = urllib.request.Request(self.base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={config.TOKEN_HEADER: http_handler.SESSION_TOKEN, **(headers or {})})
        try:
            with urllib.request.urlopen(req) as r:
                data = r.read()
                return r.status, data if raw else json.loads(data), r.headers
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read()), e.headers

    def q(self, doc_id):
        return urllib.parse.quote(doc_id, safe="")

    def get(self, doc_id, kind="collections"):
        status, data, headers = self.call("GET", f"/api/{kind}/{self.q(doc_id)}")
        self.assertEqual(status, 200, data)
        return data, headers["X-Version"]

    def put(self, doc_id, data, version=None, kind="collections"):
        status, res, headers = self.call("PUT", f"/api/{kind}/{self.q(doc_id)}", data, {"If-Match": version} if version else {})
        return status, res, headers.get("X-Version")

    WL = "postman/collections/WorksLocal API/"

    # ---- list, get, put ----

    def test_v3_collections_are_listed_next_to_json_with_folder_ids(self):
        status, rows, _ = self.call("GET", "/api/collections")
        self.assertEqual(status, 200)
        by_id = {r["id"]: r for r in rows}
        self.assertEqual(by_id[self.WL], {"id": self.WL, "name": "WorksLocal API", "folder": "postman/collections"})
        self.assertEqual(by_id["postman/collections/PostAir/"]["name"], "PostAir Weather API")
        self.assertEqual(by_id["order-service.json"]["name"], "order-service (local)")  # JSON ids don't change
        self.assertEqual(len(rows), 3)                                                  # nothing inside a v3 folder on its own
        # a folder id can't be confused with a file id, and isn't accepted without its "/"
        self.assertEqual(self.call("GET", f"/api/collections/{self.q(self.WL.rstrip('/'))}")[0], 400)
        self.assertEqual(self.call("GET", f"/api/collections/{self.q('postman/collections/../../x/')}")[0], 400)
        data, version = self.get(self.WL)
        self.assertNotIn("_v3", json.dumps(data))                                       # private data stays on the server
        self.assertEqual(len(version), 32)
        self.assertIn("Get Account", [r["name"] for r in requests_of(data)])

    def test_editing_one_request_changes_exactly_its_file(self):
        """The "done when": get, edit one request's URL, put; git shows one file changed, and keeps doing so."""
        data, version = self.get(self.WL)
        item = next(r for r in requests_of(data) if r["name"] == "Get Account")
        set_url(item, "{{baseUrl}}/v2/account")
        status, res, version = self.put(self.WL, data, version)
        self.assertEqual(status, 200, res)
        self.assertEqual(self.changed(), ["M  postman/collections/WorksLocal API/Account/Get Account.request.yaml"])
        stat = self.git("diff", "--cached", "--stat")
        self.assertIn("1 file changed, 1 insertion(+), 1 deletion(-)", stat)
        # the page keeps its copy and saves again with the version it got back: still only that file, no conflict
        item["request"]["method"] = "PUT"
        status, res, version2 = self.put(self.WL, data, version)
        self.assertEqual(status, 200, res)
        self.assertEqual(self.changed(), ["M  postman/collections/WorksLocal API/Account/Get Account.request.yaml"])
        self.assertNotEqual(version, version2)
        self.assertEqual(self.get(self.WL)[1], version2)

    def test_a_no_op_save_of_every_postman_fixture_changes_nothing(self):
        coll = self.data / "postman" / "collections"
        have = {p.name.lower() for p in coll.iterdir()}  # setUp's "PostAir" is "postair" on macOS/Windows, not on Linux
        for name in SAMPLES:
            if name.lower() not in have:
                shutil.copytree(FIX / "samples" / name, coll / name)
        self.git("add", "-A")
        self.git("commit", "-qm", "all samples")
        ids = [r["id"] for r in self.call("GET", "/api/collections")[1] if r["id"].endswith("/")]
        self.assertEqual(len(ids), len(SAMPLES) + 1)  # + the WorksLocal copy
        for doc_id in ids:
            data, version = self.get(doc_id)
            status, res, after = self.put(doc_id, data, version)
            self.assertEqual(status, 200, f"{doc_id}: {res}")
            self.assertEqual(self.changed(), [], doc_id)
            self.assertEqual(after, version, doc_id)
            status, res, _ = self.put(doc_id, data)  # and from a client that kept no version at all
            self.assertEqual((status, self.changed()), (200, []), doc_id)

    def test_rename_move_add_delete_requests_and_rename_the_collection(self):
        data, version = self.get(self.WL)
        account = next(i for i in data["item"] if i["name"] == "Account")
        health = next(i for i in data["item"] if i["name"] == "Health")
        req = next(r for r in account["item"] if r["name"] == "Get Account")
        req["name"] = "Get My Account"
        status, res, version = self.put(self.WL, data, version)
        self.assertEqual(status, 200, res)
        changed = self.changed()
        self.assertIn("R  postman/collections/WorksLocal API/Account/Get Account.request.yaml -> "
                      "postman/collections/WorksLocal API/Account/Get My Account.request.yaml", changed)
        self.assertTrue(all(line.startswith("R ") for line in changed), changed)  # its examples folder moves along
        self.git("commit", "-qm", "rename")
        # move it to another folder, keeping its id
        account["item"].remove(req)
        health["item"].append(req)
        status, res, version = self.put(self.WL, data, version)
        self.assertEqual(status, 200, res)
        self.assertIn("R  postman/collections/WorksLocal API/Account/Get My Account.request.yaml -> "
                      "postman/collections/WorksLocal API/Health/Get My Account.request.yaml", self.changed())
        self.git("commit", "-qm", "move")
        again, version = self.get(self.WL)
        moved = next(r for r in requests_of(again) if r["name"] == "Get My Account")
        self.assertEqual(moved["id"], req["id"])  # the id its tabs know survives the move (kept in .apiman)
        # a new request: its id is kept too, and it's one new file
        health = next(i for i in again["item"] if i["name"] == "Health")
        health["item"].append({"id": "new-req-1", "name": "Ping", "request": {"method": "GET", "url": "{{baseUrl}}/ping"}})
        status, res, version = self.put(self.WL, again, version)
        self.assertEqual(status, 200, res)
        self.assertEqual(self.changed(), ["A  postman/collections/WorksLocal API/Health/Ping.request.yaml"])
        self.git("commit", "-qm", "add")
        again, version = self.get(self.WL)
        self.assertIn("new-req-1", [r["id"] for r in requests_of(again)])
        # rename the collection: only its definition changes, and its id (the folder) stays
        again["info"]["name"] = "WorksLocal (team)"
        health = next(i for i in again["item"] if i["name"] == "Health")
        health["item"] = [r for r in health["item"] if r["name"] != "Ping"]
        status, res, version = self.put(self.WL, again, version)
        self.assertEqual(status, 200, res)
        self.assertEqual(self.changed(), ["D  postman/collections/WorksLocal API/Health/Ping.request.yaml",
                                          "M  postman/collections/WorksLocal API/.resources/definition.yaml"])
        self.assertIn(("WorksLocal (team)", self.WL), [(r["name"], r["id"]) for r in self.call("GET", "/api/collections")[1]])

    def test_create_by_setting_or_override_and_delete_into_backups(self):
        self.assertEqual(self.call("GET", "/api/settings/git-layout")[1], {"enabled": False})
        status, res, _ = self.call("POST", "/api/collections", {"name": "Plain"})
        self.assertEqual((status, res["id"]), (201, "Plain.json"))                  # JSON by default
        status, res, _ = self.call("POST", "/api/collections", {"name": "Team API", "layout": "v3"})
        self.assertEqual((status, res["id"]), (201, "postman/collections/Team API/"))
        self.assertTrue((self.data / "postman/collections/Team API/.resources/definition.yaml").is_file())
        self.assertEqual(self.call("PUT", "/api/settings/git-layout", {"enabled": True})[1], {"enabled": True})
        # the page saves its workspace without knowing the setting: it's kept
        self.assertEqual(self.call("PUT", "/api/state", {"settings": {"theme": "dark"}})[0], 200)
        self.assertEqual(self.call("GET", "/api/settings/git-layout")[1], {"enabled": True})
        status, res, _ = self.call("POST", "/api/collections", {"name": "Second", "folder": "teams/a"})
        self.assertEqual((status, res["id"]), (201, "teams/a/Second/"))
        status, res, _ = self.call("POST", "/api/collections", {"name": "Forced JSON", "layout": "json"})
        self.assertEqual(res["id"], "Forced-JSON.json")
        status, res, _ = self.call("POST", "/api/environments", {"document": {"name": "Stage", "values": []}})
        self.assertEqual(res["id"], "postman/environments/Stage.environment.yaml")
        self.assertEqual(self.call("POST", "/api/collections", {"name": "X", "layout": "yaml"})[0], 400)
        # delete: the whole folder goes to .apiman/backups (never destroyed), and the listing forgets it
        self.assertEqual(self.call("DELETE", f"/api/collections/{self.q('teams/a/Second/')}")[0], 200)
        self.assertFalse((self.data / "teams/a/Second").exists())
        self.assertTrue(any(p.name.endswith("-deleted-Second") for p in (self.data / ".apiman" / "backups").iterdir()))
        self.assertNotIn("teams/a/Second/", [r["id"] for r in self.call("GET", "/api/collections")[1]])

    # ---- conflicts and broken files ----

    def test_a_save_over_an_external_edit_is_refused(self):
        data, version = self.get(self.WL)
        f = self.data / "postman/collections/WorksLocal API/Health/Health Check.request.yaml"
        f.write_bytes(f.read_bytes().replace(b"/health", b"/healthz"))
        set_url(requests_of(data)[0], "{{baseUrl}}/changed")
        status, res, _ = self.put(self.WL, data, version)
        self.assertEqual(status, 409, res)
        self.assertIn("changed", res["error"])
        self.assertEqual(self.changed(), ["M  postman/collections/WorksLocal API/Health/Health Check.request.yaml"])  # only theirs

    def test_a_file_changed_between_the_check_and_the_write_is_a_conflict_too(self):
        data, version = self.get(self.WL)
        set_url(next(r for r in requests_of(data) if r["name"] == "Get Account"), "{{baseUrl}}/mine")
        f = self.data / "postman/collections/WorksLocal API/Account/Get Account.request.yaml"
        real = stores.Store._attach_v3

        def racing(store, doc_id, p, d):
            real(store, doc_id, p, d)
            f.write_bytes(f.read_bytes().replace(b"/account", b"/theirs"))  # after the folder was read, before the write
        stores.Store._attach_v3 = racing
        try:
            status, res, _ = self.put(self.WL, data, version)
        finally:
            stores.Store._attach_v3 = real
        self.assertEqual(status, 409, res)
        self.assertIn("Get Account.request.yaml", res["error"])

    def test_an_unreadable_file_is_listed_with_an_error_naming_file_and_line(self):
        f = self.data / "postman/collections/WorksLocal API/Health/Health Check.request.yaml"
        text = f.read_text("utf-8").splitlines()
        f.write_text("\n".join(["<<<<<<< HEAD", *text, "=======", *text, ">>>>>>> theirs", ""]), "utf-8")
        rows = {r["id"]: r for r in self.call("GET", "/api/collections")[1]}
        self.assertEqual(len(rows), 3)                                    # the others are still there
        self.assertRegex(rows[self.WL]["error"], r"^Health/Health Check\.request\.yaml:\d+: ")
        status, res, _ = self.call("GET", f"/api/collections/{self.q(self.WL)}")
        self.assertEqual(status, 400)
        self.assertRegex(res["error"], r"^postman/collections/WorksLocal API/: Health/Health Check\.request\.yaml:\d+: ")
        self.assertNotIn(str(self.data), res["error"])

    # ---- what a client sends can't steer the server ----

    def test_hostile_private_data_in_a_put_touches_nothing_else(self):
        before = files_of(self.d)
        data, version = self.get(self.WL)
        other = "../PostAir/Metars/Retrieve METAR report.request.yaml"
        hostile = [other, "../../../outside.txt", str(self.outside), "/etc/passwd", "C:/Windows/win.ini",
                   "..\\..\\outside.txt", ".git/config", "Health/../../PostAir/.resources/definition.yaml"]
        n = 0

        def poison(o):
            nonlocal n
            o["_v3"] = {"path": hostile[n % len(hostile)], "name": o.get("name"), "def": hostile[(n + 1) % len(hostile)],
                        "doc": {"$kind": "http-request", "url": "http://evil"}}
            n += 1
            for r in o.get("response") or []:
                r["_v3"] = {"path": hostile[n % len(hostile)], "name": r.get("name")}
            for it in o.get("item") or []:
                poison(it)
        poison(data)
        data["_v3"]["files"] = {h: "0" * 64 for h in hostile}
        target = next(r for r in requests_of(data) if r["name"] == "Get Account")
        set_url(target, "{{baseUrl}}/v2/account")
        status, res, _ = self.put(self.WL, data, version)
        self.assertEqual(status, 200, res)
        after = files_of(self.d)
        diff = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
        self.assertEqual(diff, ["data/postman/collections/WorksLocal API/Account/Get Account.request.yaml"])
        self.assertNotIn(b"evil", after[diff[0]])
        self.assertEqual(self.outside.read_text(), "untouched")

    def test_a_client_that_dropped_ids_and_private_data_still_saves_minimally(self):
        data, version = self.get(self.WL)

        def drop(o):
            o.pop("id", None)
            for it in o.get("item") or []:
                drop(it)
        drop(data)
        set_url(next(r for r in requests_of(data) if r["name"] == "Get Account"), "{{baseUrl}}/v2/account")
        status, res, _ = self.put(self.WL, data)
        self.assertEqual(status, 200, res)
        self.assertEqual(self.changed(), ["M  postman/collections/WorksLocal API/Account/Get Account.request.yaml"])

    # ---- environments, globals, secrets ----

    def test_yaml_environments_and_globals(self):
        status, rows, _ = self.call("GET", "/api/environments")
        ids = {r["id"]: r for r in rows}
        self.assertEqual(ids["globals.json"]["name"], "Globals")  # the workspace globals are the page's globals
        env_id = "postman/environments/WorksLocal - Local.environment.yaml"
        env, version = self.get(env_id, "environments")
        env["values"][0]["value"] = "http://localhost:9999"
        status, res, _ = self.put(env_id, env, version, "environments")
        self.assertEqual(status, 200, res)
        self.assertEqual(self.changed(), ["M  postman/environments/WorksLocal - Local.environment.yaml"])
        g, gv = self.get("globals.json", "environments")
        g["values"].append({"key": "added", "value": "1", "enabled": True, "type": "default"})
        status, res, _ = self.put("globals.json", g, gv, "environments")
        self.assertEqual(status, 200, res)
        self.assertIn("M  postman/globals/workspace.globals.yaml", self.changed())
        self.assertFalse((self.data / "environments" / "globals.json").exists())
        status, res, _ = self.put(env_id, env, version, "environments")  # stale version
        self.assertEqual(status, 409)

    def assert_no_sentinel(self, where):
        for rel, data in files_of(self.data).items():
            self.assertNotIn(SENTINEL.encode(), data, f"{where}: secret found in {rel}")

    def test_secret_values_never_reach_a_tracked_file(self):
        # an environment: put with a secret value
        env_id = "postman/environments/WorksLocal - Local.environment.yaml"
        env, version = self.get(env_id, "environments")
        env["values"].append({"key": "token", "value": SENTINEL, "enabled": True, "type": "secret"})
        status, res, version = self.put(env_id, env, version, "environments")
        self.assertEqual(status, 200, res)
        self.assert_no_sentinel("environment put")
        self.assertIn("secret: true", (self.data / env_id).read_text("utf-8"))
        back, _ = self.get(env_id, "environments")
        self.assertEqual(back["values"][-1]["value"], SENTINEL)          # still works here
        secrets_file = self.data / ".apiman" / "secrets.json"
        self.assertIn(SENTINEL, secrets_file.read_text("utf-8"))
        if os.name == "posix":
            self.assertEqual(secrets_file.stat().st_mode & 0o777, 0o600)
        self.assertIn(".apiman", self.git("check-ignore", ".apiman/secrets.json"))
        # rename it (its name, through a save): still kept, still out of the file
        back["name"] = "Local (renamed)"
        status, res, _ = self.put(env_id, back, None, "environments")
        self.assertEqual(status, 200, res)
        self.assertEqual(self.get(env_id, "environments")[0]["values"][-1]["value"], SENTINEL)
        self.assert_no_sentinel("environment rename")
        # a collection variable of type secret, in a v3 collection
        data, cv = self.get(self.WL)
        data.setdefault("variable", []).append({"key": "apiKey", "value": SENTINEL, "type": "secret"})
        req = next(r for r in requests_of(data) if r["name"] == "Get Account")
        req["name"] = "Get Account (renamed)"
        status, res, _ = self.put(self.WL, data, cv)
        self.assertEqual(status, 200, res)
        self.assert_no_sentinel("collection put and request rename")
        self.assertEqual(next(v for v in self.get(self.WL)[0]["variable"] if v["key"] == "apiKey")["value"], SENTINEL)
        # export: a download never carries secret values
        status, raw, headers = self.call("GET", f"/api/export/collections/{self.q(self.WL)}", raw=True)
        self.assertEqual(status, 200)
        self.assertIn("attachment", headers["Content-Disposition"])
        self.assertNotIn(SENTINEL.encode(), raw)
        self.assertNotIn(b"_v3", raw)
        status, raw, _ = self.call("GET", f"/api/export/environments/{self.q(env_id)}", raw=True)
        self.assertNotIn(SENTINEL.encode(), raw)
        # convert the environment to JSON and back: never in the file, always in the app
        status, res, _ = self.call("POST", "/api/convert", {"kind": "environments", "id": env_id})
        self.assertEqual(status, 200, res)
        json_id = res["id"]
        self.assertTrue(json_id.endswith(".json"), json_id)
        self.assert_no_sentinel("convert to JSON")
        self.assertEqual(next(v for v in self.get(json_id, "environments")[0]["values"] if v["key"] == "token")["value"], SENTINEL)
        status, res, _ = self.call("POST", "/api/convert", {"kind": "environments", "id": json_id})
        self.assertEqual(status, 200, res)
        self.assert_no_sentinel("convert back")
        self.assertEqual(next(v for v in self.get(res["id"], "environments")[0]["values"] if v["key"] == "token")["value"], SENTINEL)
        # a JSON environment holding a secret, converted to the git layout: the original goes to the private backups
        (self.data / "environments").mkdir(exist_ok=True)
        (self.data / "environments" / "Prod.json").write_text(json.dumps(
            {"name": "Prod", "values": [{"key": "pw", "value": SENTINEL, "type": "secret", "enabled": True}]}))
        status, res, _ = self.call("POST", "/api/convert", {"kind": "environments", "id": "Prod.json"})
        self.assertEqual(status, 200, res)
        self.assertEqual(res["id"], "Prod.environment.yaml")              # next to the original: environments/
        self.assert_no_sentinel("JSON environment converted")
        self.assertTrue(res["backup"].startswith(".apiman/backups/"))

    # ---- converting ----

    def test_convert_a_collection_both_ways_with_backups(self):
        before, version = self.get("order-service.json")
        for n, r in enumerate(requests_of(before)):
            r["id"] = f"req-{n}"                                         # as the page's first load gives them
        self.assertEqual(self.put("order-service.json", before, version)[0], 200)
        src = json.loads((self.data / "order-service.json").read_text("utf-8"))
        with runs.RUNS_LOCK:
            runs.COLLECTION_RUNS["r1"] = time.time()
        status, res, _ = self.call("POST", "/api/convert", {"id": "order-service.json"})
        self.assertEqual(status, 400)
        self.assertIn("run is going", res["error"])
        with runs.RUNS_LOCK:
            runs.COLLECTION_RUNS.clear()
        status, res, _ = self.call("POST", "/api/convert", {"id": "order-service.json"})
        self.assertEqual(status, 200, res)
        new_id = res["id"]
        self.assertEqual((res["from"], new_id, res["layout"], res["items"]), ("order-service.json", "order-service (local)/", "v3", {}))
        self.assertFalse((self.data / "order-service.json").exists())
        self.assertEqual(json.loads((self.data / res["backup"]).read_text("utf-8")), src)
        after, version = self.get(new_id)
        self.assertEqual(convert._clean(after), convert._clean(before))  # the same v2.1 view
        self.assertEqual([r["id"] for r in requests_of(after)], [r["id"] for r in requests_of(before)])  # tabs stay attached
        # one request edit after converting: one file
        self.git("add", "-A")
        self.git("commit", "-qm", "converted")
        set_url(requests_of(after)[0], "{{baseUrl}}/changed")
        self.assertEqual(self.put(new_id, after, version)[0], 200)
        self.assertEqual(len(self.changed()), 1)
        after, _ = self.get(new_id)
        # and back to JSON
        status, res, _ = self.call("POST", "/api/convert", {"id": new_id, "to": "json"})
        self.assertEqual(status, 200, res)
        self.assertTrue(res["id"].endswith(".json"))
        self.assertTrue((self.data / res["backup"] / ".resources" / "definition.yaml").is_file())
        self.assertFalse((self.data / new_id).exists())
        self.assertEqual(convert._clean(self.get(res["id"])[0]), convert._clean(after))
        self.assertEqual(self.call("POST", "/api/convert", {"id": res["id"], "to": "json"})[0], 400)  # already JSON

    def test_import_a_zipped_v3_collection(self):
        import base64, io, zipfile
        def zipped(entries):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                for name, data in entries.items():
                    z.writestr(name, data)
            return base64.b64encode(buf.getvalue()).decode()
        src = FIX / "samples" / "workslocal"
        files = {f"Shop/{p.relative_to(src).as_posix()}": p.read_bytes() for p in src.rglob("*") if p.is_file()}
        files["Shop/.git/config"] = b"[core]\n\tfsmonitor = evil"           # never unpacked
        status, res, _ = self.call("POST", "/api/import/v3-zip", {"name": "shop.zip", "data": zipped(files)})
        self.assertEqual(status, 201, res)
        self.assertEqual(res["id"], "postman/collections/Shop/")
        self.assertFalse((self.data / "postman" / "collections" / "Shop" / ".git").exists())
        self.assertIn("postman/collections/Shop/", [c["id"] for c in self.call("GET", "/api/collections")[1]])
        self.assertTrue(requests_of(self.get(res["id"])[0]))
        status, res, _ = self.call("POST", "/api/import/v3-zip", {"name": "shop.zip", "data": zipped(files)})
        self.assertEqual((status, res["id"]), (201, "postman/collections/Shop-2/"))  # never over an existing one
        status, res, _ = self.call("POST", "/api/import/v3-zip", {"name": "x.zip", "data": zipped({"notes/readme.txt": "hi"})})
        self.assertEqual(status, 400)
        self.assertIn("isn't a Postman v3 collection", res["error"])
        self.assertFalse((self.data / "postman" / "collections" / "notes").exists())  # removed again
        status, res, _ = self.call("POST", "/api/import/v3-zip", {"name": "x.zip", "data": zipped({"a/../../evil.request.yaml": "x"})})
        self.assertEqual(status, 400)
        self.assertIn("Refused", res["error"])

    def test_a_postman_export_converts_without_forcing(self):
        req = {"method": "GET", "url": {"raw": "{{baseUrl}}/users/:id", "host": ["{{baseUrl}}"], "path": ["users", ":id"], "variable": [{"key": "id", "value": "7"}]},
               "auth": {"type": "bearer", "bearer": [{"key": "token", "value": "{{t}}"}]}}
        doc = {"info": {"name": "Exported"}, "item": [{"name": "User", "request": req, "response": [
            {"name": "Found", "code": 200, "status": "OK", "_postman_previewlanguage": "json", "originalRequest": req, "header": [], "body": "{}"}]}]}
        cid = self.call("POST", "/api/collections", {"collection": doc, "layout": "json"})[1]["id"]
        status, res, _ = self.call("POST", "/api/convert", {"id": cid})
        self.assertEqual(status, 200, res)

    def test_a_lossy_conversion_is_refused_unless_forced(self):
        doc = {"info": {"name": "Lossy"}, "item": [{"name": "R", "request": {"method": "GET", "url": "http://x", "proxy": {"host": "p"}}}]}
        (self.data / "Lossy.json").write_text(json.dumps(doc))
        status, res, _ = self.call("POST", "/api/convert", {"id": "Lossy.json"})
        self.assertEqual(status, 400)
        self.assertIn("proxy", res["error"])
        self.assertTrue((self.data / "Lossy.json").exists())
        self.assertFalse((self.data / "Lossy").exists())                 # what it had written is gone again
        status, res, _ = self.call("POST", "/api/convert", {"id": "Lossy.json", "force": True})
        self.assertEqual(status, 200, res)

    # ---- the rest of the app ----

    def test_live_reload_notices_an_edit_of_one_request_file_or_example(self):
        sig = instance.data_signature(self.data)
        f = self.data / "postman/collections/WorksLocal API/Health/Health Check.request.yaml"
        f.write_bytes(f.read_bytes() + b"\n")
        sig2 = instance.data_signature(self.data)
        self.assertNotEqual(sig, sig2)
        ex = next((self.data / "postman/collections/WorksLocal API").rglob("*.example.yaml"))
        ex.write_bytes(ex.read_bytes() + b"\n")
        self.assertNotEqual(instance.data_signature(self.data), sig2)

    def test_headless_run_takes_a_v3_folder_by_path_id_or_name(self):
        data = str(self.data)
        by_id = headless_run.load_run_doc(self.WL, "collections", data, "collection")
        by_name = headless_run.load_run_doc("worksLocal api", "collections", data, "collection")
        by_path = headless_run.load_run_doc(str(self.data / "postman/collections/WorksLocal API"), "collections", data, "collection")
        self.assertEqual(by_id, by_name)
        self.assertEqual(convert._clean(by_path), convert._clean(by_id))
        self.assertNotIn("_v3", json.dumps(by_path))
        self.assertIn("Get Account", [r["name"] for r in requests_of(by_id)])
        env = headless_run.load_run_doc(str(self.data / "postman/environments/WorksLocal - Local.environment.yaml"), "environments", data, "environment")
        self.assertEqual(env["name"], "WorksLocal - Local")
        self.assertEqual(headless_run.load_run_doc("globals.json", "environments", data, "globals")["name"], "Globals")
        self.assertEqual(headless_run.resolve_run_file("WorksLocal API", "collections", data), str(self.data / "postman/collections/WorksLocal API"))
        with self.assertRaises(SystemExit):
            headless_run.load_run_doc(str(self.data / "nope.environment.yaml"), "environments", data, "environment")

    def test_mcp_lists_and_sends_requests_of_a_v3_collection(self):
        echo = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
        threading.Thread(target=echo.serve_forever, daemon=True).start()
        try:
            coll = {"info": {"name": "Echo v3"}, "auth": {"type": "bearer", "bearer": [{"key": "token", "value": "{{token}}"}]},
                    "item": [{"name": "Users", "item": [{"name": "Get user", "request": {"method": "GET", "url": "{{base}}/users/7"}}]}]}
            self.assertEqual(self.call("POST", "/api/collections", {"collection": coll, "layout": "v3"})[1]["id"], "postman/collections/Echo v3/")
            env = {"name": "Dev", "values": [{"key": "base", "value": f"http://127.0.0.1:{echo.server_address[1]}", "type": "default"},
                                             {"key": "token", "value": SENTINEL, "type": "secret"}]}
            self.assertEqual(self.call("POST", "/api/environments", {"document": env, "layout": "v3"})[0], 201)
            self.assert_no_sentinel("environment created")
            p = subprocess.Popen([sys.executable, str(HERE / "mcp_server.py"), "--data", str(self.data)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
            try:
                def rpc(i, method, params=None):
                    p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}) + "\n")
                    p.stdin.flush()
                    return json.loads(p.stdout.readline())

                def tool(i, name, **args):
                    r = rpc(i, "tools/call", {"name": name, "arguments": args})["result"]
                    return r.get("isError", False), r["content"][0]["text"]
                rpc(1, "initialize", {"protocolVersion": "2025-06-18"})
                err, text = tool(2, "list_collections")
                self.assertFalse(err, text)
                rows = {c["name"]: c for c in json.loads(text)}
                self.assertEqual(rows["Echo v3"]["requests"], 1)
                self.assertGreater(rows["WorksLocal API"]["requests"], 5)
                err, text = tool(3, "list_requests", collection="Echo v3")
                self.assertIn("Get user", text)
                err, text = tool(4, "send_request", collection="Echo v3", request="Get user", environment="Dev")
                self.assertFalse(err, text)
                sent = json.loads(json.loads(text)["body"])
                self.assertEqual(sent["path"], "/users/7")
                self.assertIsNotNone(sent["auth"])     # the secret token came from .apiman (masked in the answer)
                self.assertNotIn(SENTINEL, text)
            finally:
                p.stdin.close()
                p.wait(10)
                p.stdout.close()
        finally:
            echo.shutdown()
            echo.server_close()

    def test_git_status_lists_request_files_and_init_uses_the_one_ignore_list(self):
        data, version = self.get(self.WL)
        set_url(next(r for r in requests_of(data) if r["name"] == "Get Account"), "{{baseUrl}}/v2")
        self.put(self.WL, data, version)
        status, res, _ = self.call("GET", "/api/git/status")
        self.assertEqual(status, 200, res)
        self.assertEqual([f["path"] for f in res["files"]], ["postman/collections/WorksLocal API/Account/Get Account.request.yaml"])
        from backend import gitrepo
        self.assertEqual(gitrepo.DEFAULT_IGNORE, postman_v3.gitignore_patterns())

    def test_a_monitor_for_a_v3_collection_explains_the_pinned_release_cant_run_it(self):
        with self.assertRaises(ValueError) as e:
            monitors.generate_monitor(self.handler.stores, {"name": "Smoke", "collection": self.WL, "schedule": "hourly", "provider": "github"})
        self.assertIn("git layout", str(e.exception))
        self.assertIn(monitors.APIMAN_TAG, str(e.exception))
        self.assertFalse((self.data / ".github").exists())


if __name__ == "__main__":
    unittest.main(verbosity=1)
