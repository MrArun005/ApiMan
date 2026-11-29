"""Network settings for sending requests: client certificates (mutual TLS) per host, extra trusted CA certificates, and
a proxy. Kept in <data>/.apiman/network.json (owner-only, ignored by git): certificate paths and a proxy belong to this
computer, not to a shared collection. A key's passphrase is stored there and never sent back to the page.

Shape: {"certificates": [{"host", "cert", "key", "passphrase"}], "caFile": path, "proxy": {"mode": "system" | "none" |
"custom", "url", "bypass"}}. "system" uses the HTTP(S)_PROXY and NO_PROXY environment variables (the default, as before).
"""
import base64
import http.client
import json
import os
import re
import ssl
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

from . import config
from .stores import private_dir

FILE = "network.json"
MAX_CERTS = 50
HOST_RE = re.compile(r"^(\*\.)?[A-Za-z0-9.-]+(:\d{1,5})?$")


DEFAULTS = {"certificates": [], "caFile": "", "proxy": {"mode": "system", "url": "", "bypass": ""}}


def _pw(passphrase):
    """The key's passphrase for OpenSSL, as a callback: an encrypted key with none fails ("bad decrypt") instead of
    OpenSSL asking for one on the server's terminal, where the request would wait forever."""
    return lambda: (passphrase or "").encode("utf-8")


MASK = "\u2022\u2022\u2022"


def _hide_password(url):
    u = urllib.parse.urlsplit(url)
    if not u.password:
        return url
    return urllib.parse.urlunsplit(u._replace(netloc=f"{u.username}:{MASK}@{u.hostname}{f':{u.port}' if u.port else ''}"))


def _path(root):
    return private_dir(root) / FILE


def load(root):
    """The settings as stored (with passphrases); defaults when there are none."""
    try:
        data = json.loads(_path(root).read_text("utf-8"))
    except (OSError, ValueError):
        data = {}
    certs = [c for c in data.get("certificates") or [] if isinstance(c, dict)]
    proxy = data.get("proxy") if isinstance(data.get("proxy"), dict) else {}
    return {"certificates": certs, "caFile": str(data.get("caFile") or ""),
            "proxy": {"mode": proxy.get("mode") if proxy.get("mode") in ("system", "none", "custom") else "system",
                      "url": str(proxy.get("url") or ""), "bypass": str(proxy.get("bypass") or "")}}


def public(root):
    """What the page sees: passphrases replaced by whether there is one."""
    s = load(root)
    s["certificates"] = [{"host": c.get("host", ""), "cert": c.get("cert", ""), "key": c.get("key", ""), "hasPassphrase": bool(c.get("passphrase"))}
                         for c in s["certificates"]]
    s["proxy"]["url"] = _hide_password(s["proxy"]["url"])  # the proxy's password stays on the server too
    return s


def _file(p, what):
    p = str(p or "").strip()
    if not p:
        return ""
    full = Path(p).expanduser()
    if not full.is_file():
        raise ValueError(f"{what}: no file at {p}")
    return str(full)


def save(root, body):
    """Check and store new settings. A certificate sent without "passphrase" keeps the one stored for the same host and
    files; every certificate and key is loaded once, so a wrong passphrase or a mismatched key is said now, not at Send."""
    if not isinstance(body, dict):
        raise ValueError("Invalid settings")
    old = {(c.get("host"), c.get("cert"), c.get("key")): c.get("passphrase") for c in load(root)["certificates"]}
    certs = []
    for c in (body.get("certificates") or [])[:MAX_CERTS]:
        if not isinstance(c, dict):
            raise ValueError("Invalid certificate entry")
        host = str(c.get("host") or "").strip().lower()
        if not HOST_RE.match(host):
            raise ValueError(f"Host '{host[:80]}' isn't valid: a host name like api.example.com, *.example.com or api.example.com:8443.")
        cert, key = _file(c.get("cert"), f"Certificate for {host}"), _file(c.get("key"), f"Key for {host}")
        if not cert:
            raise ValueError(f"Choose the certificate file (PEM) for {host}.")
        passphrase = c["passphrase"] if isinstance(c.get("passphrase"), str) else old.get((host, cert, key))
        try:
            ssl.create_default_context().load_cert_chain(cert, key or None, _pw(passphrase))
        except ssl.SSLError as e:
            raise ValueError(f"The certificate for {host} can't be used: {getattr(e, 'reason', None) or e} (a PEM certificate, its key, and the key's passphrase if it has one).")
        except OSError as e:
            raise ValueError(f"The certificate for {host} can't be read: {e}")
        certs.append({"host": host, "cert": cert, "key": key, **({"passphrase": passphrase} if passphrase else {})})
    ca = _file(body.get("caFile"), "CA certificates")
    if ca:
        try:
            ssl.create_default_context().load_verify_locations(cafile=ca)
        except (ssl.SSLError, OSError) as e:
            raise ValueError(f"The CA certificates can't be used: {e}")
    proxy = body.get("proxy") if isinstance(body.get("proxy"), dict) else {}
    mode = proxy.get("mode") if proxy.get("mode") in ("system", "none", "custom") else "system"
    url = str(proxy.get("url") or "").strip()
    if mode == "custom":
        u = urllib.parse.urlsplit(url if "://" in url else f"http://{url}")
        if u.password == MASK:  # the page shows the stored password masked: keep it when the address is the same
            stored = urllib.parse.urlsplit(load(root)["proxy"]["url"])
            if stored.password and (stored.username, stored.hostname, stored.port) == (u.username, u.hostname, u.port):
                u = u._replace(netloc=stored.netloc)
            else:
                raise ValueError("Proxy: type the password again (the address changed).")
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ValueError("Proxy: an address like http://proxy.example.com:3128 (user:password@ before the host if it needs a sign-in).")
        url = urllib.parse.urlunsplit(u)
    data = {"certificates": certs, "caFile": ca, "proxy": {"mode": mode, "url": url, "bypass": str(proxy.get("bypass") or "").strip()}}
    d = private_dir(root)
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, d / FILE)
    return public(root)


def _host_matches(pattern, host, port):
    pat_host, _, pat_port = pattern.partition(":")
    if pat_port and str(port) != pat_port:
        return False
    if pat_host.startswith("*."):
        return host.endswith(pat_host[1:]) and host != pat_host[2:]
    return host == pat_host


def cert_for(settings, host, port):
    """The client certificate for this host: an exact host (and port) first, then a wildcard."""
    host = (host or "").lower()
    certs = settings["certificates"]
    for c in sorted(certs, key=lambda c: (c["host"].startswith("*."), ":" not in c["host"])):
        if _host_matches(c["host"], host, port):
            return c
    return None


def bypassed(settings, host):
    """True when a custom proxy must not be used for this host (its bypass list: names, .suffixes, *)."""
    host = (host or "").lower()
    for item in re.split(r"[,\s]+", settings["proxy"]["bypass"].lower()):
        item = item.strip()
        if not item:
            continue
        if item == "*" or host == item.lstrip("*.") or (item.startswith((".", "*.")) and host.endswith(item.lstrip("*"))):
            return True
    return False


class CustomProxy(urllib.request.ProxyHandler):
    """The custom proxy, decided on every hop (a redirect to a bypassed host goes direct, and back again), with only
    its own bypass list: the environment's NO_PROXY and the system's settings don't apply to it."""

    def __init__(self, settings):
        p = settings["proxy"]["url"]
        super().__init__({"http": p, "https": p})
        self.settings = settings

    def proxy_open(self, req, proxy, type):
        if bypassed(self.settings, urllib.parse.urlsplit(req.full_url).hostname):
            return None
        proxy_type, user, password, hostport = urllib.request._parse_proxy(proxy)
        if user and password:
            creds = base64.b64encode(f"{urllib.parse.unquote(user)}:{urllib.parse.unquote(password)}".encode()).decode("ascii")
            req.add_header("Proxy-authorization", "Basic " + creds)
        req.set_proxy(urllib.parse.unquote(hostport), proxy_type or req.type)
        return None  # http and https are handled by the next handlers through the proxy


def proxy_handler(settings, url):
    """The urllib ProxyHandler for a request: the environment's (system), none, or the custom proxy."""
    mode = settings["proxy"]["mode"]
    if mode == "none":
        return urllib.request.ProxyHandler({})
    if mode == "custom" and settings["proxy"]["url"]:
        return CustomProxy(settings)
    return urllib.request.ProxyHandler()  # system: HTTP_PROXY, HTTPS_PROXY, NO_PROXY


class CertHTTPSHandler(urllib.request.HTTPSHandler):
    """HTTPS with a TLS context chosen per host, so a client certificate is only ever shown to the host it is for, on
    every hop of a redirect too. make_ctx() builds the base context (trusted CAs, the skip-checks setting)."""

    def __init__(self, settings, make_ctx):
        super().__init__(context=make_ctx())
        self.settings, self.make_ctx, self.used = settings, make_ctx, None
        self._ctxs = {}

    def https_open(self, req):
        target = getattr(req, "_tunnel_host", None) or req.host  # through a proxy, the host behind the tunnel
        u = urllib.parse.urlsplit(f"//{target}")
        host, port = u.hostname, u.port or 443
        cert = cert_for(self.settings, host, port)
        key = cert["host"] if cert else ""
        if key not in self._ctxs:
            ctx = self.make_ctx()
            if cert:
                ctx.load_cert_chain(cert["cert"], cert.get("key") or None, _pw(cert.get("passphrase")))
            self._ctxs[key] = ctx
        if cert:
            self.used = cert["host"]
        return self.do_open(http.client.HTTPSConnection, req, context=self._ctxs[key])


def base_context_factory(settings, insecure):
    def make():
        ctx = config.tls_context()
        if config.CA_FILE:
            ctx.load_verify_locations(cafile=config.CA_FILE)
        if settings["caFile"]:
            ctx.load_verify_locations(cafile=settings["caFile"])
        if insecure:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return make
