"""Read-only resources at apiman://… : collections (an outline: no secret values), environments (names only), Robot
projects and recent runs. Like every result they are masked by protocol.py before they leave."""
import time

from .. import masking, robot_projects, runs
from .product import URI_SCHEME
from .registry import resource
from .tools_core import effective_auth, raw_url, run_result, walk

BASE = f"{URI_SCHEME}://"
MAX_ITEMS = 500  # requests in one collection outline, runs in a list


@resource(BASE + "collections", "Collections", "The collections in ApiMan's data folder, with how many requests each has.", title="Collections")
def collections(ctx, uri, arg):
    out = []
    for c in ctx.app.collections():
        try:
            n = sum(1 for _ in walk(ctx.app.stores["collections"].get(c["id"]).get("item")))
        except (OSError, ValueError):
            n = None
        out.append({"id": c["id"], "name": c["name"], "folder": c.get("folder", ""), "requests": n})
    return {"collections": out}


def _collections(ctx):
    return [(c["id"], c["name"], f"Requests of the collection {c['name']}") for c in ctx.app.collections()]


@resource(BASE + "collections/{id}", "Collection", "One collection's requests: folder, method, URL, header names, body and the kind of auth. "
          "Credentials are never included.", title="A collection", template=True, list=_collections)
def collection(ctx, uri, arg):
    meta, col = ctx.app.find_collection(arg)
    rows = []
    for it, parents in walk(col.get("item")):
        req = it["request"] if isinstance(it["request"], dict) else {"url": it["request"]}
        body = req.get("body") or {}
        auth = effective_auth(it, parents, col)
        rows.append({"name": it.get("name"), "folder": " / ".join(p.get("name", "") for p in parents), "method": str(req.get("method") or "GET").upper(),
                     "url": masking.mask_url(raw_url(req)[0]), "headers": masking.mask_headers({h.get("key"): h.get("value", "") for h in req.get("header") or []
                                                                                              if isinstance(h, dict) and h.get("key") and not h.get("disabled")}),
                     **({"body": str(masking.mask_body(body["raw"]))[:4000]} if body.get("mode") == "raw" and body.get("raw") else
                        {"body": f"<{body['mode']}>"} if body.get("mode") else {}),
                     "auth": (auth or {}).get("type") or "none", **({"description": str(req["description"])[:1000]} if isinstance(req.get("description"), str) and req["description"] else {})})
        if len(rows) >= MAX_ITEMS:
            break
    return {"id": meta["id"], "name": meta["name"], "variables": [v.get("key") for v in col.get("variable") or [] if isinstance(v, dict) and v.get("key")], "requests": rows}


@resource(BASE + "environments", "Environments", "Environments and the names of their variables. Values are never included.", title="Environments")
def environments(ctx, uri, arg):
    out = []
    for e in ctx.app.environments():
        doc = ctx.app.stores["environments"].get(e["id"])
        out.append({"id": e["id"], "name": e["name"], "variables": [v["key"] for v in doc.get("values", []) if v.get("key")]})
    return {"environments": out}


@resource(BASE + "robot/projects", "Robot projects", "The Robot Framework projects ApiMan knows: suites, tests, tags and the variables they need.", title="Robot projects")
def projects(ctx, uri, arg):
    out = []
    for p in robot_projects.robot_projects(ctx.app.root):
        try:
            d = robot_projects.robot_project(ctx.app.root, p["id"])
            out.append({"id": p["id"], "name": p["name"], "linked": bool(p.get("linked")),
                        "suites": [{"path": s["path"], "tests": [{"name": t["name"], "tags": t["tags"]} for t in s["tests"]]} for s in d["suites"]],
                        "needs": [k["name"] for k in d.get("keys", [])]})
        except (OSError, ValueError) as e:
            out.append({"id": p["id"], "name": p["name"], "error": str(e)})
    return {"projects": out}


def _run_row(r):
    return {"id": r["id"], "project": r.get("projectName"), "kind": r.get("kind") or "robot", "target": r.get("target"), "status": r.get("status"),
            "passed": r.get("passed"), "failed": r.get("failed"), "started": time.strftime("%Y-%m-%d %H:%M", time.localtime(r.get("started", 0)))}


@resource(BASE + "runs", "Recent runs", "Recent Robot and collection runs, newest first.", title="Recent runs")
def recent_runs(ctx, uri, arg):
    return {"runs": [_run_row(r) for r in runs.robot_runs(ctx.app.root, None, 30)]}


def _runs(ctx):
    return [(r["id"], f"Run {r['id']}", f"{r.get('projectName') or 'Run'}: {r.get('status')}, {time.strftime('%Y-%m-%d %H:%M', time.localtime(r.get('started', 0)))}")
            for r in runs.robot_runs(ctx.app.root, None, 20)]


@resource(BASE + "runs/{id}", "Run", "One run's result: status, counts and each failure's message.", title="A run", template=True, list=_runs)
def run(ctx, uri, arg):
    return run_result(ctx.app, arg)
