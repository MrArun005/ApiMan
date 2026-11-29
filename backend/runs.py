"""Run records in <data>/.apiman/runs (Robot and collection runs alike) and the registry of runs this server is
running. One run at a time: run_going() under RUNS_LOCK decides. The registry (RUNS, STOPPING, VARFILES,
COLLECTION_RUNS, RUNS_LOCK) lives only here and is used as runs.NAME."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

from .stores import private_dir

RUN_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
RUN_FILE_RE = re.compile(r"^(shots/)?[\w.-]{1,120}$")
RUNS = {}  # run id -> Popen (None while starting) of runs this server is running, until their final meta.json
STOPPING = set()  # run ids the user stopped
RUNS_LOCK = threading.Lock()
VARFILES = {}  # run id -> its secrets file, removed when ApiMan stops even if the run hasn't finished


TRIGGERS = ("manual", "all")  # what the page may say started a run: a Run button, or Run all projects


def run_context(root, body):
    """Who started a run and on which git branch of the data folder: the dashboard's Recent runs show both. A run in CI
    (a monitor's job, server.py run in a pipeline) says so whatever the page sent."""
    import os
    trigger = "ci" if any(os.environ.get(k) for k in ("CI", "GITHUB_ACTIONS", "GITLAB_CI")) else (
        body.get("trigger") if isinstance(body, dict) and body.get("trigger") in TRIGGERS else "manual")
    branch = None
    try:
        from . import gitrepo
        code, out, _ = gitrepo.run(root, ["symbolic-ref", "-q", "--short", "HEAD"], check=False)
        branch = gitrepo._text(out).strip() if not code else None
    except Exception:  # not a repository, or no git: no branch
        branch = None
    return {"trigger": trigger, "branch": branch or None}


def stop_all_runs():
    """ApiMan is stopping: stop its Robot runs (and the browsers they started) and remove their secrets files."""
    with RUNS_LOCK:
        procs, files = [p for p in RUNS.values() if p], list(VARFILES.values())
    for proc in procs:
        try:
            kill_tree(proc)
        except (OSError, subprocess.SubprocessError):
            pass
    for f in files:
        try:
            os.unlink(f)
        except OSError:
            pass


KEEP_RUNS = 200  # runs kept in <data>/.apiman/runs, screenshots included; older ones are deleted as new ones start


def prune_runs(root):
    try:
        old = sorted((d for d in runs_dir(root).iterdir() if d.is_dir() and RUN_ID_RE.fullmatch(d.name)), key=lambda d: d.name)
    except OSError:
        return
    with RUNS_LOCK:
        busy = set(RUNS) | set(COLLECTION_RUNS)
    for d in [d for d in old if d.name not in busy][:-KEEP_RUNS or None]:
        shutil.rmtree(d, ignore_errors=True)


def runs_dir(root, create=False):
    return (private_dir(root) if create else Path(root) / ".apiman") / "runs"


def robot_events(out):
    events = []
    try:
        with open(out / "events.jsonl", "rb") as f:
            for line in f:
                try:
                    events.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return events


def robot_summary(events):
    tests = [e for e in events if e.get("t") == "test_end"]
    count = lambda s: sum(1 for t in tests if t.get("status") == s)
    http = [e for e in events if e.get("t") == "http"]
    return {"passed": count("PASS"), "failed": count("FAIL"), "skipped": count("SKIP"), "http": len(http),
            "httpErrors": sum(1 for e in http if e.get("error") or (e.get("status") or 0) >= 400),
            "tests": [{"name": t.get("name"), "suite": t.get("suite", ""), "status": t.get("status"),
                       "key": t.get("tid") or f"{t.get('suite', '')} › {t.get('name')}",
                       "ms": t.get("ms"), "message": (t.get("message") or "")[:300],
                       **({"shot": t["shot"]} if t.get("shot") and t.get("status") == "FAIL" else {})} for t in tests]}


def run_calls(events):
    """The distinct API calls (method, path, host) a run made: kept in its meta.json so pairing never re-reads logs."""
    calls = set()
    for e in events:
        if e.get("t") == "http" and e.get("url"):
            u = urllib.parse.urlsplit(str(e["url"]))
            host = (u.netloc.rpartition("@")[2] or "").lower()  # never user:password@
            calls.add((str(e.get("method") or "GET").upper(), u.path or "/", host))
    return sorted(calls)[:500]


def write_meta(out, meta):
    """meta.json, written atomically: a page polling the run never reads half a file."""
    fd, tmp = tempfile.mkstemp(dir=out, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(meta, f)
    os.replace(tmp, out / "meta.json")


def read_meta(out):
    """A run's meta.json. A run still marked running that this server isn't running was cut short (ApiMan was
    stopped or crashed mid-run): it's recorded as stopped, so it never blocks a new run or shows as running forever."""
    meta = json.loads((out / "meta.json").read_text("utf-8"))
    if meta.get("status") != "running":
        return meta
    with RUNS_LOCK:
        if meta.get("kind") == "collection":  # runs in the page: alive while the page keeps reporting
            alive = time.time() - COLLECTION_RUNS.get(meta.get("id"), 0) < COLLECTION_STALE
        else:
            alive = meta.get("id") in RUNS
        if alive:
            return meta
        meta = json.loads((out / "meta.json").read_text("utf-8"))  # it may have just finished: the final one wins
        if meta.get("status") == "running":
            meta.update(robot_summary(robot_events(out)), status="stopped", interrupted=True,
                        ended=meta.get("ended") or (out / "meta.json").stat().st_mtime)
            write_meta(out, meta)
            COLLECTION_RUNS.pop(meta.get("id"), None)
    return meta


COLLECTION_RUNS = {}  # run id -> time the page last reported on it (collection runs execute in the page)


def run_going():
    """The run in progress, if any (call with RUNS_LOCK held). One run at a time: two would fight over the app
    under test, the browser and the console."""
    if RUNS:
        return next(iter(RUNS))
    return next((rid for rid, at in COLLECTION_RUNS.items() if time.time() - at < COLLECTION_STALE), None)


class RunBusy(ValueError):
    pass
COLLECTION_STALE = 90  # seconds without news: the page was closed mid-run


def robot_stop(run_id):
    with RUNS_LOCK:
        proc = RUNS.get(run_id)
        if not proc:
            return False
        if run_id in STOPPING:
            return True  # Stop clicked again: still stopping, never "start a new run"
        STOPPING.add(run_id)
    try:
        kill_tree(proc)
    except OSError:
        pass
    return True


def kill_tree(proc):
    """Robot and everything it started (the browser, node): its process group, or on Windows its process tree."""
    if os.name != "nt":
        os.killpg(proc.pid, 15)
    else:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=20)


def robot_run_dir(root, run_id):
    if not RUN_ID_RE.fullmatch(run_id or ""):
        raise ValueError("Invalid run")
    out = runs_dir(root) / run_id
    if not out.is_dir():
        raise FileNotFoundError(run_id)
    return out


def robot_runs(root, pid=None, limit=60):
    out = []
    d = runs_dir(root)
    for p in sorted(d.iterdir(), reverse=True) if d.is_dir() else []:
        if not RUN_ID_RE.fullmatch(p.name):
            continue
        try:
            meta = read_meta(p)
        except (OSError, ValueError):
            continue
        if pid is None or meta.get("project") == pid:
            out.append(meta)
        if len(out) >= limit:
            break
    return out


def robot_events_since(root, run_id, offset):
    """New complete event lines from byte `offset`, so the page can follow a run by polling."""
    out = robot_run_dir(root, run_id)
    events, nxt = [], offset
    try:
        with open(out / "events.jsonl", "rb") as f:
            f.seek(offset)
            chunk = f.read(4 * 1024 * 1024)
        end = chunk.rfind(b"\n") + 1
        for line in chunk[:end].splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                pass
        nxt = offset + end
    except OSError:
        pass
    meta = read_meta(out)
    console = ""
    if meta.get("status") != "running":  # shown only once a run has ended (why Robot stopped); never re-read while it runs
        try:
            with open(out / "console.txt", "rb") as f:
                f.seek(max(0, f.seek(0, 2) - 6000))
                console = f.read().decode("utf-8", "replace")
        except OSError:
            pass
    return {"events": events, "next": nxt, "meta": meta, "console": console}


RUN_FILE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".html": "text/html",
                  ".xml": "application/xml", ".txt": "text/plain", ".jsonl": "application/json"}


def robot_run_file(root, run_id, name):
    out = robot_run_dir(root, run_id)
    if not RUN_FILE_RE.fullmatch(name) or name.split("/")[-1].startswith("."):
        raise ValueError("Invalid file")
    p = (out / name).resolve()
    if out.resolve() not in p.parents or p.suffix.lower() not in RUN_FILE_TYPES:
        raise ValueError("Invalid file")
    return p.read_bytes(), RUN_FILE_TYPES[p.suffix.lower()]
