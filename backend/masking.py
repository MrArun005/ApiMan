"""Hiding credentials (passwords, tokens, API keys, user:password@) in what is logged or handed over."""
import json
import re
import urllib.parse

SECRET_HEADER_WORDS = ("authorization", "cookie", "token", "secret", "password", "passwd", "pwd", "api-key", "apikey",
                       "access-key", "private-key", "jwt", "session", "credential", "x-auth")


def secret_name(name):
    low = re.sub(r"[-_\s]", "", str(name).lower())  # api_key, api-key, API Key, apikey alike
    return any(w.replace("-", "") in low for w in SECRET_HEADER_WORDS)


def mask_pairs(query):
    """a=1&password=x&token=y with the secret values hidden (query strings and form bodies)."""
    return "&".join(f"{k}=•••" if secret_name(urllib.parse.unquote_plus(k)) else pair
                    for pair in query.split("&") for k, _, _ in [pair.partition("=")])


def mask_url(url):
    """user:password@ and ?api_key=… / ?token=… hidden in a logged URL."""
    u = urllib.parse.urlsplit(str(url))
    if "@" in u.netloc:
        u = u._replace(netloc="•••@" + u.netloc.rpartition("@")[2])
    if u.query:
        u = u._replace(query=mask_pairs(u.query))
    return urllib.parse.urlunsplit(u) if ("@" in u.netloc or u.query) else str(url)


def mask_body(text):
    """A JSON or form (a=1&password=x) body with its password, token, secret… fields hidden (other bodies as they are)."""
    if not isinstance(text, str):
        return text
    if not text.strip().startswith(("{", "[")):
        return mask_pairs(text) if re.fullmatch(r"[^\s&=]+=[^\s&]*(&[^\s&=]+=[^\s&]*)*", text.strip()) else text
    try:
        data = json.loads(text)
    except ValueError:
        return re.sub(r'("(?:[^"]*(?:password|token|secret|api[-_]?key)[^"]*)"\s*:\s*)"[^"]*"', r'\1"•••"', text, flags=re.I)

    def walk(v):
        if isinstance(v, dict):
            return {k: "•••" if secret_name(k) and not isinstance(x, (dict, list)) else walk(x) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x) for x in v]
        return v
    return json.dumps(walk(data), ensure_ascii=False, indent=2)


def mask_headers(headers):
    if not isinstance(headers, dict):
        return {}
    return {str(k): "•••" if secret_name(k) else str(v)[:2000] for k, v in headers.items()}


# ---------------------------------------------------------------- free text (what is sent to an AI provider)
CREDENTIAL_RE = re.compile(r"(?i)\b(authorization|proxy-authorization|x-api-key|api-key|x-auth-token|cookie|set-cookie)(\s*[:=]\s*)(bearer\s+|basic\s+)?[^\s\"',;}]{4,}")
URL_CREDENTIAL_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@")


def saved_secrets(the_stores):
    """The secret values saved in a data folder: Secret-type variables (from 4 characters) and variables with a
    secret-looking name (from 8) of every environment, Globals and collection, and credentials written into a
    collection's auth. Short ordinary values ("dev", "300") stay out, so hiding them can't blank ordinary words."""
    out = set()

    def variables(rows):
        for v in rows or []:
            if isinstance(v, dict) and v.get("key"):
                val = str(v.get("value", ""))
                if "{{" not in val and ((v.get("type") == "secret" and len(val) >= 4) or (secret_name(v["key"]) and len(val) >= 8)):
                    out.add(val)

    def auth(owner):
        a = owner.get("auth") if isinstance(owner, dict) else None
        if isinstance(a, dict):
            for p in a.get(a.get("type"), []) or []:
                val = str(p.get("value", "")) if isinstance(p, dict) else ""
                if isinstance(p, dict) and p.get("key") in ("token", "password", "value", "accessToken", "clientSecret", "secretKey", "refreshToken") and len(val) >= 4 and "{{" not in val:
                    out.add(val)

    def walk(items, depth=0):
        for it in items or []:
            if isinstance(it, dict) and depth < 30:
                auth(it)
                if isinstance(it.get("request"), dict):
                    auth(it["request"])
                if isinstance(it.get("item"), list):
                    walk(it["item"], depth + 1)
    for e in the_stores["environments"].list():
        try:
            variables(the_stores["environments"].get(e["id"]).get("values"))
        except (OSError, ValueError, KeyError, AttributeError):
            pass
    for c in the_stores["collections"].list():
        try:
            col = the_stores["collections"].get(c["id"])
        except (OSError, ValueError, KeyError):
            continue
        variables(col.get("variable"))
        auth(col)
        walk(col.get("item"))
    return out


def _mask_fields(v):
    if isinstance(v, dict):
        return {k: "•••" if secret_name(k) and isinstance(x, str) and x else _mask_fields(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_mask_fields(x) for x in v]
    return v


def text_masker(secrets=()):
    """A function that hides secrets in free text: each given value (and its URL-encoded and JSON-escaped forms),
    credentials in header-like text (Authorization: Bearer …), user:password@ in URLs, and the password, token and
    key fields of anything that is JSON or a form body."""
    forms = sorted({f for v in secrets if v and len(v) >= 4 for f in (v, urllib.parse.quote(v, safe=""), urllib.parse.quote_plus(v), json.dumps(v)[1:-1])}, key=len, reverse=True)

    def mask(text):
        if not isinstance(text, str) or not text:
            return text
        for f in forms:
            text = text.replace(f, "•••")
        if text.lstrip().startswith(("{", "[")):  # JSON: its password, token and key fields, leaving the text as it was written when there are none
            try:
                data = json.loads(text)
                hidden = _mask_fields(data)
                if hidden != data:
                    text = json.dumps(hidden, ensure_ascii=False)
            except ValueError:
                pass
        text = CREDENTIAL_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3) or ''}•••", text)
        return URL_CREDENTIAL_RE.sub(r"\1•••@", text)
    return mask
