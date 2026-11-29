"""MCP over stdio: one JSON-RPC message per line, UTF-8, on stdin and stdout (`ApiMan mcp`, `python3 mcp_server.py`).

It works straight from the data folder: ApiMan doesn't have to be running. Requests run on their own threads, so a
notifications/cancelled can stop one that is still going, and several can be in flight at once. Nothing but protocol
messages ever reaches stdout: anything printed (Robot runs announce themselves) goes to stderr.
"""
import argparse
import concurrent.futures
import json
import sys
import threading

from .. import instance, runs
from . import product
from .context import ApiMan
from .protocol import PARSE_ERROR, Server, error

MAX_LINE = 64 * 1024 * 1024  # one message; a longer line is not a message
WORKERS = 8


def serve(app, stdin, stdout, server=None):
    """Reads messages from stdin until it closes; writes replies to stdout. Returns when every answer is written."""
    server = server or Server()
    lock = threading.Lock()

    def send(message):
        with lock:
            stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
            stdout.flush()

    def work(msg):
        try:
            reply = server.handle(app, msg, notify=send)
            if reply is not None:
                send(reply)
        except (OSError, ValueError):  # the client went away mid-answer
            pass

    with concurrent.futures.ThreadPoolExecutor(WORKERS, thread_name_prefix="mcp") as pool:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                if len(line) > MAX_LINE:
                    raise ValueError
                msg = json.loads(line)
            except ValueError:
                send(error(None, PARSE_ERROR, "Parse error"))
                continue
            if isinstance(msg, dict) and "id" in msg and isinstance(msg.get("method"), str):
                pool.submit(work, msg)  # a request: answered when it's done, while the next line is already read
            else:
                work(msg)               # notifications (a cancellation among them) act at once
        # stdin closed: the client is done. What is already running may finish and answer (a script that pipes its
        # requests in and closes); what would run for long is cancelled.
        deadline = threading.Event()
        timer = threading.Timer(10, lambda: (deadline.set(), server.cancel_all()))
        timer.daemon = True
        timer.start()
    timer.cancel()


def _std_handle(which, mode):
    """A standard handle of this Windows process (-10 stdin, -11 stdout) as a text file, or None when there is none."""
    try:
        import ctypes
        import msvcrt
        import os
        kernel32 = ctypes.windll.kernel32
        kernel32.GetStdHandle.restype = ctypes.c_void_p
        handle = kernel32.GetStdHandle(which)
        if not handle or handle == ctypes.c_void_p(-1).value:
            return None
        return os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY if mode == "r" else 0), mode, encoding="utf-8")
    except (ImportError, AttributeError, OSError, ValueError):
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(prog=f"{product.BINARY} {product.MCP_COMMAND}", description=f"{product.PRODUCT} as an MCP server (stdio)")
    ap.add_argument("--data", default=None, help="ApiMan's data folder (default: the desktop app's, else ./collections)")
    args = ap.parse_args(argv)
    if sys.stdin is None or sys.stdout is None:
        # The Windows desktop app is a windowed program: Python leaves sys.stdin/stdout unset in one. The pipes an AI
        # app starts it with are there all the same, as the process's standard handles.
        sys.stdin, sys.stdout = sys.stdin or _std_handle(-10, "r"), sys.stdout or _std_handle(-11, "w")
    if sys.stdin is None or sys.stdout is None:  # started with no pipes at all (a double-click): nothing to talk to
        return 2
    # MCP's stdio transport is UTF-8, whatever the system's own encoding is (Windows would use its code page and
    # garble non-ASCII text: names, bodies, the dots that hide a secret)
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    out = sys.stdout
    sys.stdout = sys.stderr or open(__import__("os").devnull, "w")  # anything printed must never corrupt the protocol stream
    try:
        serve(ApiMan(args.data or instance.desktop_data_dir()), sys.stdin, out)
    finally:
        runs.stop_all_runs()
    return 0
