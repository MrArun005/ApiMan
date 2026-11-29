"""MCP over Streamable HTTP, at /mcp on the app's own local server (127.0.0.1 only), and the /api/mcp routes the
page uses to show and rotate its token and to set ApiMan up in AI apps.

Who may call /mcp: the request passed http_handler's Host and Origin checks (no other website, no DNS rebinding) and
carries `Authorization: Bearer <the MCP token>`. That token is not the page's session token: it is made once, kept
owner-only in the user's home folder (outside the data folder, so nothing imported can plant one) and stays the same
across launches until it is rotated.

Both eras of the protocol are served on the one endpoint (protocol.py): a 2026-07-28 request is validated against its
MCP-Protocol-Version, Mcp-Method and Mcp-Name headers and answered statelessly; an initialize opens a legacy session
(Mcp-Session-Id). A call that takes long is answered as an event stream, so progress reaches the client, a closed
connection cancels the call, and other requests (the page's own) are never held up: each runs on its own thread.
"""
import base64
import hmac
import io
import json
import os
import queue
import secrets
import tempfile
import threading
import time
from pathlib import Path

from . import approvals, clients, product
from .context import ApiMan
from .protocol import (HEADER_MISMATCH, INVALID_PARAMS, INVALID_REQUEST, LEGACY, METHOD_NOT_FOUND, MODERN, MODERN_ERRORS, PARSE_ERROR, CLIENT_CAPABILITIES,
                       PROTOCOL_VERSION, SUPPORTED, Server, error, era)

TOKEN_FILE = Path.home() / ".apiman-mcp.json"  # {"token": …, "askFirst": bool}, owner-only; outside the data folder on purpose
MAX_BODY = 8 * 1024 * 1024    # one JSON-RPC message
SLOW_AFTER = 1.0              # seconds a call may take before its answer becomes an event stream
KEEPALIVE = 10                # seconds between comment lines on a quiet stream (they also notice a closed connection)
MAX_SESSIONS = 200
NAMED = {"tools/call": "name", "prompts/get": "name", "resources/read": "uri"}  # the methods whose Mcp-Name header mirrors a field

SESSIONS = {}  # legacy session id -> when it was opened
_LOCK = threading.Lock()
_SERVER = None


def server():
    global _SERVER
    with _LOCK:
        if _SERVER is None:
            _SERVER = Server()
        return _SERVER


# ---------------------------------------------------------------- the token
def _write(data):
    fd, tmp = tempfile.mkstemp(dir=TOKEN_FILE.parent, prefix=".apiman-mcp-")  # a new owner-only file, renamed over the old
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, TOKEN_FILE)


def _write_token(value):
    try:
        kept = json.loads(TOKEN_FILE.read_text("utf-8")) if not TOKEN_FILE.is_symlink() else {}
    except (OSError, ValueError):
        kept = {}
    _write({**(kept if isinstance(kept, dict) else {}), "token": value})  # the other settings in the file (askFirst) stay
    return value


def token():
    """The MCP bearer token: read from its file, made on first use."""
    with _LOCK:
        try:
            if TOKEN_FILE.is_symlink():
                raise OSError("a link")
            value = json.loads(TOKEN_FILE.read_text("utf-8")).get("token")
            if isinstance(value, str) and len(value) >= 32:
                if os.name == "posix" and TOKEN_FILE.stat().st_mode & 0o077:
                    os.chmod(TOKEN_FILE, 0o600)  # loosened by something else: tightened again
                return value
        except (OSError, ValueError, AttributeError):
            pass
        return _write_token(secrets.token_urlsafe(32))


def rotate():
    """A new token: every AI app set up over HTTP must be given it; open legacy sessions end."""
    with _LOCK:
        value = _write_token(secrets.token_urlsafe(32))
        gone = list(SESSIONS)
        SESSIONS.clear()
    for sid in gone:
        server().cancel_all(sid)
    return value


def info(port, root):
    """What the page shows under "Connect an AI app" (GET /api/mcp)."""
    command, args = product.stdio_command(root)
    return {"name": product.SERVER_NAME, "title": product.PRODUCT, "version": product.version(), "protocolVersions": list(SUPPORTED),
            "http": {"url": f"http://127.0.0.1:{port}{product.HTTP_PATH}", "token": token(), "header": "Authorization"},
            "stdio": {"command": command, "args": args}, "tools": len(server().registry.tools),
            "destructiveTools": sorted(t.name for t in server().registry.tools.values() if t.destructive and not t.read_only), "askFirst": approvals.ask_first()}


# ---------------------------------------------------------------- /api/mcp (the page; already authenticated)
def api(h, method, path):
    port, root = h.server.server_address[1], h.stores["collections"].root
    sub = path[len("/api/mcp"):].strip("/")
    if sub == "" and method == "GET":
        return h.reply(200, info(port, root))
    if sub == "token/rotate" and method == "POST":
        h.read_json()
        rotate()
        return h.reply(200, info(port, root))
    if sub == "settings" and method == "PUT":
        body = h.read_json()
        if not isinstance(body, dict) or not isinstance(body.get("askFirst"), bool):
            return h.reply(400, {"error": "askFirst is true or false."})
        approvals.set_ask_first(body["askFirst"])
        return h.reply(200, info(port, root))
    if sub == "approvals" and method == "GET":
        return h.reply(200, {"askFirst": approvals.ask_first(), "pending": approvals.pending(root)})
    if sub.startswith("approvals/") and method == "POST":
        body = h.read_json()
        if not isinstance(body, dict) or not isinstance(body.get("allow"), bool):
            return h.reply(400, {"error": "allow is true or false."})
        return h.reply(200, {"answered": approvals.answer(root, sub[len("approvals/"):], body["allow"])})
    if sub == "clients" and method == "GET":
        return h.reply(200, {"clients": clients.status(root, port=port, token=token())})
    parts = sub.split("/")
    if parts == ["clients", "claude-desktop", "bundle"] and method == "GET":  # a Claude Desktop extension made for this computer
        name, data = clients.claude_bundle(root)
        return h.reply_bytes(data, "application/zip", {"Content-Disposition": f'attachment; filename="{name}"'})
    if len(parts) == 3 and parts[0] == "clients" and parts[2] in ("install", "uninstall") and method == "POST":
        body = h.read_json()
        if parts[2] == "install":
            return h.reply(200, clients.install(parts[1], root, port=port, token=token(), transport=(body or {}).get("transport") if isinstance(body, dict) else None))
        return h.reply(200, clients.uninstall(parts[1], root))
    return h.reply(404, {"error": "Not found"})


# ---------------------------------------------------------------- /mcp
def _send(h, status, payload=None, headers=None):
    data = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    h.send_response(status)
    for k, v in (headers or {}).items():
        h.send_header(k, v)
    if payload is not None:
        h.send_header("Content-Type", "application/json; charset=utf-8")
    h.send_header("Content-Length", str(len(data)))
    h.send_header("Cache-Control", "no-store")
    h.send_header("X-Content-Type-Options", "nosniff")
    h.end_headers()
    h.wfile.write(data)


def _header_value(raw):
    """An Mcp-Name header as the text it stands for (=?base64?…?= carries what plain ASCII can't)."""
    if raw.startswith("=?base64?") and raw.endswith("?=") and len(raw) >= 11:
        try:
            return base64.b64decode(raw[9:-2], validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None
    return raw


def _modern_headers(h, msg):
    """What is wrong with a 2026-07-28 request's headers against its body, or None."""
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
    version = h.headers.get("MCP-Protocol-Version")
    if version is None:
        return "the MCP-Protocol-Version header is missing"
    if version != meta.get(PROTOCOL_VERSION):
        return f"the MCP-Protocol-Version header ({version}) does not match the request's protocol version ({meta.get(PROTOCOL_VERSION)})"
    method = h.headers.get("Mcp-Method")
    if method is None:
        return "the Mcp-Method header is missing"
    if method != msg.get("method"):
        return f"Mcp-Method header value '{method}' does not match body value '{msg.get('method')}'"
    field = NAMED.get(msg.get("method"))
    if field:
        raw = h.headers.get("Mcp-Name")
        if raw is None:
            return "the Mcp-Name header is missing"
        if _header_value(raw.strip()) != params.get(field):
            return f"Mcp-Name header value '{raw}' does not match body value '{params.get(field)}'"
    return None


def handle(h, method):
    """One request to /mcp. h is the server's request handler (its Host and Origin checks have passed)."""
    auth = h.headers.get("Authorization", "")
    if not (auth[:7].lower() == "bearer " and hmac.compare_digest(auth[7:].strip().encode(), token().encode())):
        return _send(h, 401, {"error": "Send the MCP token: Authorization: Bearer <token> (ApiMan → Connect an AI app)."},
                     {"WWW-Authenticate": f'Bearer realm="{product.PRODUCT} MCP"'})
    sid = h.headers.get("Mcp-Session-Id")
    if method == "DELETE":  # a legacy client ending its session
        with _LOCK:
            known = SESSIONS.pop(sid, None) is not None if sid else False
        if not known:
            return _send(h, 404 if sid else 405, error(None, INVALID_REQUEST, "No such session."), {} if sid else {"Allow": "POST"})
        server().cancel_all(sid)
        return _send(h, 200, {})
    if method != "POST":  # no standalone GET stream: this server sends nothing on its own
        return _send(h, 405, error(None, INVALID_REQUEST, "POST JSON-RPC messages to this endpoint."), {"Allow": "POST, DELETE"})
    try:
        length = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        length = -1
    if not 0 < length <= MAX_BODY:
        return _send(h, 413 if length > MAX_BODY else 400, error(None, INVALID_REQUEST, "One JSON-RPC message, at most 8 MB."))
    try:
        msg = json.loads(h.rfile.read(length).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return _send(h, 400, error(None, PARSE_ERROR, "Parse error"))
    if not isinstance(msg, dict):
        return _send(h, 400, error(None, INVALID_REQUEST, "A message is one JSON-RPC object (batches aren't supported)."))
    app = ApiMan(h.stores["collections"].root, h.stores)
    is_request = "id" in msg and isinstance(msg.get("method"), str)
    header_version = h.headers.get("MCP-Protocol-Version")
    modern = era(msg) == "modern" or (is_request and msg.get("method") != "initialize" and header_version in MODERN)
    if not is_request:  # a notification (or a stray response): acted on, never answered
        server().handle(app, msg, scope=sid)
        return _send(h, 202)
    mid = msg.get("id")
    if modern:
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        if PROTOCOL_VERSION not in meta or not isinstance(meta.get(CLIENT_CAPABILITIES), dict):
            return _send(h, 400, error(mid, INVALID_PARAMS, f"Every request carries _meta[{PROTOCOL_VERSION!r}] and _meta[{CLIENT_CAPABILITIES!r}]."))
        if meta[PROTOCOL_VERSION] in MODERN:  # an unsupported version is answered below, with the versions that are
            problem = _modern_headers(h, msg)
            if problem:
                return _send(h, 400, error(mid, HEADER_MISMATCH, f"Header mismatch: {problem}."))
        return _answer(h, app, msg, object(), {}, True)  # its own scope: nothing ties one modern request to another
    # ---- legacy: initialize opens a session, everything after names it
    if header_version is not None and header_version not in SUPPORTED:
        return _send(h, 400, error(mid, INVALID_REQUEST, f"Unsupported MCP-Protocol-Version: {header_version}. Supported: {', '.join(SUPPORTED)}."))
    if msg.get("method") == "initialize":
        sid = secrets.token_urlsafe(24)
        with _LOCK:
            while len(SESSIONS) >= MAX_SESSIONS:
                SESSIONS.pop(min(SESSIONS, key=SESSIONS.get))
            SESSIONS[sid] = time.time()
        return _answer(h, app, msg, sid, {"Mcp-Session-Id": sid}, False)
    if not sid:
        return _send(h, 400, error(mid, INVALID_REQUEST, f"No Mcp-Session-Id: send initialize first, or speak MCP {MODERN[0]} "
                                                         f"(a protocol version in every request's _meta; no session). Supported: {', '.join(SUPPORTED)}."))
    with _LOCK:
        known = sid in SESSIONS
    if not known:
        return _send(h, 404, error(mid, INVALID_REQUEST, "Unknown or ended session: send initialize again."))
    return _answer(h, app, msg, sid, {}, False)


def _status(reply, modern):
    code = (reply.get("error") or {}).get("code") if isinstance(reply, dict) else None
    if modern and code in MODERN_ERRORS:
        return 400
    if modern and code == METHOD_NOT_FOUND:
        return 404
    return 200


def _answer(h, app, msg, scope, headers, modern):
    """Runs the request and writes its answer: one JSON object when it is quick, an event stream when it takes long
    (or sends notifications) and the client accepts one."""
    accept = h.headers.get("Accept", "")
    streams = "text/event-stream" in accept
    events, cancelled, box = queue.Queue(), threading.Event(), {}

    def run():
        try:
            box["reply"] = server().handle(app, msg, scope=scope, cancelled=cancelled, notify=events.put if streams else None)
        except Exception as e:  # handle() answers its own errors; this is only a last net
            box["reply"] = error(msg.get("id"), -32603, f"Internal error: {type(e).__name__}")
        events.put(None)

    worker = threading.Thread(target=run, name="mcp-http", daemon=True)
    worker.start()
    try:
        first = events.get(timeout=SLOW_AFTER if streams else None)
    except queue.Empty:
        first = False  # still running: stream
    if first is None:
        reply = box.get("reply")
        if reply is None:  # cancelled: nothing more is sent for it
            h.close_connection = True
            return None
        return _send(h, _status(reply, modern), reply, headers)

    def event(message):
        h.wfile.write(b"event: message\ndata: " + json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n\n")
        h.wfile.flush()

    h.close_connection = True  # the stream ends when the connection does
    try:
        h.send_response(200)
        for k, v in headers.items():
            h.send_header(k, v)
        h.send_header("Content-Type", "text/event-stream")
        h.send_header("Cache-Control", "no-store")
        h.send_header("X-Accel-Buffering", "no")
        h.send_header("Connection", "close")
        h.end_headers()
        if first:
            event(first)
        while True:
            try:
                item = events.get(timeout=KEEPALIVE)
            except queue.Empty:
                h.wfile.write(b": keep-alive\n\n")
                h.wfile.flush()
                continue
            if item is None:
                if box.get("reply") is not None:
                    event(box["reply"])
                return None
            event(item)
    except OSError:  # the client closed the stream: that cancels the request
        cancelled.set()
        h.wfile = io.BytesIO()  # the server's own closing flush then has nothing to complain about
        return None
