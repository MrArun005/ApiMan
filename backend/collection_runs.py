"""Collection runs paired with a Robot project: they execute in the page, which reports here; the record is kept
with the Robot runs, credentials masked."""
import json
import secrets
import shutil
import time

from . import runs
from .masking import mask_body, mask_headers, mask_url
from .robot_projects import robot_project_dir
from .runs import RunBusy, prune_runs, robot_events, robot_run_dir, robot_summary, run_calls, run_going, runs_dir, write_meta

MAX_RUN_EVENTS_POST = 8 * 1024 * 1024


def collection_run_start(root, body):
    """Open a run record for a collection run the page is about to do (with the paired project's test data)."""
    if not isinstance(body, dict):
        raise ValueError("Invalid request body")
    pid = str(body.get("project") or "")
    robot_project_dir(root, pid)  # the project must exist
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
    prune_runs(root)
    out = runs_dir(root, create=True) / run_id
    out.mkdir(parents=True)
    (out / "shots").mkdir()
    meta = {"id": run_id, "project": pid, "projectName": str(body.get("projectName") or pid)[:200], "kind": "collection",
            "target": str(body.get("collectionName") or "collection")[:200], "collection": str(body.get("collection") or "")[:500],
            "test": "", "include": "", "env": str(body.get("env") or "")[:200], "started": time.time(), "status": "running",
            "robot": None, "cases": int(body.get("cases") or 0), **runs.run_context(root, body)}
    with runs.RUNS_LOCK:
        if run_going():
            shutil.rmtree(out, ignore_errors=True)
            raise RunBusy("Another run is going: wait for it or stop it first.")
        runs.COLLECTION_RUNS[run_id] = time.time()
    write_meta(out, meta)
    return meta


def collection_run_events(root, run_id, body):
    """Events of a collection run, as the page sends them; with "done", the run's final status."""
    out = robot_run_dir(root, run_id)
    meta = json.loads((out / "meta.json").read_text("utf-8"))
    if meta.get("kind") != "collection" or meta.get("status") != "running":
        raise ValueError("This run isn't a collection run in progress.")
    events = body.get("events") if isinstance(body, dict) else None
    if not isinstance(events, list):
        raise ValueError("Invalid request body")
    allowed = {"suite_start", "suite_end", "test_start", "test_end", "kw_start", "kw_end", "http", "log"}
    with open(out / "events.jsonl", "a", encoding="utf-8") as f:
        for e in events:
            if not isinstance(e, dict) or e.get("t") not in allowed:
                continue
            if e.get("t") == "http":  # credentials never land in the run log, whatever the page sent
                e["reqHeaders"], e["resHeaders"] = mask_headers(e.get("reqHeaders")), mask_headers(e.get("resHeaders"))
                e["url"], e["reqBody"], e["resBody"] = mask_url(e.get("url", "")), mask_body(e.get("reqBody", "")), mask_body(e.get("resBody", ""))
                for k in ("reqBody", "resBody"):
                    if isinstance(e.get(k), str) and len(e[k]) > 65536:
                        e[k] = e[k][:65536] + f"\n… {len(e[k]) - 65536} more characters"
            e.pop("shot", None)  # no screenshots in API runs
            e["at"] = round(time.time(), 3)
            f.write(json.dumps(e, ensure_ascii=False, default=str) + "\n")
    done = body.get("done")
    with runs.RUNS_LOCK:
        runs.COLLECTION_RUNS[run_id] = time.time()
    if done:
        s = robot_summary(robot_events(out))
        status = "stopped" if done == "stopped" else "failed" if done == "error" else "passed" if s["passed"] and not s["failed"] else "failed"
        meta.update(s, ended=time.time(), status=status, exitCode=0 if status == "passed" else 1, **({"interrupted": True} if done == "error" else {}))
        meta["calls"] = run_calls(robot_events(out))
        write_meta(out, meta)
        with runs.RUNS_LOCK:
            runs.COLLECTION_RUNS.pop(run_id, None)
        print(f"[automation] {meta['projectName']}: collection {meta['target']} {status}, {s['passed']} passed, "
              f"{s['failed']} failed, {s['http']} API calls.", flush=True)
    return {"ok": True}
