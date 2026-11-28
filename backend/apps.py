"""Is the app under test up? Checks an app's address, and scans this computer's common development ports."""
import concurrent.futures
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config

COMMON_PORTS = (3000, 3001, 3030, 4000, 4200, 5000, 5001, 5173, 5174, 5500, 5600, 7000, 8000, 8001, 8080, 8081, 8082,
                8443, 8888, 9000, 9090, 1337)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None  # a redirect is an answer: the app is up


def app_check(url, timeout=1.5):
    """Is an app answering at this URL? {url, up, status, ms, title}. Any HTTP answer counts as up (even a 404)."""
    u = urllib.parse.urlsplit(str(url))
    if u.scheme not in ("http", "https") or not u.hostname:
        return {"url": url, "up": False, "error": "Not an http(s) URL"}
    # Only the app's address (scheme, host, port) is asked: never a path or query from an environment value
    # (a reset link or a webhook must not be called just by opening the dashboard), and redirects aren't followed.
    origin = f"{u.scheme}://{u.netloc.rsplit('@', 1)[-1]}/"
    started = time.time()
    try:
        req = urllib.request.Request(origin, method="GET", headers={"User-Agent": "ApiMan app check"})
        ctx = ssl.create_default_context(cafile=config.CA_FILE) if u.scheme == "https" else None
        handlers = [_NoRedirect()] + ([urllib.request.HTTPSHandler(context=ctx)] if ctx else [])
        try:
            r = urllib.request.build_opener(*handlers).open(req, timeout=timeout)
            status, body, server_name = r.status, r.read(65536), r.headers.get("Server", "")
        except urllib.error.HTTPError as e:
            status, body, server_name = e.code, e.read(65536), e.headers.get("Server", "")
        m = re.search(rb"<title[^>]*>([^<]{1,120})", body, re.I)
        return {"url": url, "up": True, "status": status, "ms": round((time.time() - started) * 1000), "server": server_name,
                "title": m.group(1).decode("utf-8", "replace").strip() if m else ""}
    except Exception as e:  # refused, timed out, TLS...
        return {"url": url, "up": False, "error": str(getattr(e, "reason", e))[:200]}


def app_scan():
    """Apps listening on this computer's common development ports (never ApiMan's own)."""
    def open_port(port):
        for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            try:
                with socket.socket(family) as sk:
                    sk.settimeout(0.25)
                    if sk.connect_ex((host, port)) == 0:
                        return True
            except OSError:
                continue
        return False
    ports = [x for x in COMMON_PORTS if x != config.SERVER_PORT]
    with concurrent.futures.ThreadPoolExecutor(16) as pool:
        up = [x for x, ok in zip(ports, pool.map(open_port, ports)) if ok]
        found = pool.map(lambda x: app_check(f"http://localhost:{x}/"), up)
        return [a for a in found if "airtunes" not in a.get("server", "").lower()]  # macOS AirPlay listens on 5000/7000
