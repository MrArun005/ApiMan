"""The local HTTP server's request handler: who may call it (Host, Origin, Sec-Fetch-Site, the session token),
static files, and the /api routes, which call into the other modules."""
import base64
import concurrent.futures
import hmac
import json
import os
import re
import secrets
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import updater

from . import config, convert, demo, docs, gitrepo, hosting, instance, mock, monitors, netconfig, runs, streams
from .apps import app_check, app_scan
from .collection_runs import MAX_RUN_EVENTS_POST, collection_run_events, collection_run_start
from .config import FROZEN, HERE, TOKEN_HEADER
from .mcp import http as mcp_http
from .ai import routes as ai_routes
from .instance import DESKTOP_CONFIG, data_signature, drop_instance, instance_proof, write_instance
from .proxy import CookieStore, send
from .robot_projects import MAX_DATA_FILE, robot_dashboard, robot_data_file, robot_import_zip, robot_link, robot_project, robot_projects
from .robot_runner import robot_start
from .runs import RunBusy, robot_events_since, robot_run_dir, robot_run_file, robot_runs, robot_stop, run_going
from .stores import MAX_STATE, SCHEMA_V21, Conflict, StateStore, make_stores

MAX_REQUEST = 50 * 1024 * 1024    # what the browser may send us
# A fresh secret per launch. It's written only into ApiMan's own page and required on every /api call,
# so other websites in your browser and requests ApiMan itself proxies can't use the API. (Local programs
# running as you can read the page, but they can already read your collection files directly.)
SESSION_TOKEN = secrets.token_urlsafe(32)
RUN_JOB = None      # `server.py run`: what the headless page should run
RUN_EVENTS = None   # ...and the queue its results come back on
RUN_EVENT_LIMIT = 2 * config.MAX_REPORT  # one run event on the wire (JSON escaping can grow the report)


STATIC = {"/": ("index.html", "text/html"), "/index.html": ("index.html", "text/html"),
          "/app.css": ("app.css", "text/css"),
          "/fonts/Geist-Variable.woff2": ("fonts/Geist-Variable.woff2", "font/woff2"),
          "/fonts/GeistMono-Variable.woff2": ("fonts/GeistMono-Variable.woff2", "font/woff2"),
          "/vendor/codemirror.js": ("vendor/codemirror.js", "text/javascript"),
          "/vendor/codemirror.css": ("vendor/codemirror.css", "text/css"),
          "/oauth-callback.html": ("oauth-callback.html", "text/html")}
JS_MODULE_RE = re.compile(r"/js/([A-Za-z0-9_-]+)\.js")
# ReportWright (vendor/reportwright): its bundle and fonts, loaded only when a report is made
REPORTWRIGHT_RE = re.compile(r"/vendor/reportwright/(reportwright\.js|fonts/[A-Za-z0-9_-]+\.(?:ttf|wasm|txt))")
REPORTWRIGHT_TYPES = {".js": "text/javascript", ".ttf": "font/ttf", ".wasm": "application/wasm", ".txt": "text/plain; charset=utf-8"}  # GET /js/<name>.js: served from js/ next to index.html
# The OAuth 2.0 provider redirects the sign-in popup here from its own site, so this one page accepts cross-site
# navigations. It holds no data and no session token; it only hands the code to the ApiMan tab that asked for it.
OAUTH_CALLBACK = "/oauth-callback.html"


class TooLarge(ValueError):
    pass


class AppServer(ThreadingHTTPServer):
    request_queue_size = 128  # the page fetches its ES modules (js/*.js) in parallel; the default backlog of 5 resets connections


UPDATER = updater.Updater() if FROZEN else None  # no network here: reads the app's version and where it is installed


def quit_app():
    """Ends this process so the update helper can swap the app and start the new version."""
    try:
        import desktop
        desktop.quit()  # closes every window: desktop.run() returns and main() cleans up
    except Exception:
        pass
    threading.Timer(5, lambda: os._exit(0)).start()  # whatever happens, this process must end: the helper waits for it


class Handler(BaseHTTPRequestHandler):
    stores = None  # set in main()
    timeout = 30   # seconds a client may stall mid-request

    # ---- safety: this server can reach your VPN, so only our own page may talk to it ----
    def allowed(self):
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host") not in hosts:  # blocks DNS-rebinding attacks
            return False
        if self.command == "GET" and urllib.parse.urlparse(self.path).path == OAUTH_CALLBACK:
            return True  # a provider's redirect arrives as a cross-site navigation
        origin = self.headers.get("Origin")
        # Blocks other websites in your browser from using this as a proxy into your network.
        if not (origin is None or origin in {f"http://{h}" for h in hosts}):
            return False
        # Browsers label cross-site requests (<script>, <img>, links) even when they carry no Origin.
        site = self.headers.get("Sec-Fetch-Site")
        return site in (None, "same-origin", "none")

    def route(self, method):
        if not self.allowed():
            return self.reply(403, {"error": "Forbidden"})
        path = urllib.parse.urlparse(self.path).path
        if method == "GET" and path == "/api/instance":  # a second launch asking "is this ApiMan?": answers a challenge, reveals nothing
            nonce = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("nonce", [""])[0]
            if not re.fullmatch(r"[0-9a-f]{32}", nonce):
                return self.reply(400, {"error": "Bad nonce"})
            return self.reply(200, {"proof": instance_proof(instance.INSTANCE_SECRET, nonce)})
        if path.startswith("/api/") and not hmac.compare_digest(self.headers.get(TOKEN_HEADER, ""), SESSION_TOKEN):
            return self.reply(403, {"error": "Forbidden"})
        if path == mcp_http.product.HTTP_PATH:  # MCP for AI apps (backend/mcp/http.py): its own bearer token, not the page's
            return mcp_http.handle(self, method)
        try:
            if method == "GET" and path in STATIC:
                name, ctype = STATIC[path]
                return self.reply_file(HERE / name, ctype)
            if method == "GET" and path.startswith("/vendor/reportwright/"):
                m = REPORTWRIGHT_RE.fullmatch(path)
                f = HERE / "vendor" / "reportwright" / m.group(1) if m else None
                if not f or not f.is_file():
                    return self.reply(404, {"error": "Not found"})
                return self.reply_file(f, REPORTWRIGHT_TYPES[f.suffix])
            if method == "GET" and path.startswith("/js/"):  # the page's ES modules: one plain name, nothing below js/
                m = JS_MODULE_RE.fullmatch(path)
                if not m or not (HERE / "js" / f"{m.group(1)}.js").is_file():
                    return self.reply(404, {"error": "Not found"})
                return self.reply_file(HERE / "js" / f"{m.group(1)}.js", "text/javascript")
            if method == "GET" and path == "/api/info":
                return self.reply(200, {"dataDir": str(self.stores["collections"].root), **({"run": RUN_JOB} if RUN_JOB else {})})
            if method == "POST" and path == "/api/run-event" and RUN_EVENTS is not None:  # only while `server.py run` runs
                ev = self.read_json(RUN_EVENT_LIMIT)  # room for a MAX_REPORT report after JSON escaping
                if not isinstance(ev, dict):
                    raise ValueError("Invalid run event")
                RUN_EVENTS.put(ev)
                return self.reply(200, {"ok": True})
            if method == "POST" and path == "/api/send":
                return self.reply(200, send(self.read_json(), self.stores["collections"].root))
            m = re.match(r"^/api/stream/([0-9a-f]{16})(/stop)?$", path)  # a streaming response's events (backend/streams.py)
            if m and method == "GET" and not m.group(2):
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                start = int((q.get("from") or ["0"])[0] or 0) if (q.get("from") or ["0"])[0].isdigit() else 0
                return self.reply(200, streams.get(m.group(1)).since(start))
            if m and method == "POST" and m.group(2):
                self.read_json()
                streams.get(m.group(1)).stop()
                return self.reply(200, {"ok": True})
            if method == "GET" and path == "/api/changes":
                return self.reply(200, {"sig": data_signature(self.stores["collections"].root)})
            if path == "/api/update" or path.startswith("/api/update/"):
                return self.update_route(method, path)
            if method == "POST" and path == "/api/data-folder":
                return self.reply(200, switch_data_folder(self.read_json()))
            if path == "/api/cookies":
                root = self.stores["collections"].root
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                one = lambda k: (q.get(k) or [None])[0]
                if method == "GET":
                    return self.reply(200, CookieStore.list(root))
                if method == "DELETE":
                    CookieStore.delete(root, one("domain"), one("path"), one("name"))
                    return self.reply(200, {"ok": True})
                if method == "PUT":
                    CookieStore.set(root, self.read_json())
                    return self.reply(200, {"ok": True})
            if path == "/api/state" and method in ("GET", "PUT"):
                state = StateStore(self.stores["collections"].root)
                if method == "GET":
                    return self.reply(200, {"state": state.get()})
                state.put(self.read_json(MAX_STATE))
                return self.reply(200, {"ok": True})
            if path.startswith("/api/robot/"):
                return self.robot_route(method, path)
            if path == "/api/git" or path.startswith("/api/git/"):
                return self.git_errors(self.git_route, method, path)
            if path.startswith("/api/hosting/"):
                return self.git_errors(self.hosting_route, method, path)
            if path == "/api/monitors" or path.startswith("/api/monitors/"):
                return self.monitors_route(method, path)
            if path == "/api/mcp" or path.startswith("/api/mcp/"):  # the MCP token and AI apps (backend/mcp/http.py)
                return mcp_http.api(self, method, path)
            if path.startswith("/api/ai/"):  # AI providers, keys, models and chat (backend/ai/)
                return ai_routes.api(self, method, path)
            if path == "/api/docs/status" and method == "POST":  # which collections have a saved page, and its fingerprint
                body = self.read_json()
                if not isinstance(body, dict):
                    raise ValueError("Invalid request body")
                return self.reply(200, docs.docs_status(self.stores["collections"].root, body.get("names")))
            if path == "/api/docs/save" and method == "POST":  # collection docs into docs/ (backend/docs.py)
                body = self.read_json()
                if not isinstance(body, dict):
                    raise ValueError("Invalid request body")
                return self.reply(200, docs.save_docs(self.stores["collections"].root, body.get("name"), body.get("html")))
            if path == "/api/demo" and method == "POST":  # the demo shop and its samples (backend/demo.py)
                return self.reply(200, demo.create(self.stores))
            if path == "/api/mocks" and method == "GET":  # mock servers (backend/mock.py)
                return self.reply(200, mock.list_mocks())
            if path == "/api/mocks/one" and method == "POST":
                body = self.read_json()
                return self.reply(200, mock.get(str((body or {}).get("id") or "")))
            if path == "/api/mocks/start" and method == "POST":
                body = self.read_json()
                if not isinstance(body, dict) or not isinstance(body.get("id"), str):
                    raise ValueError('Send {"id": a collection id, "port"?, "delay"?}.')
                return self.reply(200, mock.start(self.stores["collections"], body["id"], body.get("port") or 0, body.get("delay") or 0))
            if path == "/api/mocks/stop" and method == "POST":
                body = self.read_json()
                return self.reply(200, mock.stop(str((body or {}).get("id") or "")))
            if method == "POST" and path == "/api/import/v3-zip":  # a zipped v3 collection folder (backend/convert.py)
                body = self.read_json()
                if not isinstance(body, dict) or not isinstance(body.get("data"), str):
                    raise ValueError("Invalid request body")
                return self.reply(201, convert.import_v3_zip(self.stores, body.get("name"), base64.b64decode(body["data"], validate=True)))
            if method == "POST" and path == "/api/convert":  # JSON <-> git layout (backend/convert.py)
                res = convert.convert(self.stores, self.read_json())
                if res.get("kind") == "collections":  # its mock server follows the new id, on the same port
                    kept = mock.rekey(res.get("from"), res.get("id"))
                    if kept:
                        try:
                            mock.start(self.stores["collections"], res["id"], kept[0], kept[1])
                        except (OSError, ValueError):
                            pass
                return self.reply(200, res)
            m = re.match(r"^/api/export/(collections|environments)/(.+)$", path)
            if m and method == "GET":
                name, data = convert.export(self.stores, m.group(1), urllib.parse.unquote(m.group(2)))
                return self.reply_bytes(data, "application/json; charset=utf-8",
                                        {"Content-Disposition": f"attachment; filename*=UTF-8''{urllib.parse.quote(name)}"})
            if path == "/api/settings/network" and method in ("GET", "PUT"):  # certificates and proxy (backend/netconfig.py)
                root = self.stores["collections"].root
                return self.reply(200, netconfig.save(root, self.read_json()) if method == "PUT" else netconfig.public(root))
            if path == "/api/settings/git-layout" and method in ("GET", "PUT"):  # new collections use the git layout
                state = StateStore(self.stores["collections"].root)
                if method == "PUT":
                    body = self.read_json()
                    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
                        raise ValueError('Send {"enabled": true or false}.')
                    state.set_git_layout(body["enabled"])
                return self.reply(200, {"enabled": state.git_layout()})
            m = re.match(r"^/api/(collections|environments)(?:/(.+))?$", path)
            if m:
                store, doc_id = self.stores[m.group(1)], m.group(2) and urllib.parse.unquote(m.group(2))
                if doc_id is None and method == "GET":
                    return self.reply(200, store.list())
                if doc_id is None and method == "POST":
                    body = self.read_json()
                    if not isinstance(body, dict):
                        raise ValueError("Invalid request body")
                    data = body.get("collection") or body.get("document") or {
                        "info": {"name": body.get("name") or "New collection", "schema": SCHEMA_V21}, "item": []}
                    layout = body.get("layout")  # "v3" (the git layout) or "json"; default: the setting
                    if layout not in (None, "v3", "json"):
                        raise ValueError('layout must be "v3" or "json".')
                    if layout is None:
                        layout = "v3" if StateStore(self.stores["collections"].root).git_layout() else "json"
                    return self.reply(201, {"id": store.create(data, body.get("folder"), layout)})
                if doc_id and method == "GET":
                    data, version = store.get_with_version(doc_id)
                    return self.reply(200, data, {"X-Version": version})
                if doc_id and method == "PUT":
                    expected = self.headers.get("If-Match")
                    body = self.read_json()  # read before locking: a slow client never blocks other saves
                    with store._create_lock:  # check-then-write must not interleave with another save
                        if expected and (not store.exists(doc_id) or store.version(doc_id) != expected):
                            return self.reply(409, {"error": "This document was changed or deleted elsewhere since it was loaded."})
                        store.put(doc_id, body)  # a v3 file changed on disk in between: Conflict, answered 409 below
                        return self.reply(200, {"ok": True}, {"X-Version": store.version(doc_id)})
                if doc_id and method == "DELETE":
                    expected = self.headers.get("If-Match")
                    with store._create_lock:
                        if expected and store.exists(doc_id) and store.version(doc_id) != expected:
                            return self.reply(409, {"error": "This document was changed elsewhere; reload before deleting it."})
                        store.delete(doc_id)
                    if store is self.stores["collections"]:
                        mock.stop(doc_id)  # its mock server goes with it
                    return self.reply(200, {"ok": True})
            return self.reply(404, {"error": "Not found"})
        except FileNotFoundError:
            return self.reply(404, {"error": "Not found"})
        except Conflict as e:
            return self.reply(409, {"error": f"This document was changed elsewhere since it was loaded ({e})."})
        except TooLarge as e:
            return self.reply(413, {"error": str(e)})
        except (ValueError, json.JSONDecodeError) as e:
            return self.reply(400, {"error": str(e)})
        except (TypeError, AttributeError, KeyError):
            return self.reply(400, {"error": "Invalid request body"})

    def update_route(self, method, path):
        """In-app updates (the desktop app only): look for a newer release, download and install it, restart into it."""
        up = UPDATER
        if up is None:  # a source checkout, or a build with no version: nothing to update
            return self.reply(200, {"enabled": False, "status": "idle"})
        try:
            if method == "GET" and path == "/api/update":
                return self.reply(200, up.maybe_check())
            if method != "POST":
                return self.reply(404, {"error": "Not found"})
            self.read_json()  # every POST carries a JSON body (and so the checks made on one)
            if path == "/api/update/check":
                return self.reply(200, up.check(force=True))
            if path == "/api/update/download":
                up.download()
                return self.reply(200, up.state())
            if path == "/api/update/cancel":
                up.cancel()
                return self.reply(200, up.state())
            if path == "/api/update/restart":
                with runs.RUNS_LOCK:
                    if run_going():
                        return self.reply(409, {"error": "A run is going: wait for it or stop it before restarting."})
                up.restart()
                self.reply(200, {"ok": True})
                threading.Timer(0.4, quit_app).start()  # the answer reaches the page first
                return None
        except updater.Busy as e:
            return self.reply(409, {"error": str(e)})
        except updater.UpdateError as e:
            return self.reply(500, {"error": str(e), **up.state()})
        return self.reply(404, {"error": "Not found"})

    def monitors_route(self, method, path):
        """Monitors (backend/monitors.py, docs/monitors-api.md): CI workflow files in the data folder's git repository,
        and their runs read from GitHub / GitLab with a token sent per request (in the body, never the URL)."""
        root = self.stores["collections"].root
        parts = [urllib.parse.unquote(x) for x in path[len("/api/monitors"):].strip("/").split("/")] if path != "/api/monitors" else []
        try:
            if parts == [] and method == "GET":
                return self.reply(200, monitors.list_monitors(root))
            if parts == [] and method == "POST":
                return self.reply(200, monitors.generate_monitor(self.stores, self.read_json()))
            if parts == ["variables"] and method == "POST":
                return self.reply(200, monitors.monitor_variables(self.stores, self.read_json()))
            if len(parts) == 2 and method == "GET":
                return self.reply(200, monitors.read_monitor(root, *parts))
            if len(parts) == 2 and method == "DELETE":
                return self.reply(200, monitors.delete_monitor(root, *parts))
            if len(parts) == 3 and parts[2] == "runs" and method == "POST":
                return self.reply(200, monitors.monitor_runs(root, parts[0], parts[1], self.read_json()))
            if len(parts) == 5 and parts[2] == "runs" and parts[4] == "results" and method == "POST":
                return self.reply(200, monitors.monitor_results(root, parts[0], parts[1], parts[3], self.read_json()))
        except monitors.ProviderError as e:
            return self.reply(e.status, {"error": str(e)})
        return self.reply(404, {"error": "Not found"})

    def robot_route(self, method, path):
        root = self.stores["collections"].root
        query = {k: v[-1] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
        parts = [urllib.parse.unquote(x) for x in path[len("/api/robot/"):].split("/")]
        if parts == ["projects"] and method == "GET":
            return self.reply(200, robot_projects(root))
        if parts == ["dashboard"] and method == "GET":
            return self.reply(200, robot_dashboard(root))
        if parts == ["links"] and method == "POST":
            body = self.read_json()
            return self.reply(200, robot_link(root, body.get("path") if isinstance(body, dict) else None))
        if len(parts) == 2 and parts[0] == "links" and method == "DELETE":
            return self.reply(200, robot_link(root, parts[1], remove=True))
        if parts == ["import"] and method == "POST":
            body = self.read_json()
            if not isinstance(body, dict) or not isinstance(body.get("data"), str):
                raise ValueError("Invalid request body")
            return self.reply(201, robot_import_zip(root, body.get("name"), base64.b64decode(body["data"], validate=True)))
        if parts == ["apps", "scan"] and method == "GET":
            return self.reply(200, app_scan())
        if parts == ["apps", "check"] and method == "POST":
            body = self.read_json()
            urls = body.get("urls") if isinstance(body, dict) else None
            if not isinstance(urls, list) or len(urls) > 50:
                raise ValueError("Invalid request body")
            with concurrent.futures.ThreadPoolExecutor(8) as pool:
                return self.reply(200, list(pool.map(app_check, [str(u) for u in urls])))
        if len(parts) == 2 and parts[0] == "projects" and method == "GET":
            return self.reply(200, robot_project(root, parts[1]))
        if len(parts) == 3 and parts[0] == "projects" and parts[2] == "file" and method in ("GET", "PUT"):
            text = None
            if method == "PUT":
                body = self.read_json(MAX_DATA_FILE * 2)
                text = body.get("text") if isinstance(body, dict) else None
                if not isinstance(text, str):
                    raise ValueError("Invalid request body")
            return self.reply(200, robot_data_file(root, parts[1], query.get("path", ""), text))
        if parts == ["runs"] and method == "GET":
            return self.reply(200, robot_runs(root, query.get("project")))
        if parts == ["runs"] and method == "POST":
            return self.reply(201, robot_start(root, self.stores, self.read_json()))
        if parts == ["runs", "collection"] and method == "POST":
            return self.reply(201, collection_run_start(root, self.read_json()))
        if len(parts) == 3 and parts[0] == "runs" and parts[2] == "events" and method == "POST":
            return self.reply(200, collection_run_events(root, parts[1], self.read_json(MAX_RUN_EVENTS_POST)))
        if len(parts) == 2 and parts[0] == "runs" and method == "GET":
            return self.reply(200, robot_events_since(root, parts[1], max(0, int(query.get("from") or 0))))
        if len(parts) == 3 and parts[0] == "runs" and parts[2] == "stop" and method == "POST":
            robot_run_dir(root, parts[1])
            return self.reply(200, {"stopped": robot_stop(parts[1])})
        if len(parts) >= 4 and parts[0] == "runs" and parts[2] == "files" and method == "GET":
            data, ctype = robot_run_file(root, parts[1], "/".join(parts[3:]))
            return self.reply_bytes(data, ctype)
        return self.reply(404, {"error": "Not found"})

    GIT_POST = {"init": gitrepo.init, "commit": gitrepo.commit, "identity": gitrepo.set_identity, "switch": gitrepo.switch,
                "discard": gitrepo.discard, "restore": gitrepo.restore, "resolve": gitrepo.resolve,
                "merge/continue": gitrepo.merge_continue, "merge/abort": gitrepo.merge_abort, "branches": gitrepo.create_branch}
    GIT_JOBS = {"fetch": gitrepo.fetch, "pull": gitrepo.pull, "push": gitrepo.push, "sync": gitrepo.sync}  # 202: poll GET /api/git/job

    def git_errors(self, route, method, path):
        """Runs a git or hosting route; errors carry a stable `code` for the page."""
        try:
            return route(method, path)
        except gitrepo.GitError as e:
            return self.reply(e.status, {"error": str(e), "code": e.code, **e.extra})
        except OSError as e:
            if isinstance(e, FileNotFoundError):
                raise
            return self.reply(500, {"error": f"{e.strerror or e}: {e.filename or ''}".rstrip(": "), "code": "os"})

    def git_route(self, method, path):
        """Git for the data folder (docs/git-api.md)."""
        root = self.stores["collections"].root
        query = {k: v[-1] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
        sub = path[len("/api/git/"):] if path.startswith("/api/git/") else ""
        if method == "GET":
            if sub == "":
                return self.reply(200, gitrepo.detect(root))
            if sub == "job":
                return self.reply(200, {"job": gitrepo.job_state()})
            handlers = {"status": lambda: gitrepo.status(root), "branches": lambda: gitrepo.list_branches(root),
                        "file": lambda: gitrepo.file_versions(root, query.get("path"), query.get("from")),
                        "log": lambda: gitrepo.history(root, query.get("path"), query.get("limit") or 200),
                        "show": lambda: gitrepo.show(root, query.get("commit"), query.get("path"))}
            if sub in handlers:
                return self.reply(200, handlers[sub]())
        if method == "POST" and (sub in self.GIT_POST or sub in self.GIT_JOBS):
            body = self.read_json(gitrepo.MAX_TEXT * 8)
            if sub in self.GIT_JOBS:
                return self.reply(202, {"job": self.GIT_JOBS[sub](root, body)})
            return self.reply(200, self.GIT_POST[sub](root, body))
        if method == "POST" and sub == "clone":  # a job; with switch: true the clone becomes the data folder
            return self.reply(202, {"job": gitrepo.clone(self.read_json(), switch_data_folder)})
        if method == "POST" and sub == "remotes":
            return self.reply(200, {"remotes": gitrepo.add_remote(root, self.read_json())})
        if sub.startswith("remotes/") and method in ("PUT", "DELETE"):
            name = urllib.parse.unquote(sub[len("remotes/"):])
            if method == "PUT":
                return self.reply(200, {"remotes": gitrepo.set_remote_url(root, name, self.read_json())})
            return self.reply(200, {"remotes": gitrepo.remove_remote(root, name)})
        if method == "DELETE" and sub.startswith("branches/"):
            return self.reply(200, gitrepo.delete_branch(root, urllib.parse.unquote(sub[len("branches/"):])))
        return self.reply(404, {"error": "Not found"})

    HOSTING_POST = {"token": hosting.sign_in_token, "signout": hosting.sign_out, "device/start": hosting.device_start,
                    "device/poll": hosting.device_poll, "repos": hosting.create_repo}
    HOSTING_JOBS = {"publish": hosting.publish, "propose": hosting.propose, "pulls/checkout": hosting.checkout_pull}

    def hosting_route(self, method, path):
        """GitHub and GitLab: sign-in, accounts, repositories, pull/merge requests (docs/hosting-api.md)."""
        root = self.stores["collections"].root
        query = {k: v[-1] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
        sub = path[len("/api/hosting/"):]
        if sub == "settings" and method == "GET":
            return self.reply(200, hosting.settings())
        if sub == "settings" and method == "PUT":
            return self.reply(200, hosting.put_settings(self.read_json()))
        if method == "GET" and sub in ("accounts", "repos", "pulls"):
            return self.reply(200, {"accounts": hosting.accounts, "repos": lambda: hosting.list_repos(query),
                                    "pulls": lambda: hosting.list_pulls(root, query)}[sub]())
        if method == "POST" and sub in self.HOSTING_POST:
            return self.reply(200, self.HOSTING_POST[sub](self.read_json()))
        if method == "POST" and sub == "pulls":
            return self.reply(200, hosting.open_pull(root, self.read_json()))
        if method == "POST" and sub in self.HOSTING_JOBS:
            return self.reply(202, {"job": self.HOSTING_JOBS[sub](root, self.read_json(gitrepo.MAX_TEXT))})
        return self.reply(404, {"error": "Not found"})

    def reply_bytes(self, data, ctype, extra_headers=None):
        self.send_response(200)
        for k, val in (extra_headers or {}).items():
            self.send_header(k, val)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self): self.route("GET")
    def do_POST(self): self.route("POST")
    def do_PUT(self): self.route("PUT")
    def do_DELETE(self): self.route("DELETE")

    def read_json(self, limit=None):
        length = max(0, int(self.headers.get("Content-Length") or 0))
        if length > max(MAX_REQUEST, limit or 0):  # a larger explicit limit (a run's HTML report) may exceed MAX_REQUEST
            raise ValueError("Request too large")
        if limit is not None and length > limit:
            remaining = length  # drain it (bounded by MAX_REQUEST), so the client gets our answer, not a reset
            while remaining > 0:
                chunk = self.rfile.read(min(1 << 16, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            raise TooLarge(f"Request too large (limit {limit // (1024 * 1024)} MB)")
        return json.loads(self.rfile.read(length) or b"{}")

    def reply(self, status, payload, extra_headers=None):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        for k, val in (extra_headers or {}).items():
            self.send_header(k, val)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def reply_file(self, path, ctype):
        data = path.read_bytes()
        if path.name == "index.html":  # hand ApiMan's own page the token for this launch
            data = data.replace(b"__APIMAN_TOKEN__", SESSION_TOKEN.encode())
        self.send_response(200)
        self.send_header("Content-Type", ctype if ctype.startswith("font/") else f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")  # nobody can embed ApiMan to click-jack it
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        pass  # keep the terminal quiet


def switch_data_folder(body):
    """Use another folder as the data folder (any folder you pick: its collections, environments and Robot projects,
    in subfolders too). The desktop app remembers it for the next launch."""
    path = str((body or {}).get("path") or "").strip() if isinstance(body, dict) else ""
    if not path:
        raise ValueError("Choose a folder.")
    p = Path(path).expanduser()
    if not p.is_dir():
        raise ValueError(f"That folder doesn't exist: {p}")
    p = p.resolve()
    with runs.RUNS_LOCK:
        if run_going():
            raise RunBusy("A run is going: wait for it or stop it before switching folders.")
    drop_instance()
    mock.stop_all()  # their collections belong to the folder being left
    streams.stop_all()
    Handler.stores = make_stores(p)
    try:
        demo.resume(Handler.stores)
    except (OSError, ValueError):
        pass
    write_instance(p)
    if FROZEN:
        fd, tmp = tempfile.mkstemp(dir=DESKTOP_CONFIG.parent, prefix=".apiman-desktop-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"dataDir": str(p)}, f)
        os.replace(tmp, DESKTOP_CONFIG)
    return {"dataDir": str(p)}
