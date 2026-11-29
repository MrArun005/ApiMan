"""One chat turn with a provider, as a stream of normalized events (providers/base.py lists them).

run() is everything between the route and the provider: the feature's switch, which provider and model, masking
what is about to leave, the key (read here, for this request only), one or two patient retries when a provider asks
to wait, cancelling, and a last scrub so that no event can carry the key whatever a provider sent back.

It makes one model call. Calling tools and going round again belongs to the caller: docs/ai.md → The tool loop.
"""
import json
import secrets
import threading
import time

from .. import masking
from . import keys, settings
from .outbound import AiError, clean, send
from .providers import module_for
from .providers.base import Turn, check_messages, check_tools, error_from, text_of

CHATS = {}          # chat id -> Chat, while it runs
MAX_CHATS = 8
MAX_WAIT = 20       # the longest a provider's Retry-After is waited out here; longer is the caller's decision
MAX_TOKENS_LIMIT = 128_000
_LOCK = threading.Lock()


class Chat:
    def __init__(self):
        self.id = secrets.token_hex(8)
        self.cancel = threading.Event()
        self.resp = None
        self._lock = threading.Lock()

    def attach(self, resp):
        """The provider's open answer for this chat. A stop that came just before it opened closes it now."""
        with self._lock:
            self.resp = resp
            stopped = self.cancel.is_set()
        if stopped:
            resp.close()
        return resp

    def stop(self):
        with self._lock:
            self.cancel.set()
            resp = self.resp
        if resp is not None:
            resp.close()


def open_chat():
    with _LOCK:
        if len(CHATS) >= MAX_CHATS:
            raise ValueError(f"{MAX_CHATS} AI requests are running already: wait for one or stop it.")
        chat = Chat()
        CHATS[chat.id] = chat
    return chat


def close_chat(chat, also=None):
    with _LOCK:
        CHATS.pop(chat.id, None)
        if also:
            CHATS.pop(also, None)


def cancel(chat_id):
    with _LOCK:
        chat = CHATS.get(chat_id)
    if not chat:
        return False
    chat.stop()
    return True


def stop_all():
    with _LOCK:
        chats = list(CHATS.values())
    for c in chats:
        c.stop()


def _mask_messages(messages, system, mask):
    """What is about to leave, with secrets hidden: the system prompt, the user's and the tools' text. An assistant
    turn being replayed is what the provider itself wrote, and stays as it is."""
    def content(c):
        if isinstance(c, str):
            return mask(c)
        return [{**p, "text": mask(p.get("text", ""))} if isinstance(p, dict) and p.get("type") == "text" else p for p in c or []]
    out = []
    for m in messages:
        if m["role"] in ("user", "tool"):
            out.append({**m, "content": content(m["content"])})
        elif m.get("raw") is None:
            out.append({**m, "content": mask(text_of(m.get("content")))})
        else:
            out.append(m)
    return out, (mask(system) if system else system)


def _scrub(event, key):
    """The event with the key taken out of every string in it (a provider that echoed it must not get it to the page)."""
    if not key:
        return event
    text = json.dumps(event, ensure_ascii=False)
    return json.loads(text.replace(json.dumps(key, ensure_ascii=False)[1:-1], "•••")) if key in text or json.dumps(key)[1:-1] in text else event


def run(root, the_stores, body, chat=None):
    """The events of one chat turn. Never raises: a failure is an error event."""
    chat = chat or Chat()
    key = None
    try:
        if not isinstance(body, dict):
            raise ValueError("Invalid request body")
        s = settings.load()
        feature = body.get("feature") or "assistant"
        if feature not in settings.FEATURES:
            raise ValueError(f"Unknown feature: {feature!r}. Features: {', '.join(settings.FEATURES)}.")
        if not s["features"].get(feature, True):
            raise AiError("feature_off", "This AI feature is turned off in Settings → AI.")
        p, model = settings.choose(feature, body.get("provider"), body.get("model"), s)
        messages, tools, system = body.get("messages"), body.get("tools") or None, body.get("system")
        check_messages(messages)
        check_tools(tools)
        if system is not None and not isinstance(system, str):
            raise ValueError("system is text.")
        stream = body.get("stream") is not False
        max_tokens = body.get("maxTokens")
        if max_tokens is not None and (not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or not 1 <= max_tokens <= MAX_TOKENS_LIMIT):
            raise ValueError(f"maxTokens is a whole number from 1 to {MAX_TOKENS_LIMIT}.")
        temperature = body.get("temperature")
        if temperature is not None and (not isinstance(temperature, (int, float)) or isinstance(temperature, bool) or not 0 <= temperature <= 2):
            raise ValueError("temperature is a number from 0 to 2.")
        notices = []
        if tools and p.get("tools") is False:
            if not body.get("toolsOptional"):
                raise AiError("tools_unsupported", f"{p['name']} is set up as having no tool support, and this request needs tools: choose another model or provider.")
            tools = None
            notices.append({"type": "notice", "code": "tools_dropped", "message": f"{p['name']} has no tool support: the request was sent without tools."})
        if s["maskSecrets"]:
            messages, system = _mask_messages(messages, system, masking.text_masker(masking.saved_secrets(the_stores)))
        key, _ = keys.get(p)
        if p["spec"]["key"] is True and not key:
            raise AiError("no_key", f"No API key for {p['name']}: add one in Settings → AI.")
        mod = module_for(p)
        local = bool(p["spec"].get("local")) or settings.loopback(settings.origin(p["base"])[1])
        options = {k: body[k] for k in ("effort", "refusalFallback") if k in body}
        yield {"type": "start", "id": chat.id, "provider": p["id"], "model": model}
        attempt = 0
        while True:
            attempt += 1
            method, url, headers, payload, more = mod.request(p, model, messages, tools, system, stream, max_tokens, temperature, options)
            for n in notices + more:
                yield n
            notices = []
            if chat.cancel.is_set():
                break
            resp = chat.attach(send(root, p, method, url, {**headers, **mod.auth(key, p)}, payload, key, local))
            if chat.cancel.is_set():
                break
            if resp.status >= 400:
                err = error_from(resp, p, model, key)
                if err.code == "tools_unsupported" and tools and body.get("toolsOptional"):
                    tools = None
                    notices.append({"type": "notice", "code": "tools_dropped", "message": f"{model} can't use tools: the request was sent again without them."})
                    continue
                if err.code in ("rate_limited", "overloaded") and err.retry_after is not None and err.retry_after <= MAX_WAIT and attempt < 3:
                    yield {"type": "notice", "code": "waiting", "message": f"{p['name']} asked to wait {err.retry_after:.0f} s; trying again then.", "seconds": err.retry_after}
                    if chat.cancel.wait(err.retry_after):
                        break
                    continue
                raise err
            turn = Turn(p["id"], mod.WIRE, model, p["name"])
            source = mod.stream(resp, turn, key) if stream and "text/event-stream" in (resp.headers.get("Content-Type") or "") else mod.whole(resp.json(), turn, key)
            for ev in source:
                yield _scrub(ev, key)
                if chat.cancel.is_set():
                    break
            resp.close()
            if chat.cancel.is_set():
                yield _scrub({"type": "stop", "reason": "cancelled", "message": {"role": "assistant", "content": "".join(turn.text)}}, key)
                return
            for ev in turn.finish():
                yield _scrub(ev, key)
            return
        yield {"type": "stop", "reason": "cancelled", "message": {"role": "assistant", "content": ""}}
    except AiError as e:
        if chat.cancel.is_set():
            yield {"type": "stop", "reason": "cancelled", "message": {"role": "assistant", "content": ""}}
        else:
            yield _scrub(e.event(), key)
    except ValueError as e:
        yield _scrub({"type": "error", "code": "bad_request", "message": clean(e, key)}, key)
    except Exception as e:  # a bug here must still end the stream in words, with nothing secret in them
        yield _scrub({"type": "error", "code": "internal", "message": f"ApiMan hit a problem: {clean(type(e).__name__ + ': ' + str(e), key)}"}, key)


def collect(events):
    """A whole turn from its events, for a caller that didn't ask for a stream: {message, stop, usage, notices} or
    {error}."""
    out = {"notices": []}
    for ev in events:
        if ev["type"] == "stop":
            out.update(stop=ev["reason"], message=ev["message"])
        elif ev["type"] == "usage":
            out["usage"] = {k: v for k, v in ev.items() if k != "type"}
        elif ev["type"] == "notice":
            out["notices"].append(ev)
        elif ev["type"] == "error":
            out["error"] = {k: v for k, v in ev.items() if k != "type"}
        elif ev["type"] == "start":
            out.update(provider=ev["provider"], model=ev["model"])
    return out


def sse(event):
    return f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")


class EventReader:
    """A chat's events as the bytes of a server-sent-event stream, read like an HTTP response: what streams.Stream
    pumps, so the page reads an AI answer the way it reads any streaming response (GET /api/stream/<id>)."""

    def __init__(self, events, chat):
        self.events, self.chat, self.done = iter(events), chat, False

    def read1(self, n=-1):
        if self.done:
            return b""
        try:
            return sse(next(self.events))
        except StopIteration:
            self.done = True
            return b""

    def close(self):
        self.done = True
        self.chat.stop()


# ---------------------------------------------------------------- models, a test call, what is set up
def _fetch(root, p, key):
    mod = module_for(p)
    local = bool(p["spec"].get("local")) or settings.loopback(settings.origin(p["base"])[1])

    def fetch(method, url, headers):
        resp = send(root, p, method, url, {**headers, **mod.auth(key, p)}, None, key, local)
        if resp.status >= 400:
            raise error_from(resp, p, "", key)
        return resp.json()
    return fetch


def list_models(root, pid):
    """The models to offer for a provider: its live list when it answers, with ApiMan's suggestions marked; the
    suggestions alone (and why) when it doesn't. Any other model id can still be typed."""
    p = settings.provider(pid)
    key, _ = keys.get(p)
    suggested = list(dict.fromkeys([m for m in [p["model"], *p["spec"]["suggest"]] if m]))
    try:
        if p["spec"]["key"] is True and not key:
            raise AiError("no_key", f"No API key for {p['name']} yet: these are suggestions.")
        rows = module_for(p).models(p, _fetch(root, p, key))
        ids = {m["id"] for m in rows}
        rows.sort(key=lambda m: (m["id"] not in suggested, suggested.index(m["id"]) if m["id"] in suggested else 0, m["id"]))
        return {"provider": p["id"], "source": "live", "default": p["model"],
                "models": [{**m, **({"suggested": True} if m["id"] in suggested else {})} for m in rows[:500]]
                + [{"id": m, "name": m, "suggested": True, "unlisted": True} for m in suggested if m not in ids and rows]}
    except AiError as e:
        return {"provider": p["id"], "source": "defaults", "default": p["model"], "models": [{"id": m, "name": m, "suggested": True} for m in suggested],
                "error": {"code": e.code, "message": e.message}}


def test(root, the_stores, pid, model=None):
    """One tiny request, to prove the provider, the key and the model work."""
    started = time.monotonic()
    body = {"provider": pid, "model": model, "messages": [{"role": "user", "content": "Reply with the single word: ready"}], "stream": False, "maxTokens": 2048}
    out = collect(run(root, the_stores, body))
    ms = round((time.monotonic() - started) * 1000)
    if out.get("error"):
        return {"ok": False, "ms": ms, "error": out["error"], **({"model": out["model"]} if out.get("model") else {})}
    return {"ok": True, "ms": ms, "model": out.get("model"), "reply": text_of(out["message"]["content"])[:200], "usage": out.get("usage")}


def providers_state(root, check=False):
    """Every configured provider: whether it has a key (and where from, never the key) and, for one on this
    computer or when check is asked, whether it answers."""
    out = []
    for cfg in settings.load()["providers"]:
        p = settings.provider(cfg["id"])
        state = keys.state(p)
        needs = p["spec"]["key"] is True
        row = {"id": p["id"], "kind": p["kind"], "name": p["name"], "model": p["model"], "wire": p["wire"], "local": bool(p["spec"].get("local")),
               **({"baseUrl": p["baseUrl"]} if p.get("baseUrl") else {}), "needsKey": needs, **state,
               "configured": bool(state["hasKey"] or not needs), "reachable": None}
        if row["local"] or (check and row["configured"]):
            try:
                module_for(p).models(p, _fetch(root, p, keys.get(p)[0]))
                row["reachable"] = True
            except AiError as e:
                row.update(reachable=False, error={"code": e.code, "message": e.message})
        out.append(row)
    return out
