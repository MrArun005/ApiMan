"""Prompts an AI app can offer its user: test a collection, investigate a failing run, explain a request. Each is a
user message that tells the assistant which of ApiMan's tools to use; like every result it is masked on the way out."""
from .. import runs
from .registry import prompt
from .tools_core import raw_url, walk

ARG = lambda name, description, required=False: {"name": name, "description": description, "required": required}


@prompt("test_collection", "Send every request of a collection and report what works and what doesn't.", title="Test this collection",
        arguments=[ARG("collection", "Collection name or id", True), ARG("environment", "Environment to use (optional)")])
def test_collection(ctx, a):
    meta, col = ctx.app.find_collection(a.get("collection"))
    env = str(a.get("environment") or "").strip()
    if env:
        ctx.app.env_values(env)  # an unknown environment is an error now, not after ten requests
    names = [" / ".join([*(p.get("name", "") for p in parents), it.get("name", "")]) for it, parents in walk(col.get("item"))]
    return (f"Test the ApiMan collection \"{meta['name']}\"" + (f" with the environment \"{env}\"" if env else "") + ".\n\n"
            f"It has {len(names)} request{'s' if len(names) != 1 else ''}:\n" + "\n".join(f"- {n}" for n in names[:200]) + "\n\n"
            "1. Call list_requests to see each request's method and URL" + ("" if env else ", and list_environments to choose an environment if the URLs use {{variables}}") + ".\n"
            "2. Send them in a sensible order with send_request (reads first; ask me before sending anything that creates, changes or deletes data).\n"
            "3. For each one report the status, the time, and whether the body looks right for what the request is for.\n"
            "4. Finish with a table of results and the problems worth fixing first. Secret values are hidden as •••: that is expected.")


@prompt("investigate_failing_run", "Find out why a run failed: its failures, what they have in common, what to check next.", title="Investigate a failing run",
        arguments=[ARG("run", "Run id (optional: the newest failed run)")])
def investigate_failing_run(ctx, a):
    run_id = str(a.get("run") or "").strip()
    if not run_id:
        failed = next((r for r in runs.robot_runs(ctx.app.root, None, 60) if r.get("status") == "failed" or r.get("failed")), None)
        if not failed:
            raise ValueError("No failed run in ApiMan's history.")
        run_id = failed["id"]
    else:
        runs.robot_run_dir(ctx.app.root, run_id)  # an unknown id is an error here
    return (f"Investigate the ApiMan run {run_id}.\n\n"
            f"1. Call get_run with id \"{run_id}\" and read each failure's message.\n"
            "2. Call list_runs for the same project: did these tests pass before, and when did they start failing?\n"
            "3. Group the failures by cause (the same error, the same endpoint, the same setup step) and say which is the root cause and which only follow from it.\n"
            "4. Where a failure is an API call, reproduce it with send_request or send_http and show the response.\n"
            "5. Say what to check or fix first, and what you could not determine from here.")


@prompt("explain_request", "Explain what a saved request does: its URL, parameters, headers, body and auth.", title="Explain this request",
        arguments=[ARG("collection", "Collection name or id", True), ARG("request", "Request name, or 'Folder / Name'", True)])
def explain_request(ctx, a):
    meta, col = ctx.app.find_collection(a.get("collection"))
    name = str(a.get("request") or "").strip()
    found = [(it, p) for it, p in walk(col.get("item")) if it.get("name") == name or " / ".join([*(x.get("name", "") for x in p), it.get("name", "")]) == name]
    if not found:
        raise ValueError(f"No request {name!r} in {meta['name']}. Use list_requests to see them.")
    it, parents = found[0]
    req = it["request"] if isinstance(it["request"], dict) else {"url": it["request"]}
    return (f"Explain the request \"{name}\" of the ApiMan collection \"{meta['name']}\": {str(req.get('method') or 'GET').upper()} {raw_url(req)[0]}\n\n"
            f"Read apiman://collections/… for this collection (or call list_requests) for its headers, body and auth, then explain in plain words: what it is for, "
            "what each path, query and body field means, which {{variables}} it needs and where they come from, what a successful answer looks like, "
            "and the errors a caller should expect. If I ask you to try it, use send_request.")
