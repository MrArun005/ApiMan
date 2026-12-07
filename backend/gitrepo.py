"""Git for the data folder: status, file versions, commit, branches, fetch/pull/push, conflicts, history, discard.

Drives the `git` CLI with argument lists (never a shell). Everything a request names (paths, branches, remotes,
commits) is validated here and passed where git can't read it as an option. The repository is untrusted content
(a shared folder, an unpacked zip or a clone can carry a hostile .git/config), so every command runs with a
scrubbed environment and config overrides that keep the repo's own config from running programs; read-only
commands also run no hooks. docs/git-api.md describes the routes and the security model in full.

One git operation that changes something runs at a time (LOCK); network operations run in the background as a
job the page polls (JOB). Both live only here and are used as gitrepo.NAME."""
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from . import postman_v3
from .masking import mask_url
from . import runs
from .runs import kill_tree

MIN_VERSION = (2, 31)        # --path-format, --show-scope, GIT_CONFIG_GLOBAL-era behaviour
TIMEOUT = 30                 # seconds for a local read
WRITE_TIMEOUT = 120          # commit/switch/merge: the user's hooks run inside
NETWORK_TIMEOUT = 180        # fetch/pull/push
CLONE_TIMEOUT = 900          # a first clone can be big
MAX_OUTPUT = 16 * 1024 * 1024  # bytes read from one git command
MAX_TEXT = 1024 * 1024       # one side of a file handed to the page
MAX_FILES = 5000             # changed files listed by status
MAX_LOG = 1000               # commits listed by history
ALLOW_LOCAL_REMOTES = False  # tests only: local paths and http://127.0.0.1 remotes
INSTALL_HELP = ("Git isn't installed. macOS: run `xcode-select --install` in Terminal (or install from git-scm.com). "
                "Windows: install Git for Windows from https://git-scm.com/download/win. Linux: install the `git` "
                "package. Then reopen ApiMan.")
DEFAULT_IGNORE = postman_v3.gitignore_patterns()  # one list for every .gitignore ApiMan writes

# Environment a launching shell may pass that we keep: the user's own config files and SSH/TLS choices.
# Every other GIT_* (GIT_DIR, GIT_WORK_TREE, GIT_INDEX_FILE, GIT_CONFIG_PARAMETERS, GIT_TRACE...) is dropped.
KEEP_ENV = {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM", "GIT_SSH", "GIT_SSH_COMMAND",
            "GIT_SSH_VARIANT", "GIT_SSL_CAINFO", "GIT_SSL_CAPATH", "GIT_EXEC_PATH", "GIT_HTTP_USER_AGENT",
            "GIT_CEILING_DIRECTORIES"}  # (only ever narrows where git looks for a repository)
# Repo-config keys that run a program (or verify signatures with one). When the repo's own config (local/worktree
# scope) sets one, it's overridden with the user's own value (global/system) or emptied: the repo can't run code.
EXEC_KEYS = re.compile(r"core\.(fsmonitor|askpass|sshcommand|gitproxy|alternaterefscommand|pager|editor)|sequence\.editor"
                       r"|diff\.external|diff\..+\.(command|textconv)|gpg\.(.+\.)?program|remote\..+\.(uploadpack|receivepack)"
                       r"|log\.showsignature", re.I)
# ...and for read-only commands also the filters and merge drivers a .gitattributes file can select, and hooks.
READ_EXEC_KEYS = re.compile(rf"{EXEC_KEYS.pattern}|filter\..+\.(clean|smudge|process|required)|merge\..+\.driver|core\.hookspath", re.I)
# Repo-config keys that could hand your credentials to someone else (TLS off, a proxy, a CA, cookie files): network
# operations refuse to run while the repo's own config sets one.
NET_RISKY_KEYS = re.compile(r"https?\.(.+\.)?(sslverify|sslcainfo|sslcapath|sslbackend|sslcert|sslkey|proxy|proxysslcainfo"
                            r"|proxysslcert|proxysslkey|curloptresolve|cookiefile|savecookies)|remote\..+\.proxy", re.I)
BRANCH_RE = re.compile(r"[^\x00-\x20~^:?*\[\\\x7f-][^\x00-\x20~^:?*\[\\\x7f]{0,199}")
REMOTE_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,99}")
COMMIT_RE = re.compile(r"[0-9a-f]{4,64}")
URL_CRED_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/@\s]+@")

LOCK = threading.Lock()  # ponytail: one git operation at a time for the whole server; per-repo locks if ever needed
OP = None                # what holds LOCK, for the "busy" answer
JOB = None               # the last background (network) operation: {"id", "op", "running", "ok", "result" | "error", ...}
_VERSION = {}            # cached `git --version` answer


class GitError(Exception):
    """A git operation that can't go ahead or failed. `code` is stable for the page; extra goes into the answer."""

    def __init__(self, code, message, status=409, **extra):
        super().__init__(message)
        self.code, self.status, self.extra = code, status, extra


def scrub(text):
    """Credentials in URLs (https://user:token@host) never reach the page."""
    return URL_CRED_RE.sub(r"\1•••@", text or "")


# ---------------------------------------------------------------- running git

def git_exe():
    """(path, version tuple, version string) of git, or raises not_installed / too_old. A failure is re-checked after 30 s."""
    hit = _VERSION.get("v")
    if hit and (hit[0] or time.time() - hit[3] < 30):
        if not hit[0]:
            raise GitError("not_installed", INSTALL_HELP, 503)
        if hit[1][:2] < MIN_VERSION:
            raise GitError("too_old", f"ApiMan needs git {'.'.join(map(str, MIN_VERSION))} or newer; you have {hit[2]}. "
                                      "Update git, then reopen ApiMan.", 503, version=hit[2])
        return hit[:3]
    exe = shutil.which("git")
    found = (None, None, None, time.time())
    if exe:
        try:
            p = subprocess.run([exe, "--version"], capture_output=True, timeout=15, stdin=subprocess.DEVNULL,
                               env=_env(), **_spawn_flags())
            m = re.search(rb"git version (\d+)\.(\d+)(?:\.(\d+))?", p.stdout)
            if p.returncode == 0 and m:  # macOS's /usr/bin/git stub without the developer tools fails here
                found = (exe, tuple(int(x or 0) for x in m.groups()), p.stdout.decode().split("version", 1)[1].strip(), time.time())
        except (OSError, subprocess.SubprocessError):
            pass
    _VERSION["v"] = found
    return git_exe()


def _spawn_flags():
    # POSIX: a new session, so no controlling terminal (ssh can't prompt) and the whole group can be killed.
    # Windows: no console window flashing up from the desktop app.
    return {"start_new_session": True} if os.name != "nt" else {"creationflags": subprocess.CREATE_NO_WINDOW}


def _env(read_only=True, ssh=None):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_") or k.upper() in KEEP_ENV}
    env.pop("LANGUAGE", None)
    env.update({
        "LC_ALL": "C",                      # parseable, untranslated messages
        "GIT_TERMINAL_PROMPT": "0",         # never wait for a username/password on a terminal
        "GIT_ASKPASS": "", "SSH_ASKPASS": "", "SSH_ASKPASS_REQUIRE": "never",  # ...or in a pop-up
        "GIT_PAGER": "cat", "PAGER": "cat",
        "GIT_EDITOR": ":", "GIT_SEQUENCE_EDITOR": ":", "GIT_MERGE_AUTOEDIT": "no",
        "GIT_LITERAL_PATHSPECS": "1",       # a file named "*" or ":(top)x" is that file, never a pattern
        # Only these transports, whatever any config says (ext::, file://, git:// refused; also for submodules).
        "GIT_ALLOW_PROTOCOL": "https:ssh" + (":file:http" if ALLOW_LOCAL_REMOTES else ""),
    })
    if read_only:
        env["GIT_OPTIONAL_LOCKS"] = "0"     # status never rewrites the index (and so no index hooks, no lock clashes)
    if ssh:
        env["GIT_SSH_COMMAND"] = ssh        # beats core.sshCommand from the repo's config
    return env


def _config(root):
    """[(scope, key, value)] of every config entry git sees here (key: section/name lowercased, as git prints)."""
    _, out, _ = _exec([git_exe()[0], "--no-pager", "config", "--list", "--show-scope", "-z"], root, _env(), TIMEOUT, MAX_OUTPUT)
    fields = out.decode("utf-8", "surrogateescape").split("\0")
    return [(fields[i], *fields[i + 1].partition("\n")[::2]) for i in range(0, len(fields) - 1, 2)]


def _overrides(entries, read_only, network, hooks=True):
    """`-c` settings that stop the repo's own config running programs; raises if a key can't be overridden safely."""
    local = [(k, v) for s, k, v in entries if s in ("local", "worktree")]
    mine = [(k, v) for s, k, v in entries if s not in ("local", "worktree")]
    out = ["core.fsmonitor=false", "core.protectNTFS=true", "core.protectHFS=true", "submodule.recurse=false",
           "fetch.recurseSubmodules=false", "diff.external=", "core.askPass=", "log.showSignature=false",
           "user.useConfigOnly=true"]
    if read_only or not hooks:  # fetch and branch housekeeping never run the repository's hooks either
        out.append("core.hooksPath=" + _no_hooks())
    pattern = READ_EXEC_KEYS if read_only else EXEC_KEYS
    for key in dict.fromkeys(k for k, _ in local if pattern.fullmatch(k)):
        if "=" in key or "\n" in key:  # `-c` would split it elsewhere: refuse rather than guess
            raise GitError("unsafe_config", f"This repository's own config has a setting git can't safely override "
                                            f"({key[:80]}). Remove it, or use git in a terminal.")
        theirs = [v for k, v in mine if k == key]
        out.append(f"{key}={theirs[-1] if theirs else ''}")
    if any(k.startswith("credential.") for k, _ in local):  # the repo's credential helpers are dropped, yours kept
        out.append("credential.helper=")
        out += [f"{k}={v}" for k, v in mine if k.startswith("credential.") and "=" not in k]
    if network:
        risky = sorted({k for k, _ in local if NET_RISKY_KEYS.fullmatch(k)})
        if risky:
            raise GitError("unsafe_config", "This repository's own config changes how git connects ("
                           + ", ".join(risky) + "), which could expose your credentials. Remove those settings "
                           "(git config --local --unset <name>) or use git in a terminal.", keys=risky)
    return out


def _ssh_command(entries):
    if os.environ.get("GIT_SSH_COMMAND"):
        return os.environ["GIT_SSH_COMMAND"]
    mine = [v for s, k, v in entries if k == "core.sshcommand" and s not in ("local", "worktree")]
    if mine:
        return mine[-1]
    return None if os.environ.get("GIT_SSH") else "ssh -oBatchMode=yes"


_HOOKS_DIR = []


def _no_hooks():
    """An empty folder used as core.hooksPath for read-only commands: no hook can run."""
    if not _HOOKS_DIR or not os.path.isdir(_HOOKS_DIR[0]):
        _HOOKS_DIR[:] = [tempfile.mkdtemp(prefix="apiman-nohooks-")]
    return _HOOKS_DIR[0]


def _kill(p):
    try:
        kill_tree(p)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        p.kill()
    except OSError:
        pass


def run(root, args, read_only=True, network=False, timeout=None, cap=MAX_OUTPUT, check=True, cwd=None, literal=True, hooks=True):
    """Runs one git command in the data folder. Returns (exit code, stdout bytes, stderr text with credentials hidden).
    check=True raises GitError("git") on a non-zero exit. literal=False only for a path git gave us (check-ignore)."""
    exe = git_exe()[0]
    entries = _config(root)
    cmd = [exe, "--no-pager"]
    for o in _overrides(entries, read_only, network, hooks):
        cmd += ["-c", o]
    env = _env(read_only, _ssh_command(entries) if network else None)
    if not literal:
        env["GIT_LITERAL_PATHSPECS"] = "0"
    code, out, err = _exec(cmd + list(args), cwd or root, env,
                           timeout or (NETWORK_TIMEOUT if network else TIMEOUT if read_only else WRITE_TIMEOUT), cap)
    err = scrub(err.decode("utf-8", "replace"))
    if check and code:
        raise GitError("git", err.strip() or f"git {args[0]} failed", output=scrub(out.decode("utf-8", "replace")))
    return code, out, err


def _exec(cmd, cwd, env, timeout, cap, stdin=None):
    """(exit code, stdout, stderr) of one command, killed (with what it started) on timeout or when either output
    passes cap bytes: a huge repo or a hostile config can't hang or exhaust the server. stdin: bytes to send (the
    credential protocol), else none."""
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_spawn_flags())
    bufs, over = [bytearray(), bytearray()], []

    def pump(stream, buf):
        with stream:
            while chunk := stream.read1(1 << 16):
                if len(buf) + len(chunk) > cap:
                    over.append(1)
                    _kill(p)
                    return
                buf += chunk
    pumps = [threading.Thread(target=pump, args=(s, b), daemon=True) for s, b in zip((p.stdout, p.stderr), bufs)]
    for t in pumps:
        t.start()
    if stdin is not None:
        try:
            with p.stdin:
                p.stdin.write(stdin)
        except OSError:  # it exited without reading: its exit code says why
            pass
    what = next((a for a in cmd[1:] if not a.startswith("-") and "=" not in a), "git")  # the subcommand, for messages
    try:
        p.wait(timeout)
    except subprocess.TimeoutExpired:
        _kill(p)
        p.wait(10)
        raise GitError("timeout", f"git {what} took too long and was stopped.", 504)
    finally:
        for t in pumps:
            t.join(5)
    if over:
        raise GitError("too_large", f"git {what} answered with more than {cap // (1024 * 1024)} MB.", 413)
    return p.returncode, bytes(bufs[0]), bytes(bufs[1])


def _text(b):
    return b.decode("utf-8", "surrogateescape")


# ---------------------------------------------------------------- the repository and its paths

def repo(root):
    """{"top", "prefix", "gitdir"} for the data folder, or raises not_repo / unsafe_repo / outside_worktree."""
    code, out, err = run(root, ["rev-parse", "--show-prefix", "--path-format=absolute", "--show-toplevel", "--git-dir"], check=False)
    if code:
        if "dubious ownership" in err:
            raise GitError("unsafe_repo", "Git refuses this repository: it belongs to another user (git's "
                                          "safe.directory protection). Open it as its owner, or trust it in a terminal "
                                          "with git config --global --add safe.directory <path>.", detail=err.strip())
        raise GitError("not_repo", "The data folder isn't in a git repository.")
    prefix, top, gitdir = (_text(out).split("\n") + ["", "", ""])[:3]
    if not top or not Path(root).resolve().is_relative_to(Path(top).resolve()) or not _own_worktree(Path(top), Path(gitdir)):
        raise GitError("outside_worktree", "This repository's config moves its work tree to another folder, so a "
                                           "pull or switch could change files outside the data folder. ApiMan won't use it.")
    return {"top": Path(top), "prefix": prefix, "gitdir": Path(gitdir)}


def _own_worktree(top, gitdir):
    """Whether top/.git leads to this git dir: a normal repo (top/.git is it), a linked worktree or a submodule
    (top/.git is a "gitdir: ..." file pointing at it). A core.worktree set to some other folder fails this."""
    dot = top / ".git"
    try:
        if dot.is_dir() and not dot.is_symlink():
            return dot.resolve() == gitdir.resolve()
        if dot.is_file():
            first = dot.read_text("utf-8", "replace").split("\n", 1)[0]
            return first.startswith("gitdir: ") and (top / first[8:].strip()).resolve() == gitdir.resolve()
    except OSError:
        pass
    return False


def repo_state(gitdir):
    """The operation in progress (merge, rebase, cherry-pick, revert) or None."""
    for name, state in (("MERGE_HEAD", "merge"), ("rebase-merge", "rebase"), ("rebase-apply", "rebase"),
                        ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert")):
        if (gitdir / name).exists():
            return state
    return None


def rel_path(root, path):
    """A data-folder-relative POSIX path from a request, checked: inside the data folder, reached without a symlink,
    never in .git or .apiman. It is only ever passed after `--` (literal pathspecs) or inside rev:path, so a leading
    "-" is just part of a file name."""
    if not isinstance(path, str) or not path or len(path) > 4096 or any(c in path for c in "\0\r\n"):
        raise ValueError("Invalid path")
    if os.name == "nt" and ("\\" in path or ":" in path):
        raise ValueError("Invalid path")
    segs = path.split("/")
    if path.startswith("/") or any(s in ("", ".", "..") for s in segs):
        raise ValueError("Invalid path")
    for s in segs:
        low = s.lower().rstrip(". ") if os.name == "nt" else s.lower()
        if low in (".git", ".apiman") or (os.name == "nt" and re.fullmatch(r"(?i)(git|apiman)~\d+", s)):  # 8.3 aliases
            raise ValueError(f"Invalid path: {path} is in a folder ApiMan never puts in git")
    d = Path(root)
    for s in segs[:-1]:
        d = d / s
        if d.is_symlink() or (d.exists() and not d.is_dir()):
            raise ValueError("Invalid path: it goes through a link")
    return "/".join(segs)


def _file(root, rel):
    return Path(root).joinpath(*rel.split("/"))


def _side_blob(root, rev):
    """One stored version (HEAD:path, :2:path, <commit>:path) as {text, binary, size, tooLarge}, or None if absent."""
    code, out, _ = run(root, ["cat-file", "-s", rev], check=False)
    if code:
        return None
    size = int(out or 0)
    if size > MAX_TEXT:
        return {"text": None, "binary": None, "size": size, "tooLarge": True}
    return _side(run(root, ["cat-file", "blob", rev], cap=MAX_TEXT + 1)[1])


def _side(data):
    binary = b"\0" in data[:8000]  # git's own test
    return {"text": None if binary else data.decode("utf-8", "replace"), "binary": binary, "size": len(data), "tooLarge": False}


def _side_work(root, rel):
    p = _file(root, rel)
    try:
        if p.is_symlink():
            return _side(os.readlink(p).encode("utf-8", "surrogateescape"))  # git stores a link as its target
        if not p.is_file():
            return None
        size = p.stat().st_size
        if size > MAX_TEXT:
            return {"text": None, "binary": None, "size": size, "tooLarge": True}
        return _side(p.read_bytes())
    except OSError:
        return None


# ---------------------------------------------------------------- detect, status, init

def detect(root):
    """What the page needs to show the git panel; never raises for a missing git or a folder that isn't a repo."""
    try:
        vstr = git_exe()[2]
    except GitError as e:
        old = e.code == "too_old"
        return {"installed": old, "tooOld": old, "version": e.extra.get("version"), "help": str(e)}
    info = {"installed": True, "version": vstr, "repo": False, "busy": OP, "job": job_state()}
    try:
        r = repo(root)
    except GitError as e:
        return {**info, **({"error": str(e), "code": e.code} if e.code != "not_repo" else {})}
    ignored = bool(r["prefix"]) and run(root, ["check-ignore", "-q", "--", r["prefix"]], cwd=r["top"], check=False, literal=False)[0] == 0
    entries = _config(root)
    ident = {k.split(".")[1]: v for s, k, v in entries if k in ("user.name", "user.email")}
    branches = list_branches(root)
    remotes = []
    for name in _text(run(root, ["remote"])[1]).split():
        urls = lambda *a: [mask_url(u) for u in _text(run(root, ["remote", "get-url", *a, "--all", name], check=False)[1]).split("\n") if u]
        remotes.append({"name": name, "urls": urls(), "pushUrls": urls("--push")})
    return {**info, "repo": True, "root": str(r["top"]), "prefix": r["prefix"], "dataIgnored": ignored,
            "state": repo_state(r["gitdir"]), "identity": {"name": ident.get("name"), "email": ident.get("email")},
            "remotes": remotes, **{k: branches[k] for k in ("branch", "detached", "head", "upstream", "ahead", "behind")}}


def status(root):
    """Changes in the data folder (porcelain v2, NUL-separated: any file name works)."""
    r = repo(root)
    out = run(root, ["status", "--porcelain=v2", "--branch", "-z", "--untracked-files=all", "--ignore-submodules=all",
                     "--renames", "--", "."])[1]
    fields, i = _text(out).split("\0"), 0
    head = {"oid": None, "head": None, "upstream": None, "ab": None}
    files, truncated = [], False
    while i < len(fields):
        f, i = fields[i], i + 1
        if not f:
            continue
        if f.startswith("# branch."):
            k, _, v = f[9:].partition(" ")
            head[k] = v
            continue
        entry = {}
        if f[0] == "1":
            p = f.split(" ", 8)
            entry = {"xy": p[1], "path": p[8]}
        elif f[0] == "2":
            p = f.split(" ", 9)
            entry, i = {"xy": p[1], "path": p[9], "from": fields[i]}, i + 1
        elif f[0] == "u":
            p = f.split(" ", 10)
            entry = {"xy": p[1], "path": p[10], "conflict": {"base": p[3] != "000000", "ours": p[4] != "000000",
                                                              "theirs": p[5] != "000000"}}
        elif f[0] == "?":
            entry = {"xy": "??", "path": f[2:]}
        else:
            continue
        rel = _data_rel(r, entry["path"])
        if rel is None or rel.split("/")[0].lower() == ".apiman":
            continue  # outside the data folder, or ApiMan's private folder (never offered, even without an ignore file)
        entry["path"] = rel
        if "from" in entry:
            entry["from"] = _data_rel(r, entry["from"])
        x, y = entry["xy"]
        entry["kind"] = ("conflicted" if "conflict" in entry else "untracked" if x == "?" else "renamed" if x == "R"
                         else "deleted" if "D" in (x, y) else "added" if x == "A" else "typechange" if "T" in (x, y) else "modified")
        entry["staged"] = x not in ".?"
        if len(files) >= MAX_FILES:
            truncated = True
            break
        files.append(entry)
    ab = re.fullmatch(r"\+(\d+) -(\d+)", head["ab"] or "")
    return {"branch": None if head["head"] in (None, "(detached)") else head["head"], "detached": head["head"] == "(detached)",
            "head": None if head["oid"] in (None, "(initial)") else head["oid"], "upstream": head["upstream"],
            "ahead": int(ab[1]) if ab else None, "behind": int(ab[2]) if ab else None,
            "state": repo_state(r["gitdir"]), "prefix": r["prefix"], "files": files, "truncated": truncated}


def _data_rel(r, repo_path):
    return repo_path[len(r["prefix"]):] if repo_path.startswith(r["prefix"]) else None


def init(root, body=None):
    """Makes the data folder a repository (unless it already is one, or is ignored by the one around it) and writes a
    .gitignore that keeps ApiMan's private folder, secrets files and virtualenvs out."""
    with exclusive("init"):
        git_exe()
        info = detect(root)
        if info.get("error"):  # e.g. a repository around it that git refuses, or one whose work tree is elsewhere
            raise GitError(info["code"], info["error"])
        if info["repo"] and not info["dataIgnored"]:
            raise GitError("already_repo", "The data folder is already in a git repository" +
                           (f" ({info['root']})." if info["prefix"] else "."))
        has_default = any(k == "init.defaultbranch" for _, k, _ in _config(root))
        run(root, ["init", "-q", *([] if has_default else ["--initial-branch=main"])], read_only=False)
        ignore = Path(root) / ".gitignore"
        if ignore.is_symlink():
            raise ValueError(".gitignore is a link; ApiMan won't write through it")
        have = ignore.read_text("utf-8").splitlines() if ignore.exists() else []
        missing = [x for x in DEFAULT_IGNORE if x not in have]
        if missing:
            with open(ignore, "a", encoding="utf-8", newline="\n") as f:
                f.write(("\n" if have and have[-1] else "") + "# ApiMan: never commit these\n" + "\n".join(missing) + "\n")
    return detect(root)


# ---------------------------------------------------------------- file versions

def file_versions(root, path, from_path=None):
    """HEAD and working versions of one file (from_path: its name in HEAD when renamed), plus base/ours/theirs while
    it's in conflict."""
    rel = rel_path(root, path)
    old = rel_path(root, from_path) if from_path else rel
    r = repo(root)
    out = {"path": rel, "head": _side_blob(root, f"HEAD:{r['prefix']}{old}"), "work": _side_work(root, rel)}
    code, staged, _ = run(root, ["ls-files", "-u", "-z", "--", rel])
    if staged:
        out["conflict"] = {k: _side_blob(root, f":{n}:{r['prefix']}{rel}") for n, k in ((1, "base"), (2, "ours"), (3, "theirs"))}
    return out


def show(root, commit, path):
    rel = rel_path(root, path)
    side = _side_blob(root, f"{_commit(commit)}:{repo(root)['prefix']}{rel}")
    if side is None:
        raise FileNotFoundError(path)
    return {"commit": commit, "path": rel, **side}


def _commit(c):
    if not isinstance(c, str) or not COMMIT_RE.fullmatch(c):
        raise ValueError("Invalid commit")
    return c


# ---------------------------------------------------------------- the lock and the background job

def _acquire(op):
    global OP
    if not LOCK.acquire(blocking=False):
        raise GitError("busy", f"Git is busy ({OP}): try again when it has finished.", op=OP)
    OP = op


@contextmanager
def exclusive(op):
    global OP
    _acquire(op)
    try:
        yield
    finally:
        OP = None
        LOCK.release()


def job_state():
    return dict(JOB) if JOB else None


def _start_job(op, work):
    """Runs work() in the background holding LOCK; the page polls job_state()."""
    global JOB
    _acquire(op)
    JOB = {"id": (JOB or {}).get("id", 0) + 1, "op": op, "running": True, "startedAt": time.time()}

    def go():
        global OP
        done = {}
        try:
            done = {"ok": True, "result": work()}
        except GitError as e:
            done = {"ok": False, "error": str(e), "code": e.code, **e.extra}
        except Exception as e:  # never leave the job "running" forever
            done = {"ok": False, "error": scrub(str(e)), "code": "git"}
        finally:
            JOB.update(done, running=False, finishedAt=time.time())
            OP = None
            LOCK.release()
    threading.Thread(target=go, daemon=True).start()
    return job_state()


# ---------------------------------------------------------------- identity, commit, discard, restore

def _identity_missing(root):
    keys = {k for _, k, v in _config(root) if v.strip()}
    return [k for k in ("user.name", "user.email") if k not in keys]


def set_identity(root, body):
    name, email = (body or {}).get("name"), (body or {}).get("email")
    for v, what in ((name, "name"), (email, "email")):
        if not isinstance(v, str) or not v.strip() or len(v) > 200 or any(c in v for c in "\0\r\n<>") or v.strip().startswith("-"):
            raise ValueError(f"Invalid {what}")
    if " " in email.strip() or "@" not in email:
        raise ValueError("Invalid email")
    repo(root)
    with exclusive("identity"):
        run(root, ["config", "--local", "user.name", name.strip()], read_only=False)
        run(root, ["config", "--local", "user.email", email.strip()], read_only=False)
    return {"name": name.strip(), "email": email.strip()}


def _paths(root, paths):
    if not isinstance(paths, list) or not paths or len(paths) > MAX_FILES:
        raise ValueError("Choose the files")
    return list(dict.fromkeys(rel_path(root, p) for p in paths))


def _need_identity(root):
    missing = _identity_missing(root)
    if missing:
        raise GitError("identity", "Git needs your name and email for commits.", missing=missing)


def commit(root, body):
    """Stages the chosen files (new, changed, deleted, renamed) and commits only them. Hooks run; a failing hook's
    output comes back."""
    body = body if isinstance(body, dict) else {}
    message, paths = commit_args(root, body)
    with exclusive("commit"):
        return commit_paths(root, message, paths)


def commit_args(root, body):
    """(message, paths) of a commit request, checked."""
    message = body.get("message")
    if not isinstance(message, str) or not message.strip() or len(message) > 65536 or "\0" in message:
        raise ValueError("Write a commit message")
    paths = _paths(root, body.get("paths"))
    for p in paths:
        f = _file(root, p)
        if f.is_dir() and not f.is_symlink():
            raise ValueError(f"Invalid path: {p} is a folder; choose its files")
    return message, paths


def commit_paths(root, message, paths):
    """The commit itself; the caller holds LOCK."""
    st = status(root)
    if st["state"]:
        raise GitError("in_progress", f"A {st['state']} is in progress: finish or abort it first.", state=st["state"])
    _need_identity(root)
    renames = {f["path"]: f["from"] for f in st["files"] if f.get("from")}
    paths += [renames[p] for p in list(paths) if renames.get(p) and renames[p] not in paths]
    run(root, ["add", "-A", "--", *paths], read_only=False)
    code, out, err = run(root, ["commit", "-q", "-m", message, "--only", "--", *paths], read_only=False, check=False)
    if code:
        text = (scrub(_text(out)) + err).strip()
        if "nothing to commit" in text or "no changes added" in text:
            raise GitError("nothing_to_commit", "Those files have no changes to commit.")
        if "did not match any file" in text:
            raise GitError("stale", "Some of those files changed since the list was shown. Look again, then commit.", output=text)
        raise GitError("commit_failed", "The commit didn't go through" + (" (a hook refused it)." if text else "."), output=text)
    return _head(root)


def _head(root):
    h, s = _text(run(root, ["log", "-1", "--no-show-signature", "--format=%H%x00%s"])[1]).rstrip("\n").split("\0", 1)
    return {"commit": h, "subject": s}


def discard(root, body):
    """Puts the chosen files back as they are in HEAD. Untracked files are deleted, but only those named."""
    body = body if isinstance(body, dict) else {}
    if body.get("confirm") is not True:
        raise ValueError("Discarding changes can't be undone: send confirm: true")
    paths = _paths(root, body.get("paths"))
    with exclusive("discard"):
        st = status(root)
        if st["state"]:
            raise GitError("in_progress", f"A {st['state']} is in progress: discarding now would leave changes out of it. "
                                            "Finish or abort it first.", state=st["state"])
        by_path = {f["path"]: f for f in st["files"]}
        tracked, removed = [], []
        for p in paths:
            f = by_path.get(p)
            if not f:
                continue
            if f["kind"] == "conflicted":
                raise GitError("conflicted", f"{p} is in conflict: resolve it, or abort the merge.")
            if f["kind"] == "untracked":
                target = _file(root, p)
                if target.is_dir() and not target.is_symlink():
                    raise ValueError(f"Invalid path: {p} is a folder")
                target.unlink()
                removed.append(p)
            else:
                tracked += [p] + ([f["from"]] if f.get("from") else [])
        if tracked:
            if st["head"]:
                run(root, ["restore", "--source=HEAD", "--staged", "--worktree", "--", *tracked], read_only=False)
            else:  # no commit yet: a staged new file goes back to nothing
                run(root, ["rm", "-q", "--cached", "--", *tracked], read_only=False)
                for p in tracked:
                    _file(root, p).unlink(missing_ok=True)
        return {"discarded": tracked + removed}


def history(root, path, limit=200):
    """Commits that changed one file, newest first, following renames; `path` is its name at that commit."""
    rel = rel_path(root, path)
    limit = max(1, min(int(limit or 200), MAX_LOG))
    r = repo(root)
    code, out, err = run(root, ["log", "--follow", f"-n{limit}", "--no-textconv", "--no-ext-diff", "--no-show-signature",
                                "--name-only", "-z", "--format=%x1e%H%x00%an%x00%ae%x00%aI%x00%s", "--", rel], check=False)
    if code:
        if "does not have any commits" in err or "unknown revision" in err:
            return {"path": rel, "commits": []}
        raise GitError("git", err.strip())
    commits, current = [], rel
    for rec in _text(out).split("\x1e")[1:]:
        f = rec.split("\0")
        if len(f) < 5 or not COMMIT_RE.fullmatch(f[0]):
            continue
        names = [x.strip("\n") for x in f[5:] if x.strip("\n")]
        if names:
            current = _data_rel(r, names[0])
        commits.append({"commit": f[0], "author": f[1], "email": f[2], "date": f[3], "subject": f[4], "path": current})
    return {"path": rel, "commits": commits}


def restore(root, body):
    """Puts a file's version from a commit into the working folder: a normal change you can review and commit, never a
    history rewrite. `from` is the file's name in that commit when it was renamed since."""
    body = body if isinstance(body, dict) else {}
    commit_id = _commit(body.get("commit"))
    rel = rel_path(root, body.get("path"))
    old = rel_path(root, body["from"]) if body.get("from") else rel
    with exclusive("restore"):
        r = repo(root)
        st = status(root)
        if st["state"]:
            raise GitError("in_progress", f"A {st['state']} is in progress: finish or abort it first.", state=st["state"])
        if body.get("confirm") is not True and any(f["path"] == rel for f in st["files"]):
            raise GitError("would_overwrite", f"{rel} has changes that aren't committed: restoring replaces them, and "
                                                "they can't be got back.", files=[rel])
        rev = f"{commit_id}:{r['prefix']}{old}"
        if run(root, ["cat-file", "-e", rev], check=False)[0]:
            raise FileNotFoundError(old)
        if old == rel:
            run(root, ["restore", f"--source={commit_id}", "--worktree", "--", rel], read_only=False)
        else:
            _write(root, rel, run(root, ["cat-file", "blob", rev], cap=MAX_OUTPUT)[1])
    return {"path": rel, "commit": commit_id}


def _write(root, rel, data):
    """Atomic write of a file in the data folder; never through a link."""
    target = _file(root, rel)
    if target.is_symlink():
        raise ValueError(f"Invalid path: {rel} is a link")
    target.parent.mkdir(parents=True, exist_ok=True)
    mode = target.stat().st_mode & 0o777 if target.exists() else None
    tmp = target.parent / f".apiman-{secrets.token_hex(6)}.tmp"
    # O_EXCL: never through something already there; 0o666 less the umask, like any file git or an editor creates
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------- branches

def list_branches(root):
    out = run(root, ["for-each-ref", "--format=%(refname)%00%(objectname)%00%(upstream:short)%00%(upstream:track,nobracket)"
                     "%00%(HEAD)%00%(committerdate:iso-strict)%00%(contents:subject)", "refs/heads", "refs/remotes"])[1]
    local, remote, current = [], [], None
    for line in _text(out).split("\n"):
        f = line.split("\0")
        if len(f) < 7:
            continue
        ref, oid, up, track, is_head, date, subject = f[:7]
        if ref.startswith("refs/heads/"):
            ahead, behind = re.search(r"ahead (\d+)", track), re.search(r"behind (\d+)", track)
            b = {"name": ref[11:], "commit": oid, "current": is_head == "*", "upstream": up or None, "gone": track == "gone",
                 "ahead": int(ahead[1]) if ahead else 0 if up and track != "gone" else None,
                 "behind": int(behind[1]) if behind else 0 if up and track != "gone" else None, "date": date, "subject": subject}
            local.append(b)
            current = b if b["current"] else current
        elif not ref.endswith("/HEAD"):
            name = ref[13:]
            remote.append({"name": name, "remote": name.split("/")[0], "branch": name.split("/", 1)[-1], "commit": oid,
                           "date": date, "subject": subject})
    head = _text(run(root, ["rev-parse", "-q", "--verify", "HEAD"], check=False)[1]).strip() or None
    code, sym, _ = run(root, ["symbolic-ref", "-q", "--short", "HEAD"], check=False)  # also names a branch with no commits yet
    return {"branch": _text(sym).strip() if not code else None, "detached": bool(code) and head is not None,
            "head": head, "upstream": current and current["upstream"], "gone": bool(current and current["gone"]),
            "ahead": current and current["ahead"], "behind": current and current["behind"], "local": local, "remote": remote}


def branch_name(root, name):
    """A new or existing branch name from a request: git's own rules (check-ref-format), never an option."""
    if not isinstance(name, str) or not BRANCH_RE.fullmatch(name) or "@{" in name:
        raise ValueError("Invalid branch name")
    code, out, _ = run(root, ["check-ref-format", "--branch", name], check=False)
    if code or _text(out).strip() != name:
        raise ValueError("Invalid branch name")
    return name


def _ref_exists(root, ref):
    return run(root, ["show-ref", "--verify", "--quiet", ref], check=False)[0] == 0


def create_branch(root, body):
    body = body if isinstance(body, dict) else {}
    name = branch_name(root, body.get("name"))
    start = []
    if body.get("from"):
        frm = body["from"]
        if not isinstance(frm, str) or not BRANCH_RE.fullmatch(frm):
            raise ValueError("Invalid starting point")
        code, out, _ = run(root, ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{frm}^{{commit}}"], check=False)
        if code:
            raise FileNotFoundError(frm)
        start = [_text(out).strip()]
    with exclusive("branch"):
        repo(root)
        if _ref_exists(root, f"refs/heads/{name}"):
            raise GitError("exists", f"A branch called {name} already exists.")
        if body.get("switch"):
            _switch(root, ["switch", "--no-guess", "-c", name, *start])
        else:
            run(root, ["branch", "--no-track", "--", name, *start], read_only=False, hooks=False)
    return list_branches(root)


def switch(root, body):
    """Switches to a local branch, or creates one tracking a remote branch ("origin/x"). Never forces: local changes
    that would be overwritten stop it, and nothing is changed."""
    name = branch_name(root, (body or {}).get("branch") if isinstance(body, dict) else None)
    with exclusive("switch"):
        st = status(root)
        if st["state"]:
            raise GitError("in_progress", f"A {st['state']} is in progress: finish or abort it first.", state=st["state"])
        if _ref_exists(root, f"refs/heads/{name}"):
            _switch(root, ["switch", "--no-guess", "--no-recurse-submodules", "--", name])
        elif _ref_exists(root, f"refs/remotes/{name}"):
            _switch(root, ["switch", "--no-recurse-submodules", "--track", f"refs/remotes/{name}"])
        else:
            raise FileNotFoundError(name)
    return list_branches(root)


def _switch(root, args):
    code, _, err = run(root, args, read_only=False, check=False)
    if code:
        if "would be overwritten" in err:
            files = [ln.strip() for ln in err.splitlines() if ln.startswith("\t")]
            raise GitError("would_overwrite", "You have changes that switching would overwrite: commit or discard them "
                                              "first. Nothing was changed.", files=files)
        if "already exists" in err:
            local = args[-1].split("/", 3)[-1] if args[-1].startswith("refs/remotes/") else args[-1]
            raise GitError("exists", f"A local branch called {local} already exists: switch to it instead.")
        raise GitError("git", err.strip())


def delete_branch(root, name):
    name = branch_name(root, name)
    with exclusive("branch"):
        if not _ref_exists(root, f"refs/heads/{name}"):
            raise FileNotFoundError(name)
        code, _, err = run(root, ["branch", "-d", "--", name], read_only=False, check=False, hooks=False)
        if code:
            if "not fully merged" in err:
                raise GitError("not_merged", f"{name} has commits that aren't merged anywhere; ApiMan only deletes merged branches.")
            if "checked out" in err or "cannot delete" in err.lower():
                raise GitError("current", f"{name} is the current branch: switch to another one first.")
            raise GitError("git", err.strip())
    return list_branches(root)


# ---------------------------------------------------------------- remotes: fetch, pull, push

def _remote(root, name):
    if not isinstance(name, str) or not REMOTE_RE.fullmatch(name):
        raise ValueError("Invalid remote")
    if name not in _text(run(root, ["remote"])[1]).split():
        raise FileNotFoundError(name)
    for args in (["--all"], ["--push", "--all"]):
        for url in _text(run(root, ["remote", "get-url", *args, name])[1]).split("\n"):
            if url and not url_allowed(url):
                raise GitError("bad_remote", f"ApiMan only talks to https:// and ssh remotes; {name} is "
                                             f"{mask_url(url)[:200]}.", remote=name)
    return name


def url_allowed(url):
    """https://, ssh:// and scp-style user@host:path. Never ext::, file://, git://, http:// or a local path."""
    if re.match(r"(?i)https://[^\s/]", url) or re.match(r"(?i)ssh://[^\s/-]", url):
        return True
    if "://" not in url and re.fullmatch(r"([A-Za-z0-9._~][^@/:\s]*@)?[A-Za-z0-9][A-Za-z0-9.-]+:(?!:)[^\s]*", url):  # scp-style
        return True
    if ALLOW_LOCAL_REMOTES:
        return os.path.isabs(url) or url.startswith("file://") or bool(re.match(r"http://([^@/]*@)?127\.0\.0\.1[:/]", url))
    return False


def _net_error(err):
    low = err.lower()
    if any(s in low for s in ("terminal prompts disabled", "could not read username", "could not read password",
                              "authentication failed", "permission denied", "invalid username or password",
                              "returned error: 401", "returned error: 403", "repository not found", "access denied")):
        return GitError("auth", "The remote needs you to sign in (or this account has no access). Set up git's "
                                "credentials once in a terminal (e.g. a clone or push there, or your SSH key); ApiMan "
                                "then uses the same credential helper/keychain.", 502, detail=err.strip())
    if "host key verification failed" in low:
        return GitError("auth", "SSH doesn't know this server's host key yet: connect once in a terminal "
                                "(ssh -T <host>) to accept it.", 502, detail=err.strip())
    if any(s in low for s in ("could not resolve host", "connection refused", "timed out", "unable to access",
                              "network is unreachable", "could not connect")):
        return GitError("network", "Couldn't reach the remote.", 502, detail=err.strip())
    return GitError("git", err.strip() or "The remote operation failed", 502)


def _net(root, args):
    code, out, err = run(root, args, read_only=False, network=True, check=False, hooks=False)  # a fetch
    if code:
        raise _net_error(err)
    return _text(out), err


def _default_remote(root, branch):
    code, out, _ = run(root, ["config", f"branch.{branch}.remote"], check=False) if branch else (1, b"", "")
    if not code:
        return _text(out).strip()
    names = _text(run(root, ["remote"])[1]).split()
    if "origin" in names or len(names) == 1:
        return "origin" if "origin" in names else names[0]
    raise GitError("no_remote", "There's no remote to use." if not names else "Choose which remote to use.", remotes=names)


def fetch(root, body):
    body = body if isinstance(body, dict) else {}
    repo(root)
    st = list_branches(root)
    name = _remote(root, body.get("remote") or _default_remote(root, st["branch"]))
    _overrides(_config(root), False, True)  # refuse now (not in the job) if the repo's config is unsafe for the network

    def work():
        _net(root, ["fetch", "--no-recurse-submodules", "--", name])
        return {"remote": name, **_ab(root)}
    return _start_job("fetch", work)


def _ab(root):
    b = list_branches(root)
    return {k: b[k] for k in ("branch", "upstream", "ahead", "behind")}


def pull(root, body=None):
    """Fetch, then merge the upstream branch (a fast-forward when possible; never a rebase). Conflicts are left for
    the page to resolve (resolve, merge_continue or merge_abort)."""
    b = _on_branch(root, "pull")
    if not b["upstream"]:
        raise GitError("no_upstream", f"{b['branch']} doesn't track a remote branch yet: push it first.")
    if b["gone"]:
        raise GitError("upstream_gone", f"{b['upstream']} was deleted on the remote, so there's nothing to pull. Push to "
                                          "put {b['branch']} back there, or switch to another branch.")
    name = _remote(root, _default_remote(root, b["branch"]))
    _overrides(_config(root), False, True)

    def work():
        _net(root, ["fetch", "--no-recurse-submodules", "--", name])
        if list_branches(root)["gone"]:
            raise GitError("upstream_gone", f"{b['upstream']} was deleted on the remote, so there's nothing to pull.")
        return merge_upstream(root)
    return _start_job("pull", work)


def _on_branch(root, what):
    """Branch info, checked: no merge/rebase in progress and on a branch."""
    r = repo(root)
    if repo_state(r["gitdir"]):
        raise GitError("in_progress", f"A {repo_state(r['gitdir'])} is in progress: finish or abort it first.")
    b = list_branches(root)
    if not b["branch"]:
        raise GitError("detached", f"You're not on a branch (detached HEAD): switch to a branch to {what}.")
    return b


def merge_upstream(root, ff_only=False):
    """Merges @{upstream} into the current branch; the caller holds LOCK. Conflicts come back in `conflicts`."""
    code, out, err = run(root, ["merge", "--no-edit", "--ff-only" if ff_only else "--ff", "--no-stat", "@{upstream}"],
                         read_only=False, check=False)
    text = _text(out) + err
    if code:
        if "would be overwritten" in text:
            files = [ln.strip() for ln in text.splitlines() if ln.startswith("\t")]
            raise GitError("would_overwrite", "You have changes the pull would overwrite: commit or discard them "
                                              "first. Nothing was changed.", files=files)
        if ff_only and ("Not possible to fast-forward" in text or "Diverging branches" in text):
            raise GitError("diverged", "Your branch and the remote's have both changed: a sync (merge) is needed.")
        if "CONFLICT" in text or "Automatic merge failed" in text:
            return {"conflicts": [f["path"] for f in status(root)["files"] if f["kind"] == "conflicted"],
                    "conflictsOutside": _conflicts_outside(root), **_ab(root)}
        raise GitError("merge_failed", "The merge didn't go through.", output=text.strip())
    return {"upToDate": "Already up to date" in text, "fastForward": "Fast-forward" in text, "conflicts": [], "conflictsOutside": [], **_ab(root)}


def _conflicts_outside(root):
    """Conflicted files of the whole repository that are outside the data folder (its paths from the repository's top)."""
    r = repo(root)
    if not r["prefix"]:
        return []
    out = _text(run(root, ["ls-files", "-u", "-z"], cwd=r["top"])[1])
    paths = {e.split("\t", 1)[1] for e in out.split("\0") if "\t" in e}
    return sorted(p for p in paths if not p.startswith(r["prefix"]))


def push(root, body):
    """Pushes the current branch; the first push sets its upstream. Never forced: a rejected push says to pull first."""
    body = body if isinstance(body, dict) else {}
    repo(root)
    b = list_branches(root)
    if not b["branch"]:
        raise GitError("detached", "You're not on a branch (detached HEAD): switch to a branch to push.")
    branch = b["branch"]
    name = _remote(root, body.get("remote") or _default_remote(root, branch))
    _overrides(_config(root), False, True)
    return _start_job("push", lambda: push_branch(root, name, branch))


def push_branch(root, name, branch):
    """Pushes branch to its upstream on remote `name` (setting it on the first push); the caller holds LOCK."""
    merge_ref = None
    if _text(run(root, ["config", f"branch.{branch}.remote"], check=False)[1]).strip() == name:
        code, out, _ = run(root, ["config", f"branch.{branch}.merge"], check=False)
        merge_ref = _text(out).strip() if not code and _text(out).startswith("refs/heads/") else None
    refspec = f"refs/heads/{branch}:{merge_ref or 'refs/heads/' + branch}"
    code, out, err = run(root, ["push", "--porcelain", *([] if merge_ref else ["--set-upstream"]), "--", name, refspec],
                         read_only=False, network=True, check=False)
    text = _text(out) + err
    if code:
        if "[rejected]" in text or "non-fast-forward" in text or "fetch first" in text:
            raise GitError("rejected", "The remote has commits you don't have yet: pull first, then push.", 409)
        if "[remote rejected]" in text:
            raise GitError("remote_rejected", "The remote refused the push.", 502, detail=scrub(text).strip())
        raise _net_error(err)
    return {"remote": name, **_ab(root)}


def _run_is_going():
    with runs.RUNS_LOCK:
        return runs.run_going()


def sync(root, body=None):
    """One step for "get me up to date and share my commits": fetch, merge the upstream (fast-forward when possible,
    conflicts handed to the page as for pull), then push when ahead (or when the branch isn't on the remote yet).
    auto: true is the unattended form (an auto-pull timer in the page): fetch and fast-forward only, never a merge
    commit or a push, skipped while a run is going; local changes in the way leave everything as it was."""
    body = body if isinstance(body, dict) else {}
    auto = body.get("auto") is True
    b = _on_branch(root, "sync")
    if auto and not b["upstream"]:
        raise GitError("no_upstream", f"{b['branch']} doesn't track a remote branch yet: push it first.")
    name = _remote(root, body.get("remote") or _default_remote(root, b["branch"]))
    _overrides(_config(root), False, True)
    if auto and _run_is_going():
        raise GitError("run_going", "A run is going: auto-pull waits until it has finished.")

    def work():
        _net(root, ["fetch", "--no-recurse-submodules", "--", name])
        now = list_branches(root)
        out = {"merged": None, "pushed": False, "conflicts": [], "skipped": None}
        if now["upstream"] and now["behind"]:
            if auto and _run_is_going():
                return {**out, "skipped": "run_going", **_ab(root)}
            try:
                out["merged"] = merge_upstream(root, ff_only=auto)
            except GitError as e:
                if auto and e.code in ("would_overwrite", "diverged"):
                    return {**out, "skipped": e.code, **_ab(root)}
                raise
            if out["merged"]["conflicts"]:
                return {**out, "conflicts": out["merged"]["conflicts"], **_ab(root)}
        now = list_branches(root)
        if not auto and (not now["upstream"] or now["gone"] or now["ahead"]):  # gone: the branch was deleted there, push it back
            push_branch(root, name, now["branch"])
            out["pushed"] = True
        return {**out, **_ab(root)}
    return _start_job("sync", work)


# ---------------------------------------------------------------- remotes: add, change, remove

def remote_url(url):
    """A remote URL from a request: https:// or ssh only (url_allowed), never with a password or token in it."""
    if not isinstance(url, str) or len(url) > 2048 or not url_allowed(url) or any(c.isspace() or ord(c) < 32 for c in url):
        raise ValueError("Remote URLs must be https:// or ssh (git@host:path)")
    m = re.match(r"(?i)([a-z][a-z0-9+.-]*)://([^/@]*)@", url)
    if m and (m[1].lower() in ("https", "http") or ":" in m[2]):
        raise ValueError("Remote URLs can't hold a user name, password or token: ApiMan signs in through git's "
                         "credential helper instead")
    return url


def _remote_name(name):
    if not isinstance(name, str) or not REMOTE_RE.fullmatch(name):
        raise ValueError("Invalid remote name")
    return name


def _remote_names(root):
    return _text(run(root, ["remote"])[1]).split()


def add_remote(root, body):
    body = body if isinstance(body, dict) else {}
    name, url = _remote_name(body.get("name")), remote_url(body.get("url"))
    with exclusive("remote"):
        add_remote_unlocked(root, name, url)
    return detect(root)["remotes"]


def add_remote_unlocked(root, name, url):
    repo(root)
    if name in _remote_names(root):
        raise GitError("exists", f"There's already a remote called {name}.")
    run(root, ["remote", "add", "--", name, url], read_only=False)


def set_remote_url(root, name, body):
    name, url = _remote_name(name), remote_url((body or {}).get("url") if isinstance(body, dict) else None)
    with exclusive("remote"):
        repo(root)
        if name not in _remote_names(root):
            raise FileNotFoundError(name)
        # the remote then has this one URL: extra fetch URLs and separate push URLs go
        run(root, ["config", "--local", "--unset-all", f"remote.{name}.pushurl"], read_only=False, check=False)
        run(root, ["config", "--local", "--replace-all", f"remote.{name}.url", url], read_only=False)
    return detect(root)["remotes"]


def remove_remote(root, name):
    name = _remote_name(name)
    with exclusive("remote"):
        repo(root)
        if name not in _remote_names(root):
            raise FileNotFoundError(name)
        run(root, ["remote", "remove", "--", name], read_only=False)
    return detect(root)["remotes"]


# ---------------------------------------------------------------- clone

FOLDER_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._ -]{0,99}")


def clone(body, switch=None):
    """Clones an https repository into a new folder <parent>/<name>, as a job; with switch: true (and a `switch`
    callable from the HTTP layer) the clone then becomes the data folder. The content is untrusted: no hook runs
    (yours included), no submodule is fetched, only https (and ssh) are spoken, and the new repository's config is
    only what git itself writes. Credentials come from your credential helper, never from the URL."""
    body = body if isinstance(body, dict) else {}
    url = remote_url(body.get("url"))
    if not (url.lower().startswith("https://") or ALLOW_LOCAL_REMOTES):
        raise ValueError("Clone needs an https:// URL")
    parent = body.get("parent")
    if not isinstance(parent, str) or not parent or "\0" in parent or not os.path.isabs(parent):
        raise ValueError("Choose the folder to clone into (a full path)")
    if not os.path.isdir(parent):
        raise ValueError(f"That folder doesn't exist: {parent}")
    name = body.get("name") or re.sub(r"(?i)\.git$", "", url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1])
    if not isinstance(name, str) or not FOLDER_RE.fullmatch(name) or name.endswith((".", " ")) or name.lower().endswith(".git"):
        raise ValueError("Invalid folder name: letters, digits, spaces, '.', '_' and '-' only")
    target = Path(parent).resolve() / name
    if os.path.lexists(target):
        raise GitError("exists", f"{target} already exists: choose another name.", path=str(target))
    shallow, want_switch = body.get("shallow") is True, body.get("switch") is True and switch is not None
    exe = git_exe()[0]
    if want_switch and _run_is_going():
        raise GitError("run_going", "A run is going: wait for it or stop it before switching folders.")

    def work():
        empty = _no_hooks()
        cmd = [exe, "--no-pager", "-c", "core.hooksPath=" + empty, "-c", "core.fsmonitor=false", "-c", "submodule.recurse=false",
               "-c", "fetch.recurseSubmodules=false", "-c", "core.protectNTFS=true", "-c", "core.protectHFS=true",
               "clone", "--quiet", "--no-recurse-submodules", *(["--depth", "1"] if shallow else []), "--", url, str(target)]
        env = _env(read_only=False)  # GIT_ALLOW_PROTOCOL: https and ssh only, whatever any config says
        env["GIT_CEILING_DIRECTORIES"] = os.path.dirname(empty)  # runs outside any repository: no repo config is read
        try:
            code, _, err = _exec(cmd, empty, env, CLONE_TIMEOUT, MAX_OUTPUT)
        except GitError:
            shutil.rmtree(target, ignore_errors=True)  # stopped half way (it didn't exist before)
            raise
        if code:
            shutil.rmtree(target, ignore_errors=True)
            raise _net_error(scrub(err.decode("utf-8", "replace")))
        b = list_branches(target)
        result = {"path": str(target), "branch": b["branch"], "upstream": b["upstream"], "shallow": shallow, "switched": False}
        if want_switch:
            try:
                switch({"path": str(target)})
                result["switched"] = True
            except ValueError as e:  # a run started meanwhile: the clone is there, the data folder unchanged
                result["switchError"] = str(e)
        return result
    return _start_job("clone", work)


# ---------------------------------------------------------------- conflicts

def resolve(root, body):
    """Settles one conflicted file: with the final content (the page merged it), by taking ours or theirs whole, or by
    deleting it; then marks it resolved (git add / git rm)."""
    body = body if isinstance(body, dict) else {}
    rel = rel_path(root, body.get("path"))
    take, content, delete = body.get("take"), body.get("content"), body.get("delete") is True
    if sum(x is not None and x is not False for x in (take, content, delete or None)) != 1:
        raise ValueError("Send one of content, take (ours|theirs) or delete")
    if take not in (None, "ours", "theirs") or (content is not None and not isinstance(content, str)):
        raise ValueError("Invalid request body")
    with exclusive("resolve"):
        entry = next((f for f in status(root)["files"] if f["path"] == rel and f["kind"] == "conflicted"), None)
        if not entry:
            raise GitError("not_conflicted", f"{rel} isn't in conflict.")
        if content is not None:
            _write(root, rel, content.encode("utf-8"))
            run(root, ["add", "--", rel], read_only=False)
        elif delete or not entry["conflict"][take]:  # deleting, or taking the side that deleted it
            run(root, ["rm", "-q", "--", rel], read_only=False)
        else:
            run(root, ["checkout", f"--{take}", "--", rel], read_only=False)
            run(root, ["add", "--", rel], read_only=False)
    return status(root)


def merge_continue(root, body=None):
    with exclusive("merge"):
        st = status(root)
        if st["state"] != "merge":
            raise GitError("no_merge", "There's no merge in progress.")
        left = [f["path"] for f in st["files"] if f["kind"] == "conflicted"]
        outside = _conflicts_outside(root)
        if outside:
            raise GitError("conflicts_outside", "Files outside the data folder are in conflict too (" + ", ".join(outside[:5]) +
                           ("…" if len(outside) > 5 else "") + "). Resolve them in a terminal, or abort the merge.", files=outside)
        if left or run(root, ["ls-files", "-u", "-z"])[1]:
            raise GitError("conflicts_left", "Some files are still in conflict.", files=left)
        _need_identity(root)
        code, out, err = run(root, ["commit", "-q", "--no-edit"], read_only=False, check=False)
        if code:
            raise GitError("commit_failed", "The merge commit didn't go through.", output=(scrub(_text(out)) + err).strip())
        return _head(root)


def merge_abort(root, body=None):
    with exclusive("merge"):
        r = repo(root)
        if repo_state(r["gitdir"]) != "merge":
            raise GitError("no_merge", "There's no merge in progress.")
        run(root, ["merge", "--abort"], read_only=False)
    return status(root)
