"""Streaming responses (Server-Sent Events, text/event-stream): the page sees events as they arrive instead of waiting
for the server to close the connection. proxy.send hands such a response here and answers at once with a stream id;
the page polls GET /api/stream/<id>?from=n (each poll waits up to a few seconds for new data) and can stop it.

A stream ends when the server closes it, the page stops it, it reaches MAX_RESPONSE, or nothing arrives for the
request's timeout. Finished streams are forgotten a minute after their last poll, and at most MAX_STREAMS run at once.
"""
import secrets
import socket
import threading
import time

MAX_STREAMS = 8
WAIT = 8.0        # a poll waits this long for new data
KEEP = 60.0       # a finished stream is kept this long after its last poll
UNCLAIMED = 15.0  # a stream the page never asks for (its send was cancelled) is closed after this
STREAMS = {}
LOCK = threading.Lock()


class Stream:
    def __init__(self, resp, limit, timeout, on_close=None):
        self.id = secrets.token_hex(8)
        self.resp, self.limit, self.timeout, self.on_close = resp, limit, timeout, on_close
        self.chunks, self.size, self.done, self.note = [], 0, False, None
        self.started = time.time()
        self.touched = time.time()
        raw = getattr(getattr(resp, "fp", None), "raw", None)
        self.sock = getattr(raw, "_sock", None)  # Stop shuts it down: closing the file alone doesn't wake a blocked read
        self.cond = threading.Condition()
        self._decoder = None
        self.claimed = False  # the page has read it once: a send cancelled before the id came back never does
        threading.Thread(target=self._pump, daemon=True, name=f"stream-{self.id}").start()
        timer = threading.Timer(UNCLAIMED, lambda: None if self.claimed else self._finish("Nobody read the stream: it was closed."))
        timer.daemon = True
        timer.start()

    def _pump(self):
        import codecs
        dec = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            while True:
                try:
                    data = self.resp.read1(65536)
                except (TimeoutError, OSError) as e:
                    if self.done:  # stopped: the connection was closed under us
                        break
                    self._finish(f"No data for {self.timeout:g} s: the stream was closed." if "timed out" in str(e) else f"The stream broke off: {e}")
                    return
                if not data:
                    tail = dec.decode(b"", final=True)  # a last character cut in two still arrives
                    if tail:
                        with self.cond:
                            self.chunks.append(tail)
                    break
                with self.cond:
                    if self.done:
                        return
                    self.size += len(data)
                    self.chunks.append(dec.decode(data))
                    self.cond.notify_all()
                if self.size >= self.limit:
                    self._finish("The stream reached the response size limit, so ApiMan closed it.")
                    return
            self._finish(None)
        except Exception as e:  # anything else ends the stream, in words
            self._finish(f"The stream broke off: {e}")

    def _finish(self, note):
        with self.cond:
            if self.done:
                return
            self.done, self.note = True, note
            self.ended = time.time()
            self.cond.notify_all()
        try:
            if self.sock is not None:
                self.sock.shutdown(socket.SHUT_RDWR)  # wakes the read blocked in _pump and tells the server we're gone
        except OSError:
            pass
        try:
            self.resp.close()
        except Exception:
            pass
        if self.on_close:
            self.on_close()

    def stop(self):
        self._finish("Stopped.")

    def since(self, start):
        self.claimed = True
        with self.cond:
            if start >= len(self.chunks) and not self.done:
                self.cond.wait(WAIT)
            self.touched = time.time()
            return {"chunks": self.chunks[start:], "next": len(self.chunks), "done": self.done, "note": self.note, "size": self.size,
                    "ms": round(((self.ended if self.done else time.time()) - self.started) * 1000)}


def _prune():
    now = time.time()
    for sid, s in list(STREAMS.items()):
        if s.done and now - s.touched > KEEP:
            STREAMS.pop(sid, None)
        elif not s.done and now - s.touched > max(KEEP, s.timeout * 2):
            s.stop()  # nobody is reading it any more (the page went away)


def open_stream(resp, limit, timeout, on_close=None):
    with LOCK:
        _prune()
        if sum(not s.done for s in STREAMS.values()) >= MAX_STREAMS:
            raise ValueError(f"{MAX_STREAMS} streams are open already: stop one first.")
        s = Stream(resp, limit, timeout, on_close)
        STREAMS[s.id] = s
    return s


def get(sid):
    with LOCK:
        s = STREAMS.get(sid)
    if not s:
        raise FileNotFoundError(sid)
    return s


def stop_all():
    with LOCK:
        for s in STREAMS.values():
            s.stop()
        STREAMS.clear()
