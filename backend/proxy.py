"""Sending a request for the page: URL encoding, response decoding, cookies, redirects that never carry credentials
or a body to another site, and the refusal to call ApiMan itself."""
import base64
import http.cookiejar
import ipaddress
import os
import re
import socket
import ssl
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

from . import config, netconfig, streams
from .config import TOKEN_HEADER
from .stores import private_dir

METHOD_RE = re.compile(r"^[A-Z]{1,16}$")
MAX_RESPONSE = 20 * 1024 * 1024   # what we read back from the target API


def targets_self(url):
    """True when a URL points at this ApiMan server (any loopback/unspecified address on our port)."""
    if config.SERVER_PORT is None:
        return False
    u = urllib.parse.urlsplit(url)
    port = u.port or (443 if u.scheme == "https" else 80)
    if port != config.SERVER_PORT or not u.hostname:
        return False
    host = u.hostname.strip("[]")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        addrs = {ipaddress.ip_address(host)}
    except ValueError:
        try:
            addrs = {ipaddress.ip_address(i[4][0]) for i in socket.getaddrinfo(host, port)}
        except OSError:
            return False
    addrs = {getattr(a, "ipv4_mapped", None) or a for a in addrs}  # ::ffff:127.0.0.1 is loopback too
    return any(a.is_loopback or a.is_unspecified or (a.version == 4 and a in ipaddress.ip_network("0.0.0.0/8")) for a in addrs)


# Allowlist, not denylist: custom credential headers (X-Api-Key, X-Auth-Token, ...) can have any name.
CROSS_ORIGIN_SAFE_HEADERS = {"accept", "accept-language", "accept-encoding", "user-agent", "content-type"}


class RedirectRefused(Exception):
    pass


try:
    import brotli  # optional: Content-Encoding: br is decoded only when it's installed
except ImportError:
    brotli = None
URL_SAFE = "/%:@!$&'()*+,;=-._~"  # kept as typed; everything else (spaces, non-ASCII, control chars) is percent-encoded


def encode_url(url):
    """(url ready for the wire, (user, password) or None). Spaces and non-ASCII in the path and query are
    percent-encoded (existing %XX kept), a non-ASCII host becomes IDNA, user:password@ is taken out (it becomes
    Basic auth) and the #fragment, never sent, is dropped."""
    u = urllib.parse.urlsplit(url.strip())
    userinfo, _, hostport = u.netloc.rpartition("@")
    cred = None
    if userinfo:
        user, _, pw = userinfo.partition(":")
        cred = (urllib.parse.unquote(user), urllib.parse.unquote(pw))
    m = re.fullmatch(r"(\[[^\]]*\]|[^:\[\]]*)(:\d*)?", hostport)
    if not m or not m.group(1):
        raise ValueError(f"Invalid host in the URL: {hostport or '(empty)'}")
    host, port = m.group(1), m.group(2) or ""
    if not host.startswith("[") and not host.isascii():
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            raise ValueError(f"Invalid host in the URL: {host}") from None
    path = urllib.parse.quote(u.path, safe=URL_SAFE)
    query = urllib.parse.quote(u.query, safe=URL_SAFE + "?")
    return urllib.parse.urlunsplit((u.scheme, host + port, path, query, "")), cred


def decode_body(raw, encoding):
    """(body, note): the response decoded by its Content-Encoding (gzip, deflate, br), at most MAX_RESPONSE bytes
    out (a small zip bomb can't fill memory); note says why it couldn't be, and the raw bytes are kept."""
    enc = (encoding or "").strip().lower()
    if enc in ("", "identity") or not raw:
        return raw, None
    try:
        if enc in ("gzip", "x-gzip", "deflate"):
            for wbits in ((16 + zlib.MAX_WBITS,) if enc != "deflate" else (zlib.MAX_WBITS, -zlib.MAX_WBITS)):
                try:  # deflate: zlib-wrapped as the spec says, or raw deflate as many servers send it
                    d = zlib.decompressobj(wbits)
                    return d.decompress(raw, MAX_RESPONSE + 1), None
                except zlib.error:
                    if wbits == -zlib.MAX_WBITS or enc != "deflate":
                        raise
        if enc == "br":
            if not brotli:
                return raw, "The response is Brotli-compressed (br); install the brotli package to read it."
            d, out, size = brotli.Decompressor(), [], 0
            for i in range(0, len(raw), 4096):  # a little at a time: stop as soon as the cap is passed (a bomb never fills memory)
                chunk = raw[i:i + 4096]
                try:
                    part = d.process(chunk, output_buffer_limit=MAX_RESPONSE + 1 - size)
                except TypeError:  # older brotli without output_buffer_limit: 4 KB in still bounds each step
                    part = d.process(chunk)
                out.append(part)
                size += len(part)
                if size > MAX_RESPONSE:
                    break
            return b"".join(out)[:MAX_RESPONSE + 1], None
    except (zlib.error, OSError, Exception) as e:  # brotli.error isn't an OSError
        return raw, f"Couldn't decode the {enc} response: {e}"
    return raw, f"Unknown Content-Encoding: {enc}"


class CookieStore:
    """One cookie jar per data folder (<data>/.apiman/cookies.txt, owner-only), like Postman's: cookies set by a
    response are sent with later requests to the same site and inside a redirect chain, by the domain, path, expiry
    and Secure rules of http.cookiejar."""
    _lock = threading.Lock()
    _jars = {}

    @classmethod
    def jar(cls, root):
        root = str(Path(root).resolve())
        with cls._lock:
            if root not in cls._jars:
                jar = http.cookiejar.MozillaCookieJar(str(Path(root) / ".apiman" / "cookies.txt"))
                try:
                    jar.load(ignore_discard=True)
                except (OSError, http.cookiejar.LoadError):
                    pass
                cls._jars[root] = jar
            return cls._jars[root]

    @classmethod
    def save(cls, root):
        jar = cls.jar(root)
        with cls._lock:
            private_dir(root)
            fd, tmp = tempfile.mkstemp(dir=Path(root) / ".apiman", suffix=".tmp")
            os.close(fd)
            try:
                jar.save(tmp, ignore_discard=True)  # session cookies too: like Postman, they last until you clear them
                os.chmod(tmp, 0o600)
                os.replace(tmp, jar.filename)
            except OSError:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    @staticmethod
    def row(c):
        return {"domain": c.domain, "path": c.path, "name": c.name, "value": c.value or "", "expires": c.expires,
                "secure": bool(c.secure), "httpOnly": c.has_nonstandard_attr("HttpOnly")}

    @classmethod
    def list(cls, root, url=None):
        jar = cls.jar(root)
        if url:  # the cookies a request to url would send: domain, path, Secure and expiry
            u = urllib.parse.urlsplit(url)
            host, path = (u.hostname or "").lower(), u.path or "/"
            ok = lambda c: ((host == c.domain.lstrip(".") or host.endswith("." + c.domain.lstrip("."))) and path.startswith(c.path or "/")
                            and (not c.secure or u.scheme == "https") and not c.is_expired())
            return [cls.row(c) for c in jar if ok(c)]
        return [cls.row(c) for c in jar if not c.is_expired()]

    @classmethod
    def delete(cls, root, domain=None, path=None, name=None):
        jar = cls.jar(root)
        try:
            if domain is None:
                jar.clear()
            else:
                jar.clear(domain, path, name) if name else jar.clear(domain)
        except KeyError:
            pass
        cls.save(root)

    @classmethod
    def set(cls, root, body):
        if not isinstance(body, dict) or not str(body.get("domain") or "").strip() or not str(body.get("name") or "").strip():
            raise ValueError("A cookie needs a domain and a name.")
        domain, name = str(body["domain"]).strip().lower(), str(body["name"]).strip()
        if any(c in name + str(body.get("value", "")) for c in ";\r\n"):
            raise ValueError("A cookie's name and value can't contain ; or line breaks.")
        expires = body.get("expires")
        c = http.cookiejar.Cookie(0, name, str(body.get("value", "")), None, False, domain, True, domain.startswith("."),
                                  str(body.get("path") or "/"), True, bool(body.get("secure")),
                                  int(expires) if isinstance(expires, (int, float)) and expires > 0 else None,
                                  not expires, None, None, {"HttpOnly": None} if body.get("httpOnly") else {})
        cls.jar(root).set_cookie(c)
        cls.save(root)


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Follows redirects like Postman and browsers (307/308 keep the method and body; 301/302/303 become GET, HEAD
    stays HEAD), but only harmless headers survive a change of origin."""
    http_error_308 = urllib.request.HTTPRedirectHandler.http_error_302  # Python < 3.11 doesn't follow 308

    def __init__(self, names=None, limit=10):
        super().__init__()
        self.stripped = []  # header names dropped on cross-origin redirects, reported to the UI as the user typed them
        self.names = names or {}
        self.max_redirections = limit
        self.hops = 0
        self.body_refused = None  # a 307/308 to another site that would have re-sent the body

    @staticmethod
    def origin(url):
        u = urllib.parse.urlsplit(url)
        return u.scheme, u.hostname, u.port or (443 if u.scheme == "https" else 80)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if targets_self(newurl):
            raise RedirectRefused("Refused a redirect to ApiMan's own local server.")
        if urllib.parse.urlsplit(newurl).scheme.lower() not in ("http", "https"):
            raise RedirectRefused(f"Refused redirect to a non-HTTP URL: {newurl}")
        if code not in (301, 302, 303, 307, 308):
            return None
        try:
            newurl = encode_url(newurl)[0]  # a Location with spaces or non-ASCII characters
        except ValueError as e:
            raise RedirectRefused(f"Refused a redirect to an invalid URL: {e}") from None
        method = req.get_method()
        if code in (307, 308) and req.data and self.origin(req.full_url) != self.origin(newurl):
            # the body (a login form, a token) would go to another site: not followed, the 3xx is the answer
            self.body_refused = newurl
            return None
        if code in (307, 308):  # the same request again, body and all
            data = req.data
        else:
            method, data = ("HEAD" if method == "HEAD" else "GET"), None
        hdrs = {k: v for k, v in req.headers.items() if data is not None or k.lower() not in ("content-length", "content-type")}
        new = urllib.request.Request(newurl, data=data, headers=hdrs, origin_req_host=req.origin_req_host,
                                     unverifiable=True, method=method)
        self.hops += 1
        old_origin, new_origin = self.origin(req.full_url), self.origin(new.full_url)
        if old_origin[0] == "https" and new_origin[0] != "https":
            raise RedirectRefused(f"Refused redirect from HTTPS to insecure {new.full_url}")
        if old_origin != new_origin:
            # urllib only copies req.headers (never unredirected_hdrs) into the new request.
            kept = {k: v for k, v in new.headers.items() if k.lower() in CROSS_ORIGIN_SAFE_HEADERS}
            self.stripped += [self.names.get(k.lower(), k) for k in new.headers
                              if k not in kept and self.names.get(k.lower(), k) not in self.stripped]
            new.headers = kept
        return new


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Returns the 3xx response itself (the 'Follow redirects' setting is off)."""

    def redirect_request(self, *args, **kwargs):
        return None


def connect_error(url, reason):
    """A plain-language connection error instead of '[Errno 61] Connection refused'."""
    host = urllib.parse.urlsplit(url).netloc.rpartition("@")[2]  # never user:password@
    if isinstance(reason, ConnectionRefusedError):
        return f"Connection refused by {host}: nothing is listening there. Is the server running, or the VPN connected?"
    if isinstance(reason, socket.gaierror):
        return f"Couldn't find {host}: the name doesn't resolve. Check the URL, or connect to the VPN."
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return f"{host} didn't answer in time."
    return f"Could not connect to {host}: {getattr(reason, 'strerror', None) or reason}"


def send(spec, root=None):
    """Execute one HTTP request exactly as described by the UI (variables, auth and scripts already applied).
    root: the data folder, whose cookie jar the request uses (spec.cookies false: none)."""
    if not isinstance(spec, dict):
        return {"error": "Invalid request"}
    headers_in = spec.get("headers") or []
    if not isinstance(headers_in, list) or not all(isinstance(h, list) and len(h) == 2 for h in headers_in):
        return {"error": "Invalid headers"}
    method = str(spec.get("method", "GET")).upper()
    url = str(spec.get("url", "")).strip()
    if not METHOD_RE.match(method):
        return {"error": f"Invalid method: {method}"}
    if not re.match(r"^https?://", url, re.I):
        return {"error": "URL must start with http:// or https://"}
    for k, v in headers_in:  # a line break would start a new header (header injection): say which one, plainly
        if any(c in f"{k}{v}" for c in "\r\n\0"):
            return {"error": f"Header '{str(k).strip()[:60]}' contains a line break: remove it to send the request."}
        if not str(k).strip() or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", str(k).strip()):
            return {"error": f"Header name '{str(k)[:60]}' isn't valid: use letters, digits and - only."}
    try:
        url, cred = encode_url(url)
    except ValueError as e:
        return {"error": str(e)}
    if cred and not any(str(k).strip().lower() == "authorization" for k, _ in headers_in):
        token = base64.b64encode(f"{cred[0]}:{cred[1]}".encode("utf-8")).decode("ascii")
        headers_in = [*headers_in, ["Authorization", f"Basic {token}"]]  # user:password@ in the URL = Basic auth, like curl
    # A custom Host naming ApiMan + a domain that re-resolves to 127.0.0.1 (DNS rebinding) would get past
    # both targets_self and the server's Host check, so such a Host header is refused outright.
    own_hosts = {f"127.0.0.1:{config.SERVER_PORT}", f"localhost:{config.SERVER_PORT}"}
    if targets_self(url) or any(str(k).strip().lower() == "host" and str(v).strip().lower() in own_hosts for k, v in headers_in):
        return {"error": "ApiMan can't send requests to its own local server."}

    if spec.get("bodyBase64") is not None:
        try:
            data = base64.b64decode(spec["bodyBase64"], validate=True)
        except ValueError:
            return {"error": "Invalid binary body"}
    else:
        body = spec.get("body")
        data = body.encode("utf-8") if isinstance(body, str) and body != "" else None
    if method == "HEAD":
        data = None  # a HEAD request has no body, whatever was typed
    if data is None and method in ("POST", "PUT", "PATCH"):
        data = b""  # send Content-Length: 0 instead of no length (some servers answer 411)

    req = urllib.request.Request(url, data=data, method=method)
    for key, value in headers_in:
        if str(key).strip().lower() == TOKEN_HEADER.lower():
            continue  # never forward ApiMan's own token
        req.add_header(str(key), str(value))
    if not req.has_header("User-agent"):
        req.add_header("User-Agent", "ApiMan/1.0")
    if not req.has_header("Accept-encoding"):  # like Postman: compressed answers are decoded below
        req.add_header("Accept-Encoding", "gzip, deflate" + (", br" if brotli else ""))

    # trusted CAs (--ca-file, Settings), client certificates per host and the proxy: Settings > Requests (backend/netconfig.py).
    # Skipping certificate checks is a last resort, opt-in in Settings (exposes you to MITM). Off by default.
    net = netconfig.load(root) if root else netconfig.DEFAULTS
    try:
        https = netconfig.CertHTTPSHandler(net, netconfig.base_context_factory(net, bool(spec.get("insecure"))))
    except (ssl.SSLError, OSError) as e:
        return {"error": f"The CA certificates in Settings can't be used: {e}"}
    try:
        limit = max(1, min(int(spec.get("maxRedirects") or 10), 50))
    except (TypeError, ValueError):
        limit = 10
    names = {str(k).strip().lower(): str(k).strip() for k, _ in headers_in}
    redirects = SafeRedirect(names, limit) if spec.get("followRedirects", True) else NoRedirect()
    handlers = [https, netconfig.proxy_handler(net, url), redirects]
    jar = CookieStore.jar(root) if root and spec.get("cookies", True) else None
    if jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(jar))  # sent and stored on every hop of a redirect too
    opener = urllib.request.build_opener(*handlers)

    start = time.perf_counter()
    limit_hit = False
    timeout = 60.0
    try:
        timeout = max(1.0, min(float(spec.get("timeout", 60) or 60), 600.0))
        resp = opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as e:   # 4xx/5xx (and unfollowed 3xx) still have a useful response
        resp = e
        limit_hit = isinstance(redirects, SafeRedirect) and str(e.msg).startswith(SafeRedirect.inf_msg)
    except RedirectRefused as e:
        return {"error": str(e)}
    except urllib.error.URLError as e:
        return {"error": connect_error(url, e.reason)}
    except (TimeoutError, socket.timeout):
        return {"error": f"No answer within {timeout:g} s: the server is slow or unreachable (the timeout is in Settings)."}
    except ssl.SSLError as e:
        return {"error": f"Secure connection failed: {getattr(e, 'reason', None) or e}. For an internal certificate, add its CA in Settings > Requests (or start ApiMan with --ca-file)."}
    except Exception as e:  # anything else, in words rather than a traceback
        return {"error": f"Couldn't send the request: {e}"}
    finally:
        if jar is not None:
            CookieStore.save(root)

    # Server-Sent Events: answered now with a stream id; the page reads the events as they come (backend/streams.py)
    if spec.get("stream") and 200 <= resp.status < 300 and resp.headers.get_content_type() == "text/event-stream" \
            and not resp.headers.get("Content-Encoding") and hasattr(resp, "read1"):
        try:
            st = streams.open_stream(resp, MAX_RESPONSE, timeout)
        except ValueError as e:
            resp.close()
            return {"error": str(e)}
        return {"status": resp.status, "reason": resp.reason, "headers": list(resp.headers.items()), "body": "", "bodyBase64": None,
                "binary": False, "size": 0, "truncated": False, "timeMs": round((time.perf_counter() - start) * 1000),
                "finalUrl": resp.geturl(), "streamId": st.id, **({"clientCert": https.used} if https.used else {}),
                "redirectStripped": getattr(redirects, "stripped", []),  # the redirect warnings, as for any answer
                **({"redirectBodyRefused": redirects.body_refused} if getattr(redirects, "body_refused", None) else {}),
                **({"cookies": CookieStore.list(root, resp.geturl())} if jar is not None else {})}
    try:
        with resp:
            raw = resp.read(MAX_RESPONSE + 1)
    except Exception as e:  # read timeout, connection reset, IncompleteRead
        return {"error": f"The response broke off while downloading: {type(e).__name__}: {e}"}
    promised = resp.headers.get("Content-Length")
    no_body = method == "HEAD" or resp.status in (204, 304) or 100 <= resp.status < 200  # Content-Length describes a body that isn't sent
    if not no_body and promised and promised.isdigit() and len(raw) < min(int(promised), MAX_RESPONSE + 1):
        return {"error": f"The response broke off while downloading: received {len(raw)} of {promised} bytes."}
    elapsed_ms = round((time.perf_counter() - start) * 1000)
    wire_size = len(raw)
    encoding = resp.headers.get("Content-Encoding")
    raw, decode_note = decode_body(raw, encoding) if not no_body else (raw, None)
    truncated = len(raw) > MAX_RESPONSE or wire_size > MAX_RESPONSE
    raw = raw[:MAX_RESPONSE]
    try:
        text, b64 = raw.decode("utf-8"), None
    except UnicodeDecodeError:
        text, b64 = None, base64.b64encode(raw).decode("ascii")  # images, PDFs, zips: downloadable in the UI
    return {
        "status": resp.status,
        "reason": resp.reason,
        "headers": list(resp.headers.items()),
        "body": text,
        "bodyBase64": b64,
        "binary": text is None,
        "size": len(raw),
        "truncated": truncated,
        "timeMs": elapsed_ms,
        "finalUrl": resp.geturl(),
        **({"clientCert": https.used} if https.used else {}),  # which certificate (by host) was shown to the server
        "redirectStripped": getattr(redirects, "stripped", []),
        "redirects": getattr(redirects, "hops", 0),
        "redirectLimitHit": limit_hit,
        **({"redirectBodyRefused": redirects.body_refused} if getattr(redirects, "body_refused", None) else {}),
        **({"redirectLimit": limit} if limit_hit else {}),
        **({"encoding": encoding.strip().lower(), "wireSize": wire_size} if encoding and not decode_note and not no_body else {}),
        **({"decodeNote": decode_note} if decode_note else {}),
        **({"cookies": CookieStore.list(root, resp.geturl())} if jar is not None else {}),
    }
