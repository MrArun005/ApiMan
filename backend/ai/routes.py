"""/api/ai/… (docs/ai.md → Routes). Like every /api route they need the page's session token; http_handler checks
it before calling api()."""
import urllib.parse

from .. import streams
from . import chat, keys, settings

MAX_CHAT_BODY = 24 * 1024 * 1024  # a conversation with a few screenshots in it


def public_settings():
    try:
        store = keys.store()
        key_store = {"available": True, "name": store.name}
    except keys.Unavailable as e:
        key_store = {"available": False, "message": str(e)}
    return {"settings": settings.load(), "features": settings.FEATURES, "tasks": list(settings.TASKS), "keyStore": key_store,
            "kinds": {k: {"name": v["name"], "needsKey": v["key"], "local": bool(v.get("local")), "needsBaseUrl": v["base"] is None and not v.get("default_base"),
                          "defaultBaseUrl": v.get("default_base", ""), "wires": v.get("wires", [v["wire"]]), "model": v["model"], "suggest": v["suggest"], "env": v["env"]}
                      for k, v in settings.KINDS.items()}}


def api(h, method, path):
    root, the_stores = h.stores["collections"].root, h.stores
    sub = path[len("/api/ai/"):].strip("/")
    parts = [urllib.parse.unquote(x) for x in sub.split("/")]
    query = {k: v[-1] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(h.path).query).items()}
    try:
        if sub == "settings" and method == "GET":
            return h.reply(200, public_settings())
        if sub == "settings" and method == "PUT":
            settings.save(h.read_json(), on_moved=keys.delete_key)  # a provider that moved or went loses its key: it was for the old address
            return h.reply(200, public_settings())
        if sub == "providers" and method == "GET":
            return h.reply(200, {"providers": chat.providers_state(root, check=query.get("check") in ("1", "true"))})
        if len(parts) == 3 and parts[0] == "providers" and parts[2] == "key" and method in ("POST", "DELETE"):
            p = settings.provider(parts[1])
            if method == "POST":
                body = h.read_json()
                keys.set_key(p["id"], body.get("key") if isinstance(body, dict) else None)
            else:
                keys.delete_key(p["id"])
            return h.reply(200, {"id": p["id"], **keys.state(p)})
        if len(parts) == 3 and parts[0] == "providers" and parts[2] == "test" and method == "POST":
            body = h.read_json()
            settings.provider(parts[1])
            return h.reply(200, chat.test(root, the_stores, parts[1], body.get("model") if isinstance(body, dict) else None))
        if sub == "models" and method == "GET":
            return h.reply(200, chat.list_models(root, query.get("provider") or settings.choose()[0]["id"]))
        if sub == "chat" and method == "POST":
            return _chat(h, root, the_stores)
        if len(parts) == 3 and parts[0] == "chat" and parts[2] == "cancel" and method == "POST":
            h.read_json()
            return h.reply(200, {"cancelled": chat.cancel(parts[1])})
    except keys.Unavailable as e:
        return h.reply(409, {"error": str(e), "code": "no_key_store"})
    return h.reply(404, {"error": "Not found"})


def _chat(h, root, the_stores):
    body = h.read_json(MAX_CHAT_BODY)
    if not isinstance(body, dict):
        raise ValueError("Invalid request body")
    c = chat.open_chat()
    try:
        events = chat.run(root, the_stores, body, c)
        if body.get("stream") is False:  # the whole turn in one answer
            out = chat.collect(events)
            return h.reply(200, out)
        if "text/event-stream" in (h.headers.get("Accept") or ""):
            return _sse(h, events, c)
        # the page's way: the events as a stream it reads like any streaming response (GET /api/stream/<id>?from=n)
        box, running = {}, c
        s = streams.open_stream(chat.EventReader(events, c), 256 * 1024 * 1024, 900, on_close=lambda: chat.close_chat(running, box.get("stream")))
        box["stream"] = s.id
        with chat._LOCK:
            chat.CHATS[s.id] = c  # cancel by either id
        c = None
        return h.reply(200, {"id": s.id, "stream": s.id})
    finally:
        if c is not None:
            chat.close_chat(c)


def _sse(h, events, c):
    """The events straight down the answer as server-sent events; the client closing the connection cancels."""
    h.close_connection = True
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream; charset=utf-8")
    h.send_header("Cache-Control", "no-store")
    h.send_header("X-Accel-Buffering", "no")
    h.send_header("X-Content-Type-Options", "nosniff")
    h.send_header("Connection", "close")
    h.end_headers()
    try:
        for ev in events:
            h.wfile.write(chat.sse(ev))
            h.wfile.flush()
    except OSError:
        c.stop()
        import io
        h.wfile = io.BytesIO()
    return None
