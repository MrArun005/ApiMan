"""Automation: Robot Framework projects in the data folder.

A project is a folder with .robot files: the data folder itself, or any folder directly inside it. ApiMan lists
its suites, tests, tags and test data, suggests environment keys from the variables it uses but never defines,
and runs it with the project's own Python. A listener (robot_listener.py) streams every step, HTTP call and
browser screenshot to <data>/.apiman/runs/<run>/events.jsonl, which the page reads as the run goes.
This module finds and describes projects (suites, tests, tags, keys, endpoints), links, zip imports, test data
and the Python that runs them; robot_runner starts runs."""
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from .config import HERE
from .runs import robot_events, robot_runs, run_calls, runs_dir, write_meta
from .stores import FOLDER_RE, private_dir

ROBOT_SKIP_DIRS = {"node_modules", "venv", ".venv", "results", "output", "outputs", "reports", "__pycache__", "site-packages"}
DATA_EXTS = {".json", ".csv", ".yaml", ".yml", ".xlsx", ".xls", ".txt", ".xml", ".tsv"}
MAX_PROJECT_FILES = 3000      # files looked at per project
MAX_DATA_FILE = 2 * 1024 * 1024  # test data opened in the app
ROBOT_BUILTIN_VARS = {"curdir", "tempdir", "execdir", "outputdir", "outputfile", "logfile", "reportfile", "debugfile",
                      "testname", "testtags", "testdocumentation", "teststatus", "testmessage", "prevtestname",
                      "prevteststatus", "prevtestmessage", "suitename", "suitesource", "suitedocumentation",
                      "suitemetadata", "suitestatus", "suitemessage", "keywordstatus", "keywordmessage", "loglevel",
                      "options", "empty", "space", "true", "false", "none", "null", "/", ":", "\\n"}


def robot_norm(name):
    """Robot matches variable names ignoring case, spaces and underscores: ${BASE_URL} is ${baseUrl}."""
    return re.sub(r"[\s_]", "", name).lower()


def robot_walk(top):
    """Files below a project folder, skipping hidden folders, virtualenvs, outputs and links."""
    count = 0
    for dirpath, dirs, files in os.walk(top):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d.lower() not in ROBOT_SKIP_DIRS
                         and not os.path.islink(os.path.join(dirpath, d)))
        for f in sorted(files):
            p = Path(dirpath) / f
            if f.startswith(".") or p.is_symlink():
                continue
            count += 1
            if count > MAX_PROJECT_FILES:
                return
            yield p


VARFILE_DIRS = {"env", "envs", "environment", "environments", "config", "configs", "variables", "vars", "settings"}
PROJECT_MARKERS = {".git", "requirements.txt", "requirements-dev.txt", "pyproject.toml", "robot.toml", "tests", "test",
                   "testcases", "test_cases", "suites", "resources", "keywords", "libraries"}
PROJECT_DEPTH = 4  # folder levels searched for projects


def robot_subdirs(d):
    try:
        return sorted(e for e in d.iterdir() if e.is_dir() and not e.is_symlink() and not e.name.startswith(".")
                      and e.name.lower() not in ROBOT_SKIP_DIRS and FOLDER_RE.fullmatch(e.name))
    except OSError:
        return []


def robot_projects(root):
    """Every Robot Framework project in the data folder. A project is the first folder, going down, that has .robot
    files of its own or looks like a project root (.git, requirements.txt, tests/, resources/...) with .robot files
    below it; a folder holding several such repos gives one project each."""
    root = Path(root).resolve()
    out = []

    def visit(d, depth):
        try:
            names = {e.name.lower() for e in d.iterdir()}
        except OSError:
            return
        own = any(n.endswith(".robot") for n in names)
        # markers (.git, tests/, requirements.txt) make a folder a project, but never the data folder itself:
        # that would swallow every project below it
        if own or (depth and names & PROJECT_MARKERS and any(p.suffix == ".robot" for p in robot_walk(d))):
            rel = d.relative_to(root).as_posix()
            out.append({"id": rel if rel != "." else ".", "name": d.name if rel != "." else (d.name or "Data folder"),
                        "path": rel})
            return
        if depth < PROJECT_DEPTH:
            for sub in robot_subdirs(d):
                visit(sub, depth + 1)

    visit(root, 0)
    for lid, path in robot_links(root).items():
        out.append({"id": lid, "name": Path(path).name, "path": path, "linked": True, "missing": not Path(path).is_dir()})
    return out


LINK_ID_RE = re.compile(r"^link-[0-9a-f]{12}$")


def links_file(root, create=False):
    return (private_dir(root) if create else Path(root) / ".apiman") / "links.json"


def robot_links(root):
    """Project folders linked from anywhere on this computer: {id: absolute path}."""
    try:
        paths = json.loads(links_file(root).read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return {"link-" + hashlib.sha256(x.encode()).hexdigest()[:12]: x for x in paths if isinstance(x, str)}


def robot_has_tests(d):
    return any(p.suffix == ".robot" for p in robot_walk(d))


def robot_link(root, path, remove=False):
    """Link (or unlink) a project folder anywhere on this computer. It's run where it is: nothing is copied."""
    links = robot_links(root)
    if remove:
        if path not in links:
            raise FileNotFoundError(path)
        del links[path]
    else:
        d = Path(os.path.expanduser(str(path or "").strip())).resolve()
        if not d.is_dir():
            raise ValueError(f"No folder at {d}.")
        if not robot_has_tests(d):
            raise ValueError(f"No Robot Framework tests (.robot files) in {d}.")
        if d == Path(root).resolve() or Path(root).resolve() in d.parents:
            raise ValueError("That folder is already in your data folder: it's listed without linking.")
        links["link-" + hashlib.sha256(str(d).encode()).hexdigest()[:12]] = str(d)
    f = links_file(root, create=True)
    f.write_text(json.dumps(sorted(set(links.values()))), "utf-8")
    os.chmod(f, 0o600)
    return {"ok": True}


def robot_project_dir(root, pid):
    root = Path(root).resolve()
    if pid == ".":
        return root
    if LINK_ID_RE.fullmatch(pid or ""):
        link = robot_links(root).get(pid)
        if not link or not Path(link).is_dir():
            raise FileNotFoundError(pid)
        return Path(link).resolve()
    segs = (pid or "").split("/")
    if len(segs) > PROJECT_DEPTH or not all(FOLDER_RE.fullmatch(x) for x in segs):
        raise ValueError("Invalid project")
    p = (root / pid).resolve()
    if root not in p.parents or not p.is_dir():
        raise FileNotFoundError(pid)
    return p


MAX_ZIP = 36 * 1024 * 1024            # the zip itself: it travels as base64 in JSON (+1/3), under MAX_REQUEST
MAX_ZIP_UNPACKED = 300 * 1024 * 1024  # what it may unpack to
MAX_ZIP_FILES = 10000


def robot_import_zip(root, name, data):
    """Unpack an uploaded project zip into the data folder, safely: no absolute paths, no "..", no links, bounded
    size and file count. One folder at the top of the zip becomes the project folder."""
    if len(data) > MAX_ZIP:
        raise ValueError("That zip is too large (limit 36 MB).")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("That file isn't a zip.")
    members = [m for m in z.infolist() if not m.filename.startswith("__MACOSX/") and not m.filename.endswith(".DS_Store")]
    # a zipped repo's .git never comes along: its hooks and config would run on this computer at the next git command
    members = [m for m in members if ".git" not in [p.lower() for p in m.filename.replace("\\", "/").split("/")]]
    if len(members) > MAX_ZIP_FILES or sum(m.file_size for m in members) > MAX_ZIP_UNPACKED:
        raise ValueError("That zip unpacks to too much (limit 300 MB, 10,000 files).")
    for m in members:
        parts = m.filename.replace("\\", "/").split("/")
        if m.filename.startswith(("/", "\\")) or ".." in parts or ":" in parts[0] or (m.external_attr >> 16) & 0o170000 == 0o120000:
            raise ValueError(f"Refused: {m.filename} would land outside the project (or is a link).")
    tops = {m.filename.split("/")[0] for m in members}
    strip = len(tops) == 1 and all("/" in m.filename for m in members)
    base = re.sub(r"[^\w.-]+", "-", (next(iter(tops)) if strip else Path(str(name or "project")).stem)).strip("-._")[:60]
    base = base if FOLDER_RE.fullmatch(base or "") else "project"
    root = Path(root).resolve()
    if any(x["id"] == "." for x in robot_projects(root)):
        raise ValueError("Your data folder is itself a Robot project, so an imported one wouldn't be listed apart. "
                         "Link the project folder instead.")
    dest, n = root / base, 2
    while dest.exists():
        dest, n = root / f"{base}-{n}", n + 1
    dest.mkdir()
    try:
        for m in members:
            rel = m.filename.split("/", 1)[1] if strip else m.filename
            if not rel:
                continue
            target = (dest / rel).resolve()
            if target == dest:
                continue  # "proj/./"
            if dest not in target.parents:
                raise ValueError(f"Refused: {m.filename} would land outside the project.")
            if m.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(m) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
        if not robot_has_tests(dest):
            raise ValueError("That zip has no Robot Framework tests (.robot files).")
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)  # only the folder this import just created
        raise
    return {"id": dest.relative_to(root).as_posix(), "name": dest.name}


def robot_inside(project, rel):
    """A path given by the page, resolved strictly inside the project."""
    p = (project / rel).resolve()
    if project != p and project not in p.parents:
        raise ValueError("Path outside the project")
    return p


SECTION_RE = re.compile(r"^\*+\s*(settings?|variables?|test cases?|tasks?|keywords?|comments?)\b", re.I)
VAR_USE_RE = re.compile(r"[$@&%]\{([^{}]+)\}")
CELL_SPLIT = re.compile(r" {2,}|\t| \| ")


def robot_var_name(inner):
    """The variable an ${...} refers to: ${user.name} and ${row}[id] are ${user} and ${row}; None for ${1}, ${{expr}}."""
    if re.fullmatch(r"[\d.eE+-]+|0[xob]\w+|\{.*", inner):
        return None
    return re.split(r"[.\[+\-*/=!<>()]", inner.strip(), maxsplit=1)[0].strip() or None


def robot_parse(text):
    """Suites, tests, tags and variables from Robot source: a light parser, enough to list and suggest.
    Returns (tests, used, defined, env_vars): `used` are variables read somewhere without being set in that same
    test or keyword (arguments, assignments and FOR variables only count in their own block); `defined` are set for
    everyone (Variables section, Set Suite/Global Variable).
    ponytail: regex, not robot.api.get_model (needs Robot in ApiMan's own Python); swap in if it misjudges."""
    tests, used, defined, envs, suite_tags = [], {}, set(), set(), []
    section, current = None, None
    block_uses, block_locals = [], set()

    def flush():
        for norm, name in block_uses:
            if norm not in block_locals:
                used.setdefault(norm, name)
        block_uses.clear()
        block_locals.clear()

    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = SECTION_RE.match(line)
        if m:
            flush()
            section = m.group(1).lower().rstrip("s").replace("test case", "test").replace("task", "test")
            current = None
            continue
        cells = [c for c in CELL_SPLIT.split(line.strip()) if c]
        if section == "comment" or not cells:
            continue
        first = cells[0]
        low = [robot_norm(c) for c in cells]
        uses = [(mm.group(0)[0], mm.group(1)) for c in cells for mm in VAR_USE_RE.finditer(c)]
        if section == "setting" and low[0] in ("testtags", "forcetags", "defaulttags", "tasktags"):
            suite_tags += cells[1:]
        if section == "variable":
            m = re.match(r"^[$@&]\{([^{}]+)\}", first)
            if m:
                defined.add(robot_norm(m.group(1)))
                uses = [u for u in uses if u[1] != m.group(1)]
        if section in ("test", "keyword") and not raw[:1].isspace():
            flush()  # a new test or keyword starts
            if section == "test":
                current = {"name": first, "tags": [], "line": n}
                tests.append(current)
            else:  # embedded arguments in a keyword name are its arguments
                block_locals.update(robot_norm(v) for v in VAR_USE_RE.findall(first))
            continue
        if current is not None and low[0] == "[tags]":
            current["tags"] += cells[1:]
        if low[0] == "[arguments]":
            block_locals.update(robot_norm(v.split("=")[0]) for c in cells[1:] for v in VAR_USE_RE.findall(c.split("=")[0] + "}" if "=" in c else c))
        elif low[0] in ("for", "var"):
            block_locals.update(robot_norm(v) for v in VAR_USE_RE.findall(cells[1] if len(cells) > 1 else ""))
        elif low[0] in ("setsuitevariable", "setglobalvariable", "settestvariable", "settaskvariable") and len(cells) > 1:
            target = re.sub(r"^\\", "", cells[1])
            for v in VAR_USE_RE.findall(target):
                defined.add(robot_norm(v))
            uses = uses[1:] if uses else uses
        for i, c in enumerate(cells):  # ${x}=  or  ${x}  =   assignments
            m = re.match(r"^[$@&]\{([^{}]+)\}\s*=?$", c)
            if m and (c.endswith("=") or cells[i + 1:i + 2] == ["="]):
                block_locals.add(robot_norm(m.group(1)))
        for sigil, inner in uses:
            name = robot_var_name(inner)
            if not name:
                continue
            if sigil == "%":
                envs.add(name)
            else:
                block_uses.append((robot_norm(name), name))
    flush()
    for t in tests:
        t["tags"] = sorted(set(t["tags"] + suite_tags), key=str.lower)
    return tests, used, defined, envs


def robot_varfile_names(path):
    """Variable names defined by a variable file (.py NAME = ..., .yaml/.json top-level keys)."""
    try:
        text = path.read_text("utf-8", errors="replace")
    except OSError:
        return set()
    if path.suffix == ".json":
        try:
            data = json.loads(text)
            return {robot_norm(k) for k in data} if isinstance(data, dict) else set()
        except ValueError:
            return set()
    pat = r"^([A-Za-z_]\w*)\s*=" if path.suffix == ".py" else r"^([A-Za-z_][\w ]*)\s*:"
    return {robot_norm(re.sub(r"^(LIST|DICT)__", "", m)) for m in re.findall(pat, text, re.M)}


HTTP_KEYWORDS = {f"{m}{suffix}": m.upper() for m in ("get", "post", "put", "patch", "delete", "head", "options")
                 for suffix in ("", "onsession", "request")}  # RequestsLibrary: GET, GET On Session; others: Get Request
HTTP_CELL = re.compile(r"^(?:https?://[^\s/]+)?(/[^\s|]*)$|^https?://[^\s/]+$")


def robot_http_calls(text):
    """(method, path, host) of every HTTP call written in Robot source: "GET On Session  api  /users/${id}"."""
    out = []
    for raw in text.splitlines():
        cells = [c for c in CELL_SPLIT.split(raw.strip()) if c]
        # skip "${resp}=" assignment cells, then the keyword
        while cells and re.match(r"^[$@&]\{[^{}]+\}\s*=?$", cells[0]) or cells[:1] == ["="]:
            cells = cells[1:]
        if not cells:
            continue
        method = HTTP_KEYWORDS.get(robot_norm(cells[0].split(".")[-1]))  # RequestsLibrary.GET On Session too
        if not method:
            continue
        for c in cells[1:4]:  # session alias, then the URL or path
            c = re.sub(r"^(?:url|uri|path)\s*=\s*", "", c, flags=re.I)  # url=/x (named argument)
            c = re.sub(r"^[$]\{[^{}]+\}(?=/)", "", c)  # ${BASE_URL}/api/info: the host is a variable
            m = HTTP_CELL.match(c)
            if m:
                host = re.match(r"^https?://([^\s/]+)", c)
                out.append((method, m.group(1) or "/", host.group(1).rpartition("@")[2].lower() if host else ""))  # never user:password@
                break
    return out


def robot_project(root, pid):
    project = robot_project_dir(root, pid)
    calls = set()
    suites, data, used, defined, envs, uses, varfiles = [], [], {}, set(), set(), {}, []
    for p in robot_walk(project):
        rel = p.relative_to(project).as_posix()
        ext = p.suffix.lower()
        if ext in (".robot", ".resource"):
            try:
                text = p.read_text("utf-8", errors="replace")
            except OSError:
                continue
            tests, u, d, e = robot_parse(text)
            calls.update(robot_http_calls(text))
            for k, name in u.items():
                used.setdefault(k, name)
                uses.setdefault(k, []).append(rel)
            defined |= d
            envs |= e
            for m in re.finditer(r"^Variables\s{2,}(\S+(?: \S+)*)", text, re.M):
                vf = (p.parent / m.group(1).replace("${CURDIR}", ".")).resolve()
                if vf.is_file():
                    defined |= robot_varfile_names(vf)
            if ext == ".robot" and tests:
                suites.append({"path": rel, "name": p.stem.replace("_", " "), "tests": tests})
        elif ext in DATA_EXTS and not p.name.lower().startswith("requirements"):
            try:
                data.append({"path": rel, "size": p.stat().st_size})
            except OSError:
                pass
        if ext in (".py", ".yaml", ".yml", ".json") and set(p.relative_to(project).parts[:-1]) & VARFILE_DIRS:
            names = robot_varfile_names(p)
            if names:  # a variable file of the project's own (env/qa.yaml, config/prod.py): offered as an environment
                defined |= names
                varfiles.append(rel)
    keys = sorted((name for k, name in used.items() if k not in defined and k not in ROBOT_BUILTIN_VARS),
                  key=str.lower)
    for run in [r for r in robot_runs(root, pid, limit=20) if r.get("kind") != "collection"][:5]:  # calls its Robot runs made (a collection run's own calls don't count)
        if "calls" not in run and run.get("status") != "running":  # a run from before calls were kept: work them out once
            run["calls"] = run_calls(robot_events(runs_dir(root) / run["id"]))
            write_meta(runs_dir(root) / run["id"], run)
        calls.update(tuple(c) for c in run.get("calls") or [])
    return {
        "id": pid, "name": project.name, "path": str(project), "suites": suites, "data": data,
        "keys": [{"name": k, "files": sorted(set(uses[robot_norm(k)]))[:5]} for k in keys],
        "envVars": sorted(envs, key=str.lower), "varfiles": varfiles, "python": robot_python(project, root, probe=False),
        "endpoints": [{"method": m, "path": pth, "host": h} for m, pth, h in sorted(calls)][:2000],
    }


def robot_python(project, root, probe=True):
    """The interpreter that runs a project's tests: its own virtualenv first, then ApiMan's, then the system's.
    {"path", "version"} or {"error"}. probe=False (listing a project) runs nothing: a project's own Python is
    project code, so it only runs once you click Run; until then the first interpreter found is named."""
    bins = ("Scripts/python.exe",) if os.name == "nt" else ("bin/python",)
    cands = [os.environ.get("APIMAN_ROBOT_PYTHON")]
    root = Path(root).resolve()
    inside = root in project.parents  # a data-folder project may share a venv with its folder; never above the data folder
    # a linked one: its own venv, the data folder's or ApiMan's only (the desktop app keeps Robot in <data>/.venv-robot)
    bases = [project] + ([project.parent] if inside else []) + [root, HERE]
    for base in bases:
        for venv in (".venv", "venv", ".venv-robot"):
            cands += [str(base / venv / b) for b in bins]
    cands += [shutil.which("python3"), shutil.which("python"), None if getattr(sys, "frozen", False) else sys.executable]
    found = list(dict.fromkeys(x for x in cands if x and Path(x).is_file()))
    if not probe:
        return {"path": found[0], "version": None} if found else {"error": "No Python found to run Robot Framework."}
    for c in found:
        try:
            v = subprocess.run([c, "-c", "import robot; print(robot.__version__)"], capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            continue
        if v.returncode == 0:
            return {"path": c, "version": v.stdout.strip()}
    win = os.name == "nt"
    pip = r".venv\Scripts\pip" if win else ".venv/bin/pip"
    rfb = r".venv\Scripts\rfbrowser" if win else ".venv/bin/rfbrowser"
    reqs = next((r for r in ("requirements.txt", "requirements-dev.txt") if (project / r).is_file()), None)
    install = f"-r {reqs}" if reqs else "robotframework robotframework-browser robotframework-requests"
    return {"error": f"Robot Framework isn't installed for this project. In {project}, run: {'py' if win else 'python3'} -m venv .venv && "
                     f"{pip} install {install}" + (f" && {rfb} init" if not reqs or "browser" in
                     (project / reqs).read_text("utf-8", "replace").lower() else "") + " (or set APIMAN_ROBOT_PYTHON)."}


def robot_dashboard(root):
    """One row per project for the Automation dashboard: tests, suites, keys and its recent runs."""
    runs = robot_runs(root, limit=400)
    out = []
    for proj in robot_projects(root):
        row = dict(proj)
        try:
            d = robot_project(root, proj["id"])
            row.update(tests=sum(len(x["tests"]) for x in d["suites"]), suites=len(d["suites"]),
                       keys=[k["name"] for k in d["keys"]], tags=sorted({t for x in d["suites"] for y in x["tests"] for t in y["tags"]}, key=str.lower),
                       endpoints=d["endpoints"])
        except (OSError, ValueError) as e:
            row["error"] = str(e)
        row["runs"] = [{k: r.get(k) for k in ("id", "status", "passed", "failed", "skipped", "started", "ended", "env", "http")}
                       for r in runs if r.get("project") == proj["id"]][:30]
        out.append(row)
    return out


def robot_data_file(root, pid, rel, text=None):
    """Read (or, with text, save) one test-data file of a project."""
    project = robot_project_dir(root, pid)
    p = robot_inside(project, rel)
    if p.suffix.lower() not in DATA_EXTS or p.suffix.lower() in (".xlsx", ".xls") or not p.is_file():
        raise ValueError("Only text test-data files (JSON, CSV, YAML, XML, TXT) open here.")
    if p.stat().st_size > MAX_DATA_FILE or (text is not None and len(text.encode()) > MAX_DATA_FILE):
        raise ValueError("This file is too large to open here (limit 2 MB).")
    if text is None:
        return {"path": rel, "text": p.read_text("utf-8", errors="replace")}
    fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, p.stat().st_mode & 0o777)
    os.replace(tmp, p)
    return {"ok": True}
