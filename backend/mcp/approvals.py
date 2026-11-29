"""Ask in ApiMan before a destructive action (off unless the user turns it on under Settings → AI apps).

With it on, a tool marked destructive (delete_request, git_push, git_discard…) doesn't run until the person at the
computer allows it in ApiMan's window. The AI app's own confirmation still comes first; this is a second one that the
assistant can't answer for the user in the chat.

How: the MCP server may be another process than the app (an AI app starts `ApiMan mcp` over stdio), so the question
is a small file in <data>/.apiman/mcp-approvals/. The running app lists the waiting ones to its page, the page asks,
and the answer is written back into the file. No app running means nobody can answer, so the call is refused at once.

What it is not: a wall against a program that already has this user's files. An agent with a shell can edit the data
folder directly; this stops an assistant that is merely too eager, which is the common case (docs/mcp.md).
"""
import json
import os
import secrets
import time
from pathlib import Path

from ..instance import instance_port, is_our_server
from .context import Cancelled, Masker

WAIT = 120          # seconds a question stays open
POLL = 0.25
STALE = WAIT + 30   # a question file older than this was left by a process that died
SHOWN = 300         # characters of one argument shown to the user


def _settings_file():
    from . import http  # the one file ApiMan keeps about MCP in the user's home folder (not in the data folder: a cloned folder can't switch asking off)
    return http.TOKEN_FILE


def _read():
    try:
        f = _settings_file()
        data = json.loads(f.read_text("utf-8")) if not f.is_symlink() else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def ask_first():
    return _read().get("askFirst") is True


def set_ask_first(on):
    from . import http
    http.token()  # makes the file when it isn't there yet
    with http._LOCK:
        http._write({**_read(), "askFirst": bool(on)})
    return bool(on)


def folder(root):
    return Path(root) / ".apiman" / "mcp-approvals"


def _load(path):
    try:
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, dict) and data.get("id") == path.stem else None
    except (OSError, ValueError):
        return None


def _write(path, data):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    os.replace(tmp, path)


def _details(ctx, args):
    """The call's arguments as lines a person can check, with every secret hidden."""
    shown = Masker(ctx.app, ctx.secrets).value(args)
    rows = []
    for k, v in (shown if isinstance(shown, dict) else {}).items():
        text = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        rows.append({"name": str(k), "value": text if len(text) <= SHOWN else text[:SHOWN] + "…"})
    return rows


def app_running(root):
    port = instance_port(root)
    return bool(port) and is_our_server(f"http://127.0.0.1:{port}", root)


def confirm(ctx, tool, args, wait=None):
    """Returns when the user allowed the call in ApiMan; raises ValueError (shown to the assistant) when they didn't."""
    root, wait = ctx.app.root, wait or WAIT
    if not app_running(root):
        raise ValueError(f"{tool.title or tool.name} changes or deletes something, and ApiMan is set to ask its user first, but ApiMan isn't open to ask in. "
                         "Tell the user to open ApiMan and try again. Don't try to do this another way.")
    d = folder(root)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{secrets.token_hex(8)}.json"
    _write(path, {"id": path.stem, "tool": tool.name, "title": tool.title or tool.name, "details": _details(ctx, args), "asked": time.time()})
    try:
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if ctx.cancelled.wait(POLL):
                raise Cancelled()
            answer = (_load(path) or {}).get("answer")
            if answer == "allow":
                return
            if answer == "deny":
                raise ValueError(f"The user said no in ApiMan: {tool.title or tool.name} was not done. Don't try it again or another way unless they ask.")
        raise ValueError(f"Nobody answered in ApiMan within {max(1, round(wait / 60))} minutes, so {tool.title or tool.name} was not done. Ask the user to look at ApiMan's window, then try again.")
    finally:
        try:
            path.unlink()
        except OSError:
            pass


def pending(root):
    """The questions waiting for an answer, oldest first (the page shows them one at a time)."""
    rows, now = [], time.time()
    try:
        files = sorted(folder(root).glob("*.json"))
    except OSError:
        files = []
    for path in files:
        data = _load(path)
        if not data or not isinstance(data.get("asked"), (int, float)) or now - data["asked"] > STALE:
            try:
                if now - path.stat().st_mtime > STALE:
                    path.unlink()
            except OSError:
                pass
            continue
        if data.get("answer") is None and now - data["asked"] < WAIT:
            rows.append({"id": data["id"], "tool": str(data.get("tool")), "title": str(data.get("title")), "details": data.get("details") if isinstance(data.get("details"), list) else [],
                         "secondsLeft": max(0, int(WAIT - (now - data["asked"])))})
    return sorted(rows, key=lambda r: -r["secondsLeft"])


def answer(root, ask_id, allow):
    if not isinstance(ask_id, str) or not ask_id.isalnum():
        return False
    path = folder(root) / f"{ask_id}.json"
    data = _load(path)
    if not data or data.get("answer") is not None:
        return False  # already answered, timed out or cancelled
    _write(path, {**data, "answer": "allow" if allow is True else "deny"})
    return True
