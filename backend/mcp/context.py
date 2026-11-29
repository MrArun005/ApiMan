"""What a tool, resource or prompt works with: the data folder (ApiMan), one call's Context (cancellation, progress,
the secrets it used), and the masking every result goes through before it leaves (Masker)."""
import html
import json
import re
import threading
import time
import urllib.parse
from pathlib import Path

from .. import instance, masking, stores

MASK = "•••"
PLACEHOLDER = re.compile(r"\s*(?:(?:Bearer|Basic|Token)\s+)?{{\s*[^{}]+?\s*}}\s*", re.I)  # a reference to a variable is not a secret


class Cancelled(Exception):
    """The client cancelled the request: stop, and send nothing."""


class ApiMan:
    """The data folder: collections, environments and Robot projects, read through the server's own stores."""

    def __init__(self, data, the_stores=None):
        self.stores = the_stores or stores.make_stores(Path(data).expanduser().resolve())
        self.root = self.stores["collections"].root

    def collections(self):
        return self.stores["collections"].list()

    def find_collection(self, ref):
        ref = str(ref or "").strip()
        rows = self.collections()
        hit = next((c for c in rows if c["id"] == ref), None) or next((c for c in rows if c["name"].lower() == ref.lower()), None)
        if not hit:
            raise ValueError(f"No collection {ref!r}. Collections: {', '.join(c['name'] for c in rows) or 'none'}.")
        return hit, self.stores["collections"].get(hit["id"])

    def environments(self):
        return [e for e in self.stores["environments"].list() if e["id"] != "globals.json"]

    def env_values(self, ref):
        if not ref:
            return {}, None
        rows = self.environments()
        hit = next((e for e in rows if e["id"] == ref), None) or next((e for e in rows if e["name"].lower() == str(ref).lower()), None)
        if not hit:
            raise ValueError(f"No environment {ref!r}. Environments: {', '.join(e['name'] for e in rows) or 'none'}.")
        doc = self.stores["environments"].get(hit["id"])
        return {v["key"]: str(v.get("value", "")) for v in doc.get("values", []) if v.get("key") and v.get("enabled", True) is not False}, hit

    def globals(self):
        try:
            doc = self.stores["environments"].get("globals.json")
            return {v["key"]: str(v.get("value", "")) for v in doc.get("values", []) if v.get("key") and v.get("enabled", True) is not False}
        except (FileNotFoundError, ValueError, KeyError):
            return {}


class Context:
    """One call. A handler reads ctx.app, tells ctx.hide() about every secret it used (they are masked in whatever
    it returns), calls ctx.check() in long loops and may report ctx.progress()."""

    def __init__(self, app, cancelled=None, progress=None):
        self.app = app
        self.cancelled = cancelled or threading.Event()
        self.secrets = set()
        self._progress = progress

    def hide(self, *values):
        self.secrets.update(str(v) for v in values if v and len(str(v)) >= 3)

    def check(self):
        if self.cancelled.is_set():
            raise Cancelled()

    def progress(self, done, total=None, message=None):
        if self._progress:
            self._progress(done, total, message)


# ---------------------------------------------------------------- masking
def hider(secrets):
    """Replaces every secret value (and its URL-encoded, JSON-escaped and HTML-escaped forms) with •••."""
    forms = sorted({f for v in secrets if v and len(v) >= 3
                    for f in (v, urllib.parse.quote(v, safe=""), urllib.parse.quote_plus(v), json.dumps(v)[1:-1], html.escape(v))}, key=len, reverse=True)

    def hide(text):
        text = str(text)
        for f in forms:
            text = text.replace(f, MASK)
        return text
    return hide


_SAVED = {}  # data folder -> (checked at, signature, secrets)
_SAVED_LOCK = threading.Lock()
AUTH_SECRET_KEYS = ("token", "password", "value", "accessToken", "clientSecret", "secretKey", "refreshToken")


def _var_secrets(rows, out):
    for v in rows or []:
        if not isinstance(v, dict) or not v.get("key"):
            continue
        val = str(v.get("value", ""))
        # a Secret variable's value is hidden from 4 characters; a secret-looking name alone needs a value long
        # enough that hiding it everywhere can't blank ordinary words ("dev", "300")
        if (v.get("type") == "secret" and len(val) >= 4) or (masking.secret_name(v["key"]) and len(val) >= 8):
            if "{{" not in val:
                out.add(val)


def _auth_secrets(owner, out):
    auth = owner.get("auth") if isinstance(owner, dict) else None
    if isinstance(auth, dict):
        for p in auth.get(auth.get("type"), []) or []:
            val = str(p.get("value", "")) if isinstance(p, dict) else ""
            if isinstance(p, dict) and p.get("key") in AUTH_SECRET_KEYS and len(val) >= 4 and "{{" not in val:
                out.add(val)


def _walk_auth(items, out, depth=0):
    for it in items or []:
        if not isinstance(it, dict) or depth > 30:
            continue
        _auth_secrets(it, out)
        if isinstance(it.get("request"), dict):
            _auth_secrets(it["request"], out)
        if isinstance(it.get("item"), list):
            _walk_auth(it["item"], out, depth + 1)


def forget_saved(app):
    """What a tool just wrote may be a secret: the next answer reads the saved ones afresh instead of from the last 2 seconds."""
    with _SAVED_LOCK:
        _SAVED.pop(str(app.root), None)


def saved_secrets(app):
    """The secret values saved in the data folder: Secret-type and secret-named variables of every environment, of
    Globals and of every collection, and credentials written into a collection's auth. Read again when the folder
    changes (at most every 2 seconds)."""
    key = str(app.root)
    with _SAVED_LOCK:
        hit = _SAVED.get(key)
        if hit and time.monotonic() - hit[0] < 2:
            return hit[2]
    sig = instance.data_signature(app.root)
    with _SAVED_LOCK:
        hit = _SAVED.get(key)
        if hit and hit[1] == sig:
            _SAVED[key] = (time.monotonic(), sig, hit[2])
            return hit[2]
    out = set()
    for e in app.stores["environments"].list():
        try:
            _var_secrets(app.stores["environments"].get(e["id"]).get("values"), out)
        except (OSError, ValueError, KeyError, AttributeError):
            pass
    for c in app.stores["collections"].list():
        try:
            col = app.stores["collections"].get(c["id"])
        except (OSError, ValueError, KeyError):
            continue
        _var_secrets(col.get("variable"), out)
        _auth_secrets(col, out)
        _walk_auth(col.get("item"), out)
    with _SAVED_LOCK:
        if len(_SAVED) > 8:
            _SAVED.clear()
        _SAVED[key] = (time.monotonic(), sig, frozenset(out))
    return _SAVED[key][2]


class Masker:
    """Masks a result before it leaves, whatever produced it: every saved secret value and every value the handler
    named with ctx.hide() is replaced in every string, and fields with a secret-looking name (password, token,
    api_key…) are blanked. protocol.py runs it on every tool result, resource and prompt; a handler can't skip it."""

    def __init__(self, app, extra=()):
        try:
            saved = saved_secrets(app)
        except Exception:  # an unreadable folder must never turn masking off for what the handler named
            saved = ()
        self.hide = hider(set(saved) | set(extra))

    def value(self, v, depth=0):
        if isinstance(v, str):
            return self.hide(v)
        if depth > 60:
            return MASK
        if isinstance(v, dict):
            return {self.hide(k) if isinstance(k, str) else k:
                    MASK if isinstance(k, str) and masking.secret_name(k) and isinstance(x, str) and x != "" and not PLACEHOLDER.fullmatch(x)
                    else self.value(x, depth + 1) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [self.value(x, depth + 1) for x in v]
        return v
