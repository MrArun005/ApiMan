"""Git for the data folder, as tools: what changed, commit, branches, pull, push, and opening a pull request. They
call the same guarded functions as the app's Changes screen (backend/gitrepo.py, backend/hosting.py): a hostile
repository can't make git run anything, tokens stay in git's credential helper and are never shown, pushes are never
forced, and discarding needs an explicit confirmation."""
import difflib
import time

from .. import gitrepo, hosting
from .context import Cancelled
from .registry import number, obj, text, tool

PATHS = {"type": "array", "items": {"type": "string"}, "description": "Files, as git_status lists them"}


def _git(fn, *args):
    try:
        return fn(*args)
    except gitrepo.GitError as e:
        raise ValueError(str(e)) from None


def _job(ctx, start, *args, timeout=180):
    """Starts a background git job (fetch, pull, push…) and waits for it."""
    _git(start, *args)
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = gitrepo.job_state() or {}
        if not job.get("running"):
            if not job.get("ok"):
                raise ValueError(job.get("error") or "git failed.")
            return job.get("result") or {}
        if ctx.cancelled.wait(0.3):
            raise Cancelled()
    raise ValueError("git is still working after 3 minutes: check ApiMan's Changes screen.")


@tool("git_status", "The data folder's git state: the branch, how far ahead or behind its remote, and every changed, new or deleted file. Says so when the folder isn't a repository yet.",
      title="Git: what changed", read_only=True, open_world=False)
def git_status(ctx, a):
    info = gitrepo.detect(ctx.app.root)
    if not info.get("installed"):
        raise ValueError(info.get("help") or "git isn't installed on this computer.")
    if not info.get("repo"):
        return {"repository": False, "note": "The data folder isn't a git repository yet: git_init makes it one."}
    st = _git(gitrepo.status, ctx.app.root)
    return {"repository": True, "branch": st.get("head"), "upstream": st.get("upstream"), "aheadBehind": st.get("ab"), "state": st.get("state") or None,
            "files": [{"path": f["path"], "change": f.get("xy"), **({"from": f["from"]} if f.get("from") else {})} for f in st.get("files", [])[:500]]}


@tool("git_init", "Make the data folder a git repository (with a .gitignore that keeps ApiMan's private folder and secrets out).", title="Git: start a repository",
      destructive=False, idempotent=True, open_world=False)
def git_init(ctx, a):
    return _git(gitrepo.init, ctx.app.root, {})


@tool("git_diff", "What changed in one file since the last commit, as a diff. Secret values are hidden.", input=obj(required=["path"], path=text("A file from git_status")),
      title="Git: diff a file", read_only=True, open_world=False)
def git_diff(ctx, a):
    v = _git(gitrepo.file_versions, ctx.app.root, a["path"], None)
    old, new = (v.get("head") or {}).get("text"), (v.get("work") or {}).get("text")
    if (v.get("head") or {}).get("binary") or (v.get("work") or {}).get("binary"):
        return {"path": v["path"], "note": "A binary file: no text diff."}
    lines = list(difflib.unified_diff((old or "").splitlines(), (new or "").splitlines(), "committed", "now", lineterm="", n=3))
    return {"path": v["path"], "state": "new" if old is None else "deleted" if new is None else "changed", "diff": "\n".join(lines[:800]),
            **({"note": f"{len(lines) - 800} more lines not shown."} if len(lines) > 800 else {})}


@tool("git_log", "The commits that changed one file, newest first.", input=obj(required=["path"], path=text("A file in the data folder"), limit=number("How many (default 20)")),
      title="Git: a file's history", read_only=True, open_world=False)
def git_log(ctx, a):
    out = _git(gitrepo.history, ctx.app.root, a["path"], int(a.get("limit") or 20))
    return {"commits": [{k: c.get(k) for k in ("commit", "author", "date", "subject") if c.get(k)} for c in (out.get("commits") if isinstance(out, dict) else out) or []]}


@tool("git_commit", "Commit the files you name (not everything) with a message. Show the user the files and the message first.",
      input=obj(required=["message", "paths"], message=text("The commit message"), paths=PATHS), title="Git: commit", destructive=False, open_world=False)
def git_commit(ctx, a):
    return _git(gitrepo.commit, ctx.app.root, {"message": a["message"], "paths": a["paths"]})


@tool("git_branches", "Local and remote branches, and which one is current.", title="Git: branches", read_only=True, open_world=False)
def git_branches(ctx, a):
    b = _git(gitrepo.list_branches, ctx.app.root)
    return {"current": b.get("branch"), "upstream": b.get("upstream"), "local": [x.get("name") for x in b.get("local", [])], "remote": [x.get("name") for x in b.get("remote", [])]}


@tool("git_create_branch", "Create a branch from the current commit and switch to it.", input=obj(required=["name"], name=text("The new branch's name")),
      title="Git: new branch", destructive=False, open_world=False)
def git_create_branch(ctx, a):
    return _git(gitrepo.create_branch, ctx.app.root, {"name": a["name"], "switch": True})


@tool("git_switch", "Switch to another branch. Never forced: local changes that would be overwritten stop it.", input=obj(required=["branch"], branch=text("Branch name (or origin/name)")),
      title="Git: switch branch", destructive=False, open_world=False)
def git_switch(ctx, a):
    return _git(gitrepo.switch, ctx.app.root, {"branch": a["branch"]})


@tool("git_pull", "Fetch and merge the remote branch into the current one (a fast-forward when possible, never a rebase). A conflict is left for the user to resolve in ApiMan.",
      title="Git: pull", destructive=False, open_world=True)
def git_pull(ctx, a):
    return _job(ctx, gitrepo.pull, ctx.app.root, {})


@tool("git_push", "Push the current branch to its remote (never forced). This publishes the commits to everyone with access: ask the user first.",
      title="Git: push", destructive=True, open_world=True)
def git_push(ctx, a):
    return _job(ctx, gitrepo.push, ctx.app.root, {})


@tool("git_discard", "Throw away the uncommitted changes in the files you name, for good. This can't be undone: ask the user first, naming the files.",
      input=obj(required=["paths"], paths=PATHS), title="Git: discard changes", destructive=True, open_world=False)
def git_discard(ctx, a):
    return _git(gitrepo.discard, ctx.app.root, {"paths": a["paths"], "confirm": True})


@tool("open_pull_request", "Open a pull request (GitHub) or merge request (GitLab) for the current branch, which must be pushed. Needs the user to be signed in to the host in ApiMan. Ask the user first.",
      input=obj(required=["title"], title=text("The title"), body=text("The description"), base=text("The branch to merge into (default: the repository's default branch)")),
      title="Open a pull request", destructive=True, open_world=True)
def open_pull_request(ctx, a):
    return _git(hosting.open_pull, ctx.app.root, {"title": a["title"], "body": a.get("body") or "", **({"base": a["base"]} if a.get("base") else {})})
