"""The rest of the app as tools: mock servers, monitors (scheduled runs in the user's own CI), and settings."""
from .. import convert, mock, monitors
from ..stores import StateStore
from .registry import number, obj, text, tool


# ---------------------------------------------------------------- mock servers
@tool("start_mock", "Serve a collection's saved examples as a mock server on this computer (127.0.0.1). It runs while this ApiMan process does: started from the open app it stays "
      "up with the app; started by an AI app's own ApiMan process it stops when that app closes.",
      input=obj(required=["collection"], collection=text("Collection name or id"), port=number("Port from 1024 to 65535 (default: a free one)"), delay=number("Milliseconds to wait before each answer")),
      title="Start a mock server", destructive=False, idempotent=True, open_world=False)
def start_mock(ctx, a):
    meta, _ = ctx.app.find_collection(a["collection"])
    info = mock.start(ctx.app.stores["collections"], meta["id"], int(a.get("port") or 0), int(a.get("delay") or 0))
    return {"collection": meta["name"], "url": info.get("url"), "port": info.get("port"), "routes": [f"{r.get('method')} {r.get('path')}" for r in info.get("routes") or []][:100]}


@tool("stop_mock", "Stop a collection's mock server.", input=obj(required=["collection"], collection=text("Collection name or id")), title="Stop a mock server",
      destructive=False, idempotent=True, open_world=False)
def stop_mock(ctx, a):
    meta, _ = ctx.app.find_collection(a["collection"])
    mock.stop(meta["id"])
    return {"collection": meta["name"], "stopped": True}


@tool("list_mocks", "The mock servers running in this ApiMan process.", title="List mock servers", read_only=True, open_world=False)
def list_mocks(ctx, a):
    return {"mocks": [{"collection": m.get("name"), "url": m.get("url"), "port": m.get("port"), "requests": m.get("hits")} for m in mock.list_mocks()]}


# ---------------------------------------------------------------- monitors
@tool("list_monitors", "The monitors of this data folder: scheduled collection runs in the user's own GitHub Actions or GitLab CI. Each is a workflow file in the repository.",
      title="List monitors", read_only=True, open_world=False)
def list_monitors(ctx, a):
    return monitors.list_monitors(ctx.app.root)


@tool("create_monitor", "Create (or update) a monitor: a CI workflow file that runs a collection on a schedule. The file is written into the repository; it starts running once it is "
      "committed and pushed, and after the user adds the secrets it names in the CI settings. Returns the file, and the steps the user must do by hand.",
      input=obj(required=["name", "collection", "schedule"], name=text("The monitor's name"), collection=text("Collection name or id"), environment=text("Environment name or id (optional)"),
                schedule=text('How often: "hourly", "daily", "weekly", or a 5-field cron expression'), provider={"type": "string", "enum": ["github", "gitlab"], "description": "Default: github"},
                dryRun={"type": "boolean", "description": "Only show the file, write nothing"}),
      title="Create a monitor", destructive=False, idempotent=True, open_world=False)
def create_monitor(ctx, a):
    meta, _ = ctx.app.find_collection(a["collection"])
    body = {"name": a["name"], "collection": meta["id"], "schedule": a["schedule"], "provider": a.get("provider") or "github", "replace": True, "dryRun": bool(a.get("dryRun"))}
    if a.get("environment"):
        _, env = ctx.app.env_values(a["environment"])
        body["environment"] = env["id"]
    out = monitors.generate_monitor(ctx.app.stores, body)
    return {"monitor": out.get("monitor"), "files": out.get("files"), "manualSteps": out.get("manualSteps"), "warnings": out.get("warnings"), **({"content": out.get("content")} if a.get("dryRun") else {})}


@tool("delete_monitor", "Delete a monitor's workflow file. Ask the user first.",
      input=obj(required=["provider", "id"], provider={"type": "string", "enum": ["github", "gitlab"]}, id=text("The monitor's id (slug) from list_monitors")),
      title="Delete a monitor", destructive=True, open_world=False)
def delete_monitor(ctx, a):
    return monitors.delete_monitor(ctx.app.root, a["provider"], a["id"])


# ---------------------------------------------------------------- settings
@tool("get_settings", "ApiMan's data folder, and whether new collections use the git layout (one file per request).", title="Get settings", read_only=True, open_world=False)
def get_settings(ctx, a):
    return {"dataFolder": str(ctx.app.root), "gitLayout": StateStore(ctx.app.root).git_layout(), "collections": len(ctx.app.collections()), "environments": len(ctx.app.environments())}


@tool("set_git_layout", "Choose how new collections are stored: the git layout (a folder with one YAML file per request: small diffs, easy review) or one JSON file.",
      input=obj(required=["enabled"], enabled={"type": "boolean"}), title="Set the git layout", destructive=False, idempotent=True, open_world=False)
def set_git_layout(ctx, a):
    StateStore(ctx.app.root).set_git_layout(bool(a["enabled"]))
    return {"gitLayout": bool(a["enabled"])}


@tool("convert_layout", "Convert one collection or environment between the git layout and a single JSON file. The original is kept in ApiMan's backups.",
      input=obj(required=["to"], collection=text("Collection name or id"), environment=text("Or: an environment name or id"), to={"type": "string", "enum": ["git", "json"]}),
      title="Convert a collection's layout", destructive=False, open_world=False)
def convert_layout(ctx, a):
    if a.get("collection"):
        kind, doc_id = "collections", ctx.app.find_collection(a["collection"])[0]["id"]
    elif a.get("environment"):
        kind, doc_id = "environments", ctx.app.env_values(a["environment"])[1]["id"]
    else:
        raise ValueError("Name a collection or an environment.")
    out = convert.convert(ctx.app.stores, {"kind": kind, "id": doc_id, "to": "v3" if a["to"] == "git" else "json"})
    return {"id": out.get("id"), "layout": a["to"]}
