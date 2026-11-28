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
