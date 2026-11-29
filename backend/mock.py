"""Mock servers: a collection's saved examples served on a local port, so a front end (or a test) can call an API that
doesn't exist yet. Postman's mock servers, without the cloud: nothing leaves this computer.

Each request is matched to a saved request by method and path. `{{variables}}` and `:params` in the saved URL match any
one path segment, and the base URL (`https://host` or a leading `{{baseUrl}}`) is ignored. A request that matches
several saved requests goes to the one with the fewest wildcards. Of that request's examples, the server picks:

- the one named in an `x-mock-response-name` header, or with the status in `x-mock-response-code` (Postman's headers);
- otherwise the first example whose saved query parameters are all in the request;
- otherwise the first 2xx example, or else the first example.

The collection is read again whenever it changes, so an edited example is served at once. Mocks only serve: they run
no scripts and make no requests. They listen on 127.0.0.1 only, and allow browser calls (CORS) only from pages on
this computer (localhost, 127.0.0.1, [::1]), so another website can't read the examples.
"""
import json
import re
import socket
import threading
import time
import urllib.parse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_LOG = 200          # hits kept per mock, newest first
MAX_BODY = 1024 * 1024  # request bodies are read (and dropped) up to this size
MAX_DELAY_MS = 10000
# never replayed from an example: the transport ones, and CORS (the mock decides who may read it: pages on this computer)
SKIP_HEADERS = {"content-length", "transfer-encoding", "content-encoding", "connection", "keep-alive", "vary"}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
LOCAL_ORIGIN = re.compile(r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$", re.I)

MOCKS = {}             # collection id -> Mock
LOCK = threading.Lock()


def _url_parts(url):
    """(path segments, query pairs) of a saved request's URL, a v2.1 url object or a string."""
    if isinstance(url, dict):
        raw = url.get("raw")
        if not raw:
            path = url.get("path") or []
            path = path if isinstance(path, list) else str(path).split("/")
            query = [(str(q.get("key", "")), str(q.get("value") or "")) for q in url.get("query") or [] if isinstance(q, dict) and q.get("disabled") is not True]
            return [str(p) for p in path if str(p)], query
        url = raw
    s = str(url or "").strip()
    s = re.sub(r"^[a-z][a-z0-9+.-]*://[^/?#]*", "", s, flags=re.I)        # https://host:port
    s = re.sub(r"^\{\{[^}]*\}\}", "", s)                                    # {{baseUrl}}
    s = s.split("#", 1)[0]
    path, _, query = s.partition("?")
    return [p for p in path.split("/") if p], urllib.parse.parse_qsl(query, keep_blank_values=True)


def _code(ex):
    try:
        c = int(ex.get("code") or 200)
    except (TypeError, ValueError):
        return 200
    return c if 100 <= c <= 599 else 200


def _is_wild(seg):
    return seg.startswith(":") or "{{" in seg


def _routes(collection):
    """Every saved request that has examples: (method, segments, item name, examples)."""
    out = []

    def walk(items, folder):
        for it in items if isinstance(items, list) else []:
            if not isinstance(it, dict):
                continue
            if isinstance(it.get("item"), list):
                walk(it["item"], f"{folder}{it.get('name', '')}/")
                continue
            req = it.get("request")
            examples = [r for r in it.get("response") or [] if isinstance(r, dict)]
            if not isinstance(req, dict) and not isinstance(req, str):
                continue
            method = (req.get("method") if isinstance(req, dict) else "GET") or "GET"
            segs, _ = _url_parts(req.get("url") if isinstance(req, dict) else req)
            out.append({"method": method.upper(), "segs": segs, "name": f"{folder}{it.get('name', '')}", "examples": examples})
    walk(collection.get("item"), "")
    return out


def _match(routes, method, path):
    segs = [urllib.parse.unquote(p) for p in path.split("/") if p]
    best = None
    for r in routes:
        if r["method"] != method or len(r["segs"]) != len(segs):
            continue
        if all(_is_wild(a) or a == b for a, b in zip(r["segs"], segs)):
            wild = sum(_is_wild(a) for a in r["segs"])
            if best is None or wild < best[0]:
                best = (wild, r)
    return best and best[1]


def _example_query(ex):
    orig = ex.get("originalRequest")
    return _url_parts(orig.get("url"))[1] if isinstance(orig, dict) else []


def _pick(examples, headers, query):
    if not examples:
        return None
    want_name = headers.get("x-mock-response-name")
    want_code = headers.get("x-mock-response-code")
    if want_name:
        for ex in examples:
            if str(ex.get("name", "")) == want_name:
                return ex
    if want_code:
        for ex in examples:
            if str(ex.get("code", "")) == want_code.strip():
                return ex
    have = set(query)
    for ex in examples:
        q = _example_query(ex)
        if q and all(p in have for p in q):
            return ex
    return next((ex for ex in examples if 200 <= _code(ex) < 300), examples[0])


class Mock:
    def __init__(self, cid, name, load, port=0, delay=0):
        self.cid, self.name, self.load = cid, name, load
        self.delay = max(0, min(MAX_DELAY_MS, int(delay or 0)))
        self.log = deque(maxlen=MAX_LOG)
        self.started = time.time()
        self._cache = (None, [])
        self.stopped = False
        self.conns, self.conn_lock = set(), threading.Lock()  # open connections: Stop closes even keep-alive ones
        mock = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "ApiMan-mock"
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):  # quiet: hits go to the mock's own log
                pass

            def _cors(self):
                origin = self.headers.get("Origin", "")
                if origin and LOCAL_ORIGIN.match(origin):
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                    self.send_header("Access-Control-Allow-Headers", self.headers.get("Access-Control-Request-Headers", "*"))
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS")

            def setup(self):
                super().setup()
                with mock.conn_lock:
                    mock.conns.add(self.connection)

            def finish(self):
                with mock.conn_lock:
                    mock.conns.discard(self.connection)
                super().finish()

            def _plain(self, status, text):
                data = text.encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                self.close_connection = True

            def handle_any(self):
                # DNS rebinding: another site's name pointed at 127.0.0.1 must not read the examples as its own origin
                host = (self.headers.get("Host") or "").lower()
                name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
                if name not in LOCAL_HOSTS:
                    return self._plain(421, "This mock server answers only to 127.0.0.1, localhost or [::1].")
                if mock.stopped:
                    return self._plain(503, "This mock server was stopped.")
                length = self.headers.get("Content-Length") or "0"
                if not length.isdigit():
                    return self._plain(400, "Content-Length isn't a number.")
                n = int(length)
                if self.headers.get("Transfer-Encoding"):
                    self.close_connection = True  # a chunked body isn't read: never take its bytes for the next request
                elif 0 < n <= MAX_BODY:
                    self.rfile.read(n)
                elif n > MAX_BODY:
                    self.close_connection = True
                method = self.command.upper()
                url = urllib.parse.urlsplit(self.path)
                if method == "OPTIONS" and self.headers.get("Access-Control-Request-Method"):
                    self.send_response(204)
                    self._cors()
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                started = time.time()
                status, headers, body, example = mock.respond(method, url.path, dict((k.lower(), v) for k, v in self.headers.items()),
                                                              urllib.parse.parse_qsl(url.query, keep_blank_values=True))
                if mock.delay:
                    time.sleep(mock.delay / 1000)
                data = body.encode("utf-8") if isinstance(body, str) else body
                self.send_response(status)
                for k, v in headers:
                    self.send_header(k, v)
                self._cors()
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if method != "HEAD":
                    self.wfile.write(data)
                if self.headers.get("User-Agent") == "ApiMan app check":
                    return  # Automation checking whether the app answers: not a request worth listing
                mock.log.appendleft({"at": started, "method": method, "path": self.path[:500], "status": status, "example": example,
                                     "ms": round((time.time() - started) * 1000)})

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = handle_any

        self.server = ThreadingHTTPServer(("127.0.0.1", int(port or 0)), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True, name=f"mock-{self.port}")
        self.thread.start()

    def routes(self):
        version, collection = self.load()
        if version != self._cache[0]:
            self._cache = (version, _routes(collection))
        return self._cache[1]

    def respond(self, method, path, headers, query):
        """(status, headers, body, example name) for one request."""
        try:
            routes = self.routes()
        except Exception as e:  # deleted, or can't be read right now
            return 500, [("Content-Type", "application/json")], json.dumps({"error": f"The collection can't be read: {e}"}), None
        route = _match(routes, "GET" if method == "HEAD" else method, path)
        if route is None:
            near = [f"{r['method']} /{'/'.join(r['segs'])}" for r in routes if r["examples"]][:20]
            return 404, [("Content-Type", "application/json")], json.dumps({
                "error": f"No saved request matches {method} {path}.", "mocked": near}, indent=2), None
        ex = _pick(route["examples"], headers, query)
        if ex is None:
            return 501, [("Content-Type", "application/json")], json.dumps({
                "error": f"{route['name']} has no saved examples: send it in ApiMan and save the response as an example."}), None
        out = [(str(h.get("key")), str(h.get("value", ""))) for h in ex.get("header") or []
               if isinstance(h, dict) and h.get("key") and h.get("disabled") is not True]
        # an imported example's headers are untrusted: no CORS of its own, no line breaks (a header can't split in two)
        out = [(k, v) for k, v in out if k.lower() not in SKIP_HEADERS and not k.lower().startswith("access-control-")
               and not any(c in k + v for c in "\r\n\0") and re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", k)]
        body = ex.get("body")
        body = "" if body is None else body if isinstance(body, str) else json.dumps(body, indent=2)
        if not any(k.lower() == "content-type" for k, _ in out):
            out.append(("Content-Type", "application/json" if str(body).lstrip()[:1] in ("{", "[") else "text/plain; charset=utf-8"))
        return _code(ex), out, str(body), str(ex.get("name") or "")

    def info(self, with_routes=False):
        out = {"id": self.cid, "name": self.name, "port": self.port, "url": f"http://127.0.0.1:{self.port}", "delay": self.delay,
               "started": self.started, "hits": len(self.log)}
        if with_routes:
            try:
                out["routes"] = [{"method": r["method"], "path": "/" + "/".join(r["segs"]), "name": r["name"],
                                  "examples": [{"name": str(e.get("name") or ""), "code": _code(e)} for e in r["examples"]]}
                                 for r in self.routes()]
            except Exception as e:
                out["error"] = str(e)
            out["log"] = list(self.log)
        return out

    def stop(self):
        self.stopped = True
        self.server.shutdown()
        self.server.server_close()
        with self.conn_lock:
            conns = list(self.conns)
        for c in conns:  # a keep-alive connection opened before Stop would otherwise go on being answered
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def start(store, cid, port=0, delay=0):
    """Start (or restart, with new settings) the mock for a collection. Answers its info."""
    collection, _ = store.get_with_version(cid)  # raises for a missing or unreadable collection
    name = (collection.get("info") or {}).get("name") or cid
    port = int(port or 0)
    if port and not 1024 <= port <= 65535:
        raise ValueError("Choose a port from 1024 to 65535 (or leave it empty for a free one).")

    def load():
        data, version = store.get_with_version(cid)
        return version, data
    with LOCK:
        old = MOCKS.get(cid)
        same_port = old is not None and port and port == old.port
        if same_port:
            old.stop()  # its port is the one asked for: free it first
        try:
            mock = Mock(cid, name, load, port, delay)
        except OSError as e:
            if same_port:
                MOCKS.pop(cid, None)
            raise ValueError(f"Port {port} is taken: choose another, or leave it empty for a free one." if port else str(e))
        if old is not None and not same_port:
            old.stop()  # the new one is up: only now is the old one let go (a taken port leaves it running)
        MOCKS[cid] = mock
    return mock.info(with_routes=True)


def stop(cid):
    with LOCK:
        mock = MOCKS.pop(cid, None)
    if mock:
        mock.stop()
    return {"stopped": bool(mock)}


def stop_all():
    with LOCK:
        mocks = list(MOCKS.values())
        MOCKS.clear()
    for m in mocks:
        m.stop()


def list_mocks():
    with LOCK:
        return [m.info() for m in MOCKS.values()]


def rekey(old_id, new_id):
    """A collection's id changed (converted to the other layout): its mock follows, on the same port and delay."""
    with LOCK:
        m = MOCKS.get(old_id)
    if not m:
        return None
    stop(old_id)
    return m.port, m.delay


def get(cid):
    with LOCK:
        mock = MOCKS.get(cid)
    if not mock:
        raise FileNotFoundError(cid)
    return mock.info(with_routes=True)
