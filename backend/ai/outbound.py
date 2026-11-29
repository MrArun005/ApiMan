"""Every request ApiMan makes to an AI provider goes through here.

- It goes only to the provider's own address (the fixed one of a hosted service, or the base URL in the settings):
  a URL anywhere else is refused before anything is sent.
- No redirect is followed, so a key can't be carried to another server.
- TLS uses config.tls_context() with the user's CA settings, and the user's proxy and client certificates apply
  (netconfig), exactly as for the requests they send themselves.
- Answers are capped in size and time, and a stream can be cancelled from another thread.
- The key, and anything shaped like one, is scrubbed from every error before it is shown.
"""
import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

from .. import netconfig
from ..gitrepo import scrub
from .settings import origin

MAX_JSON = 8 * 1024 * 1024        # a whole (non-streamed) answer
MAX_STREAM = 64 * 1024 * 1024     # everything a streamed answer may send
MAX_SECONDS = 900                 # one request from start to end
IDLE = 120                        # seconds without a byte (300 for a local model, which may still be loading)
USER_AGENT = "ApiMan"


class AiError(Exception):
    """A failure to show the user: code is stable for the page (docs/ai.md → Errors), message is plain words with
    nothing secret in it."""

    def __init__(self, code, message, status=None, retry_after=None):
        super().__init__(message)
        self.code, self.message, self.status, self.retry_after = code, message, status, retry_after

    def event(self):
        return {"type": "error", "code": self.code, "message": self.message, **({"status": self.status} if self.status else {}),
                **({"retryAfter": self.retry_after} if self.retry_after is not None else {})}


def clean(text, key=None):
    """Provider text made safe to show: never the key, nor anything that looks like a credential."""
    text = str(text)[:1500]
    if key:
        text = text.replace(key, "•••")
    text = re.sub(r"(?i)\b(x-api-key|api-key|x-goog-api-key|authorization|bearer|token)([\s:=\"']+)((?:bearer|basic)\s+)?[^\s\"',}]{6,}", lambda m: f"{m.group(1)}{m.group(2)}{m.group(3) or ''}•••", text)
    text = re.sub(r"\b(sk-[A-Za-z0-9_-]{8,}|AIza[0-9A-Za-z_-]{20,}|gsk_[A-Za-z0-9]{16,})", "•••", text)
    return scrub(text)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        host = urllib.parse.urlsplit(urllib.parse.urljoin(req.full_url, newurl)).hostname or "another address"
        raise AiError("redirect_refused", f"The provider answered with a redirect to {host}. ApiMan doesn't follow redirects with an API key: "
                                          "check the provider's base URL.", code)


def retry_after(headers):
    """Seconds the provider asked us to wait (Retry-After, or the millisecond form some send), or None."""
    try:
        ms = headers.get("retry-after-ms")
        if ms is not None:
            return max(0.0, float(ms) / 1000)
        v = headers.get("Retry-After")
        return max(0.0, float(v)) if v is not None else None
    except (TypeError, ValueError):
        return None


class Response:
    """An open answer: .status, .headers, then json() for a whole answer or events() for a stream of server-sent
    events. close() from any thread ends it."""

    def __init__(self, resp, started, key):
        self.resp, self.started, self.key, self.status, self.headers = resp, started, key, resp.status, resp.headers
        raw = getattr(getattr(resp, "fp", None), "raw", None)
        self.sock = getattr(raw, "_sock", None)
        self.closed = False

    def close(self):
        self.closed = True
        try:
            if self.sock is not None:
                self.sock.shutdown(socket.SHUT_RDWR)  # wakes a read that is waiting
        except OSError:
            pass
        try:
            self.resp.close()
        except Exception:
            pass

    def json(self):
        try:
            raw = self.resp.read(MAX_JSON + 1)
        except (OSError, ValueError, AttributeError) as e:
            if self.closed:
                raise AiError("cancelled", "Stopped.") from None
            raise AiError("network", f"The provider's answer broke off: {clean(e, self.key)}") from None
        finally:
            self.close()
        if len(raw) > MAX_JSON:
            raise AiError("too_large", f"The provider answered with more than {MAX_JSON // (1024 * 1024)} MB.")
        try:
            return json.loads(raw)
        except ValueError:
            raise AiError("bad_answer", "The provider's answer wasn't JSON. Is the base URL right?") from None

    def events(self):
        """(event name or None, data text) for each server-sent event, until the stream ends."""
        size, name, data = 0, None, []
        while True:
            try:
                line = self.resp.readline(1 << 20)
            except (OSError, ValueError, AttributeError) as e:  # AttributeError: closed under us from another thread (a cancel)
                if self.closed:
                    return
                raise AiError("timeout" if "timed out" in str(e) else "network",
                              "The provider stopped sending: nothing arrived for a long while." if "timed out" in str(e) else f"The stream broke off: {clean(e, self.key)}") from None
            if not line:
                if data:
                    yield name, "\n".join(data)
                return
            size += len(line)
            if size > MAX_STREAM:
                raise AiError("too_large", "The answer grew past ApiMan's size limit and was stopped.")
            if time.monotonic() - self.started > MAX_SECONDS:
                raise AiError("timeout", f"The answer took more than {MAX_SECONDS // 60} minutes and was stopped.")
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            if not text:
                if data:
                    yield name, "\n".join(data)
                name, data = None, []
            elif text.startswith(":"):
                continue
            elif text.startswith("event:"):
                name = text[6:].strip()
            elif text.startswith("data:"):
                data.append(text[5:].lstrip(" "))


def send(root, provider, method, url, headers=None, body=None, key=None, local=False):
    """Sends one request to the provider and returns its open Response, or raises AiError. A 4xx/5xx answer comes
    back as a Response too (its status says so): the provider's module knows how to read its error."""
    if origin(url) != origin(provider["base"]):
        raise AiError("refused", "That address isn't this provider's: nothing was sent.")
    settings = netconfig.load(root)
    opener = urllib.request.build_opener(netconfig.proxy_handler(settings, url),
                                         netconfig.CertHTTPSHandler(settings, netconfig.base_context_factory(settings, False)), NoRedirect())
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/event-stream",
                                                                          **({"Content-Type": "application/json"} if data is not None else {}), **(headers or {})})
    started = time.monotonic()
    try:
        return Response(opener.open(req, timeout=300 if local else IDLE), started, key)
    except urllib.error.HTTPError as e:
        return Response(e, started, key)
    except AiError:
        raise
    except (urllib.error.URLError, OSError, ValueError) as e:
        reason = getattr(e, "reason", e)
        host = urllib.parse.urlsplit(url).hostname
        if isinstance(reason, TimeoutError) or "timed out" in str(reason):
            raise AiError("timeout", f"{host} didn't answer in time.") from None
        if local:
            raise AiError("unreachable", f"Nothing is answering at {urllib.parse.urlsplit(url).netloc}. Is {provider['name']} running?") from None
        raise AiError("network", f"Couldn't reach {host}: {clean(reason, key)}") from None
