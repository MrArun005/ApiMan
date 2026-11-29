"""Running a collection the way ApiMan's runner does: every request in order, with its pre-request and test scripts,
values carried from one request to the next, and a data file when given. The run is ApiMan's own headless runner
(`ApiMan run …`), so scripts execute in the same sandboxed browser worker as in the app, under the same rules: this
tool adds no way for a script to reach the network or move a request."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from .. import masking
from ..browser import find_browser
from ..config import FROZEN, HERE
from .context import Cancelled
from .registry import number, obj, text, tool

MAX_RESULTS = 200   # requests reported in full; the totals always cover every one


def _runner():
    return [str(Path(sys.executable).resolve()), "run"] if FROZEN else [str(Path(sys.executable).resolve()), str(HERE / "server.py"), "run"]


@tool("run_collection", "Run a collection (or one folder of it) like ApiMan's runner: every request in order with its pre-request and test scripts, values carried between "
      "requests, and optionally once per row of a CSV or JSON data file. Returns each request's status and each test's result. Needs Chrome, Chromium or Edge on this computer "
      "(scripts run in its sandbox). Requests that change data are sent for real: check the environment with the user first.",
      input=obj(required=["collection"], collection=text("Collection name or id"), folder=text("Only this folder (optional)"), environment=text("Environment name or id (optional)"),
                dataFile=text("A CSV or JSON data file in the data folder, e.g. data/rows.csv: one run per row (optional)"), iterations=number("How many times (default 1, or one per data row)"),
                stopOnFailure={"type": "boolean", "description": "Stop at the first failure"}, timeout=number("Seconds to wait (default 600)")),
      output={"type": "object", "properties": {"passed": {"type": "integer"}, "failed": {"type": "integer"}, "requestErrors": {"type": "integer"}, "results": {"type": "array"}}},
      title="Run a collection", destructive=True, open_world=True)
def run_collection(ctx, a):
    app = ctx.app
    meta, _ = app.find_collection(a["collection"])
    if not find_browser(None):
        raise ValueError("Running a collection's scripts needs Chrome, Chromium or Edge on this computer, and none was found. "
                         "Install one, or send the requests one at a time with send_request (scripts don't run there).")
    cmd = [*_runner(), meta["id"], "--data", str(app.root)]
    if a.get("environment"):
        _, env = app.env_values(a["environment"])
        cmd += ["-e", env["id"]]
    if (app.root / "environments" / "globals.json").is_file() or app.globals():
        cmd += ["-g", "globals.json"]
    if a.get("folder"):
        cmd += ["--folder", str(a["folder"])]
    if a.get("dataFile"):
        data = (app.root / str(a["dataFile"])).resolve()
        if app.root not in data.parents or not data.is_file():
            raise ValueError(f"No data file {a['dataFile']!r} in the data folder.")
        cmd += ["-d", str(data)]
    if a.get("iterations"):
        cmd += ["-n", str(int(a["iterations"]))]
    if a.get("stopOnFailure"):
        cmd.append("--bail")
    timeout = max(10, min(int(a.get("timeout") or 600), 3600))
    with tempfile.TemporaryDirectory(prefix="apiman-mcp-run-") as tmp:
        report = Path(tmp) / "report.json"
        proc = subprocess.Popen([*cmd, "--json", str(report), "--timeout", str(timeout)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                env={**os.environ, "NO_COLOR": "1"}, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        waited = 0
        while proc.poll() is None:
            if ctx.cancelled.wait(1):
                proc.kill()
                raise Cancelled()
            waited += 1
            ctx.progress(waited, None, f"Running {meta['name']}…")
            if waited > timeout + 30:
                proc.kill()
                raise ValueError(f"The run didn't finish within {timeout} s and was stopped.")
        err = proc.stderr.read().decode("utf-8", "replace").strip()
        if not report.is_file():
            raise ValueError(f"The run couldn't start: {err[-600:] or 'exit code ' + str(proc.returncode)}")
        out = json.loads(report.read_text("utf-8"))
    rows = []
    for r in out.get("results") or []:
        rows.append({"request": " / ".join([*(r.get("path") or []), r.get("name") or ""]), "method": r.get("method"), "url": masking.mask_url(r.get("url") or ""),
                     "status": r.get("status"), "timeMs": r.get("timeMs"), **({"error": r["error"]} if r.get("error") else {}), **({"skipped": True} if r.get("skipped") else {}),
                     **({"iteration": r["iteration"] + 1} if isinstance(r.get("iteration"), int) and (out.get("iterations") or 1) > 1 else {}),
                     "tests": [{"name": t.get("name"), "passed": t.get("passed"), **({"error": t["error"]} if t.get("error") else {})} for t in r.get("tests") or []],
                     **({"notes": (r.get("warnings") or []) + (r.get("logs") or [])} if (r.get("warnings") or r.get("logs")) else {})})
    failing = [r for r in rows if r.get("error") or any(t["passed"] is False for t in r["tests"])]
    shown = (failing + [r for r in rows if r not in failing])[:MAX_RESULTS]
    return {"collection": out.get("collection"), "environment": out.get("environment"), "iterations": out.get("iterations"), "passed": out.get("passed"), "failed": out.get("failed"),
            "requestErrors": out.get("requestErrors"), "seconds": out.get("seconds"), "requests": len(rows), **({"error": out["error"]} if out.get("error") else {}),
            "results": shown, **({"note": f"{len(rows) - len(shown)} more requests passed and are not listed."} if len(rows) > len(shown) else {})}
