"""Collections, environments and workspace state in the data folder: discovery by content, safe ids and paths,
atomic owner-only writes, and <data>/.apiman, ApiMan's private folder. Collections and environments are JSON files
or, in the git layout, Postman v3 folders and YAML files read and written through postman_v3."""
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path

from . import postman_v3 as v3

# Names as people really write them ("Orders (v2).json", "Café API.json"): Unicode letters and digits, spaces and
# common punctuation. Never a path separator, a leading dot or "..", so a segment can't climb out or hide.
NAME_CHARS = r"[\w\u0300-\u036f .()+,&@'!#\[\]~-]"  # + combining marks: macOS stores "é" as e + ´
ID_RE = re.compile(rf"^[^\W_]{NAME_CHARS}{{0,120}}\.json$")
FOLDER_RE = re.compile(rf"^[^\W_]{NAME_CHARS}{{0,120}}$")  # one folder level of an id: no "..", never hidden
MAX_DEPTH = 8                     # folder levels searched below the data folder
MAX_SCAN_FILES = 5000             # .json files looked at per listing
MAX_SCAN_FILE = 20 * 1024 * 1024  # larger files are never read while listing
MAX_STATE = 5 * 1024 * 1024       # workspace state (<data>/.apiman/state.json)
STATE_KEYS = ("settings", "activeEnv", "open", "history", "tabs", "diffIgnore", "layout", "codeLang", "sizeUnit")
SCHEMA_V21 = "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"
# The git layout (backend/postman_v3.py): environments and globals as YAML files, and the request files that mark a
# collection folder.
ENV_YAML_RE = re.compile(rf"^[^\W_]{NAME_CHARS}{{0,120}}\.environment\.ya?ml$")
GLOBALS_YAML_RE = re.compile(r"^workspace\.globals\.ya?ml$")
REQUEST_YAML_RE = re.compile(r"^.+\.request\.ya?ml$", re.I)
Conflict = v3.ConflictError  # a v3 save found a file changed on disk since it was read: the API answers 409


def validate_collection(data):
    if not (isinstance(data, dict) and isinstance(data.get("info"), dict)
            and isinstance(data["info"].get("name"), str) and isinstance(data.get("item"), list)):
        raise ValueError("Not a Postman v2 collection (needs info.name and item[]). "
                         "In Postman: Export -> Collection v2.1.")


def validate_environment(data):
    if not (isinstance(data, dict) and isinstance(data.get("name"), str) and isinstance(data.get("values"), list)):
        raise ValueError("Not a Postman environment (needs name and values[]).")


def classify(data):
    """What a JSON document is, by content (Postman exports keep working whatever their file name)."""
    if isinstance(data, dict):
        if isinstance(data.get("info"), dict) and isinstance(data.get("item"), list):
            return "collections"
        if isinstance(data.get("values"), list) and "item" not in data:
            return "environments"
    return None


def doc_name(kind, data, path):
    name = data["info"].get("name") if kind == "collections" else data.get("name")
    return name if isinstance(name, str) and name.strip() else Path(path).stem


def is_v3_name(name):
    """A store file/folder name (the last part of an id) in the git layout: "Orders/", "Staging.environment.yaml"."""
    return name.endswith("/") or name.lower().endswith((".yaml", ".yml"))


def strip_private(o):
    """A copy without postman_v3's private entries (`_v3`), at any depth."""
    if isinstance(o, dict):
        return {k: strip_private(v) for k, v in o.items() if k != v3.PRIVATE}
    if isinstance(o, list):
        return [strip_private(v) for v in o]
    return o


def _walk_items(items, fn, depth=0):
    for it in items if isinstance(items, list) and depth <= v3.MAX_DEPTH else []:
        if isinstance(it, dict):
            fn(it)
            _walk_items(it.get("item"), fn, depth + 1)


def secret_rows(kind, data):
    rows = data.get("values") if kind == "environments" else data.get("variable")
    return [r for r in rows if isinstance(r, dict) and r.get("type") == "secret"] if isinstance(rows, list) else []


class Discovery:
    """Finds every collection and environment anywhere in the data folder, classified by content.
    Skips hidden folders (.apiman, .git, ...), node_modules, symlinks, anything deeper than MAX_DEPTH folders and
    files over MAX_SCAN_FILE, and stops after MAX_SCAN_FILES .json files. Results are cached by (path, mtime, size).

    The git layout (postman_v3) is found by the same walk: a folder is a v3 collection when it has a
    .resources/definition.yaml or request files of its own, or sits in Postman's postman/collections/ (the walk is
    top-down, so the shallowest such folder is the collection and its subfolders are never searched); files named
    *.environment.yaml and workspace.globals.yaml are environments. A v3 folder is cached by its fingerprint."""

    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self._cache = {}  # absolute path -> (mtime_ns, size, kind, name, error)
        self._lock = threading.Lock()

    def info(self, path, st=None):
        """(kind, name, error) of one file; kind is None when it's neither a collection nor an environment. error is
        None, except for a YAML environment that can't be read: still an environment, with the reason."""
        try:
            st = st or os.stat(path, follow_symlinks=False)
        except OSError:
            return None, None, None
        key = str(path)
        with self._lock:
            hit = self._cache.get(key)
        if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            return hit[2:]
        kind = name = error = None
        fname = Path(path).name
        if ENV_YAML_RE.fullmatch(fname) or GLOBALS_YAML_RE.fullmatch(fname):
            kind = "environments"
            try:
                env = v3.read_globals(path) if GLOBALS_YAML_RE.fullmatch(fname) else v3.read_environment(path)
                name = doc_name(kind, env, path)
            except (OSError, ValueError) as e:
                name, error = fname, str(e).replace(str(path), fname)
        elif st.st_size <= MAX_SCAN_FILE:
            try:
                data = json.loads(Path(path).read_bytes().decode("utf-8-sig"))
                kind = classify(data)
                name = kind and doc_name(kind, data, path)
            except (OSError, ValueError):
                pass
        with self._lock:
            self._cache[key] = (st.st_mtime_ns, st.st_size, kind, name, error)
        return kind, name, error

    def v3_info(self, path):
        """(name, error) of a v3 collection folder; read again only when one of its files changed."""
        key = str(path)
        try:
            fp = v3.fingerprint(path)
        except (OSError, ValueError) as e:
            return Path(path).name, str(e)
        with self._lock:
            hit = self._cache.get(key)
        if hit and hit[0] == fp:
            return hit[3], hit[4]
        try:
            name, error = v3.read_collection(path)["info"]["name"], None
        except (OSError, ValueError) as e:
            name, error = Path(path).name, str(e)
        with self._lock:
            self._cache[key] = (fp, None, "collections", name, error)
        return name, error

    @staticmethod
    def is_v3_dir(path, segs, entries):
        """Whether the folder at `path` (reached by `segs`, holding `entries`) is a v3 collection's top folder."""
        for e in entries:
            if e.is_symlink():
                continue
            if e.name == ".resources" and e.is_dir(follow_symlinks=False):
                if any(os.path.isfile(os.path.join(e.path, n)) and not os.path.islink(os.path.join(e.path, n))
                       for n in ("definition.yaml", "definition.yml")):
                    return True
            elif REQUEST_YAML_RE.match(e.name) and e.is_file(follow_symlinks=False):
                return True
        return len(segs) >= 2 and segs[-2].lower() == "collections" and v3.is_collection_dir(str(path))

    def scan(self):
        """[(folder segments, file name, kind, name, error)] for every collection and environment in the data folder.
        A v3 collection's "file name" is its folder name + "/"; error is None unless the document can't be read."""
        found, seen, count = [], set(), 0
        level = [()]  # breadth-first: when the file limit is reached, what's nearer the top is listed
        while level and count < MAX_SCAN_FILES:
            nxt = []
            for segs in level:
                d = self.root.joinpath(*segs)
                try:
                    with os.scandir(d) as it:
                        entries = sorted(it, key=lambda e: e.name)
                except OSError:
                    continue
                if segs and self.is_v3_dir(d, segs, entries):
                    seen.add(str(d))
                    count += 1
                    found.append((segs[:-1], segs[-1] + "/", "collections", *self.v3_info(d)))
                    continue  # its files belong to it: nothing inside is listed on its own
                for e in entries:
                    try:
                        if e.is_symlink():
                            continue  # never followed: a link could lead out of the data folder
                        if e.is_dir(follow_symlinks=False):
                            # hidden folders (.apiman, .git) and names no id can address are skipped
                            if len(segs) < MAX_DEPTH and FOLDER_RE.fullmatch(e.name) and e.name != "node_modules":
                                nxt.append((*segs, e.name))
                            continue
                        low = e.name.lower()
                        if not (low.endswith((".json", ".yaml", ".yml")) and e.is_file(follow_symlinks=False)):
                            continue
                        yaml_env = ENV_YAML_RE.fullmatch(e.name) or GLOBALS_YAML_RE.fullmatch(e.name)
                        if not low.endswith(".json") and not yaml_env:
                            continue
                        if count >= MAX_SCAN_FILES:
                            break
                        count += 1
                        if not (yaml_env or ID_RE.fullmatch(e.name)):
                            continue  # a file name no id can address
                        seen.add(e.path)
                        kind, name, error = self.info(e.path, e.stat(follow_symlinks=False))
                        if kind:
                            found.append((segs, e.name, kind, name, error))
                    except OSError:
                        continue
            level = nxt
        with self._lock:  # forget files that are gone
            for k in [k for k in self._cache if k not in seen]:
                del self._cache[k]
        return found


class PrivateMap:
    """One JSON object of {key: {...}} in <data>/.apiman/<name>: owner-only, never in git (.apiman ignores itself)."""

    _lock = threading.RLock()

    def __init__(self, root, name):
        self.root = Path(root)
        self.file = self.root / ".apiman" / name

    def load(self):
        try:
            data = json.loads(self.file.read_text("utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def get(self, key):
        v = self.load().get(key)
        return v if isinstance(v, dict) else {}

    def set(self, key, value):
        """value: a dict, or None/{} to forget the key."""
        with self._lock:
            data = self.load()
            if value:
                data[key] = value
            elif key in data:
                del data[key]
            else:
                return
            write_private(self.root, self.file.name, data)


class Store:
    """Collections or environments: one document = one JSON file anywhere in the data folder, or (the git layout,
    backend/postman_v3.py) a v3 collection folder or a *.environment.yaml file.

    Ids are POSIX paths relative to the data folder ("Orders.json", "payments/v2/Orders.json"). For environments,
    an id without "/" means environments/<id> (so existing ids keep working); any other is relative to the data
    folder, written "./Local.json" for a file at the top. A v3 collection's id is its folder's path with a trailing
    "/" ("postman/collections/Orders/"): a file id always ends in ".json", so the two can't collide or be confused.
    A v3 environment's id is its file's path ("postman/environments/Staging.environment.yaml"), and "globals.json"
    means the workspace's postman/globals/workspace.globals.yaml when there is no environments/globals.json.

    The git layout keeps two things out of the files, in <data>/.apiman (owner-only, never in git): secret values
    (secrets.json: v3 never writes the value of a variable of type secret; it's merged back on read, so it keeps
    working here and is simply absent for a teammate) and item ids the files don't carry (v3-ids.json: a request
    created or moved in ApiMan keeps the id its tabs know). postman_v3's private `_v3` data never leaves the
    server: every save re-reads the folder and gives each object the file it came from, matched by id (see put)."""

    def __init__(self, discovery, kind, validate, default_dir=()):
        self.disc = discovery
        self.data = discovery.root
        self.kind = kind
        self.validate = validate
        self.default_dir = tuple(default_dir)
        self.root = self.data.joinpath(*self.default_dir)  # where new documents go when no folder is given
        self.secrets = PrivateMap(self.data, "secrets.json")
        self.aliases = PrivateMap(self.data, "v3-ids.json")

    # ---- ids <-> paths ----
    @staticmethod
    def folder_segments(folder):
        """Validated folder segments: "a/b" -> ("a", "b"); "" or None -> ()."""
        if folder is None or folder == "":
            return ()
        if not isinstance(folder, str):
            raise ValueError("Invalid folder")
        segs = tuple(folder.strip("/").split("/"))
        if len(segs) > MAX_DEPTH or not all(FOLDER_RE.fullmatch(s) for s in segs):
            raise ValueError("Invalid folder: use letters, digits, spaces, '.', '_' or '-', "
                             f"not starting with '.', at most {MAX_DEPTH} levels")
        return segs

    def segments(self, doc_id):
        """(folder segments, file name) of an id, validated segment by segment. A v3 collection's name ends in "/"."""
        if not isinstance(doc_id, str):
            raise ValueError("Invalid id")
        if self.kind == "collections" and doc_id.endswith("/"):
            *folder, name = doc_id[:-1].split("/")
            if not FOLDER_RE.fullmatch(name) or len(folder) >= MAX_DEPTH or not all(FOLDER_RE.fullmatch(s) for s in folder):
                raise ValueError("Invalid id")
            return tuple(folder), name + "/"
        if self.kind == "environments":
            if "/" not in doc_id:
                doc_id = "/".join((*self.default_dir, doc_id))
            elif doc_id.startswith("./"):
                doc_id = doc_id[2:]
        *folder, name = doc_id.split("/")
        yaml_env = self.kind == "environments" and (ENV_YAML_RE.fullmatch(name) or GLOBALS_YAML_RE.fullmatch(name))
        if not (ID_RE.fullmatch(name) or yaml_env):  # fullmatch: "$" would also accept a trailing newline
            raise ValueError("Invalid id")
        if len(folder) > MAX_DEPTH or not all(FOLDER_RE.fullmatch(s) for s in folder):  # no "", ".", "..", hidden
            raise ValueError("Invalid id")
        return tuple(folder), name

    def id_of(self, segs, name):
        if self.kind == "environments":
            if segs == self.default_dir:
                return name
            if not segs:
                return "./" + name
        return "/".join((*segs, name))

    def canonical(self, doc_id):
        """The id as list() shows it ("environments/Staging.json" -> "Staging.json")."""
        return self.id_of(*self.segments(doc_id))

    @staticmethod
    def _check_clash(parent, name):
        # macOS/Windows file systems ignore case: "foo.json" must not silently alias "Foo.json"
        try:
            names = os.listdir(parent)
        except (FileNotFoundError, NotADirectoryError):
            return
        clash = next((n for n in names if n.lower() == name.lower() and n != name), None)
        if clash:
            raise ValueError(f"Invalid id: {clash} already exists")

    def _safe_dir(self, segs, create=False):
        """The folder for these segments: inside the data folder and reached without any symlink."""
        d = self.data
        for s in segs:
            self._check_clash(d, s)
            d = d / s
            if create and not d.exists() and not d.is_symlink():
                d.mkdir(exist_ok=True)
        real = d.resolve()
        if real != d or not real.is_relative_to(self.data):  # no symlinked folder, no escape
            raise ValueError("Invalid id")
        if d.exists() and not d.is_dir():
            raise ValueError("Invalid id: a file is in the way of that folder")
        return d

    def path(self, doc_id):
        doc_id = self._globals(doc_id)
        segs, name = self.segments(doc_id)
        parent = self._safe_dir(segs)
        name = name.rstrip("/")
        p = (parent / name).resolve()
        if p.parent != parent or (parent / name).is_symlink():  # a symlink may not point anywhere else
            raise ValueError("Invalid id")
        self._check_clash(parent, name)
        return p

    GLOBALS_V3 = (("postman", "globals"), ("globals",))

    def _globals(self, doc_id):
        """"globals.json" is the workspace's v3 globals file when there is no environments/globals.json."""
        if self.kind != "environments" or doc_id != "globals.json" or (self.root / "globals.json").exists():
            return doc_id
        for segs in self.GLOBALS_V3:
            for ext in ("yaml", "yml"):
                p = self.data.joinpath(*segs, f"workspace.globals.{ext}")
                if p.is_file() and not p.is_symlink():
                    return "/".join((*segs, p.name))
        return doc_id

    def is_v3(self, doc_id):
        return is_v3_name(self.segments(self._globals(doc_id))[1])

    def _own(self, doc_id):
        """The path of an existing document of this kind. Other JSON in the data folder is never read or changed."""
        p = self.path(doc_id)
        if self.kind == "collections" and self.is_v3(doc_id):
            if not (p.is_dir() and v3.is_collection_dir(str(p))):
                raise FileNotFoundError(doc_id)
            return p
        if not p.is_file() or self.disc.info(p)[0] != self.kind:
            raise FileNotFoundError(doc_id)
        return p

    def _key(self, doc_id):
        return f"{self.kind}:{self.canonical(self._globals(doc_id))}"

    # ---- documents ----
    def list(self):
        out = []
        aliased = self._globals("globals.json")
        for segs, fname, kind, name, error in self.disc.scan():
            if kind == self.kind:
                doc_id = self.id_of(segs, fname)
                top = self.kind == "environments" and segs == self.default_dir
                entry = {"id": doc_id, "name": name, "folder": "" if top else "/".join(segs)}
                if aliased != "globals.json" and self.canonical(aliased) == doc_id:
                    entry.update(id="globals.json", folder="")
                if error:
                    entry["error"] = error
                out.append(entry)
        out.sort(key=lambda d: (d["folder"].lower(), d["name"].lower(), d["id"].lower()))
        return out

    def get(self, doc_id):
        return self.get_with_version(doc_id)[0]

    def exists(self, doc_id):
        try:
            self._own(doc_id)
            return True
        except FileNotFoundError:
            return False

    def version(self, doc_id):
        p = self._own(doc_id)
        if p.is_dir():
            return v3.fingerprint(p)  # sizes and times of its files: cheap, and changes when any file does
        # a content hash, not mtime: coarse timestamps (network shares, FAT) can't hide a change
        return hashlib.sha256(p.read_bytes()).hexdigest()[:32]

    def get_with_version(self, doc_id):
        p = self._own(doc_id)
        if not self.is_v3(doc_id):
            raw = p.read_bytes()  # one read: the content and its version always match
            data = json.loads(raw.decode("utf-8-sig"))
            if self.secrets.get(self._key(doc_id)):
                self._merge_secrets(doc_id, data)
            return data, hashlib.sha256(raw).hexdigest()[:32]
        for _ in range(3):  # a version taken before and after the read: they match, or it's read again
            before = self.version(doc_id)
            data = self._read_v3(doc_id, p)
            if self.version(doc_id) == before:
                break
        data = strip_private(data)
        self._merge_secrets(doc_id, data)
        return data, before

    def _read_v3(self, doc_id, p):
        """The v2.1 view of a v3 document, with postman_v3's private data and the ids kept in .apiman."""
        try:
            if p.is_dir():
                data = v3.read_collection(p)
            else:
                data = (v3.read_globals if GLOBALS_YAML_RE.fullmatch(p.name) else v3.read_environment)(p)
        except v3.FormatError as e:
            raise ValueError(f"{self.canonical(self._globals(doc_id))}: {str(e).replace(str(p) + os.sep, '').replace(str(p), p.name)}") from None
        if p.is_dir():
            ids = self.aliases.get(self._key(doc_id))
            _walk_items(data.get("item"), lambda it: it.update(id=ids.get(it[v3.PRIVATE]["path"], it.get("id"))))
        return data

    def _merge_secrets(self, doc_id, data):
        """Secret values kept in .apiman fill in the empty values the file has for them."""
        saved = self.secrets.get(self._key(doc_id))
        for r in secret_rows(self.kind, data):
            if r.get("value") in ("", None) and isinstance(saved.get(str(r.get("key"))), str):
                r["value"] = saved[str(r.get("key"))]

    def _keep_secrets(self, doc_id, data, always):
        """Moves secret values out of a document before it's written: into .apiman (owner-only, never in git).
        `always` for v3 documents; a JSON document only once it has some there (it came from the git layout)."""
        key = self._key(doc_id)
        if not always and not self.secrets.get(key):
            return data
        data = json.loads(json.dumps(data))
        kept = {}
        for r in secret_rows(self.kind, data):
            if isinstance(r.get("value"), str) and r["value"] != "":
                kept[str(r.get("key"))] = r["value"]
            r["value"] = ""
        self.secrets.set(key, kept or None)
        return data

    def put(self, doc_id, data):
        """Writes the document in place: an existing id keeps its folder and file name."""
        self.validate(data)
        data = strip_private(data)  # never stored, and never trusted from a client: the server works it out
        if self.is_v3(doc_id):
            return self._put_v3(doc_id, data)
        p = self.path(doc_id)
        if p.exists() and (not p.is_file() or self.disc.info(p)[0] != self.kind):
            raise ValueError("Invalid id: that file isn't " + ("a collection" if self.kind == "collections" else "an environment"))
        data = self._keep_secrets(doc_id, data, always=False)
        # Atomic write: a crash mid-save never leaves a half-written file.
        fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            # Collections and environments often hold tokens: new files stay owner-only (mkstemp's 0600).
            # An existing file keeps the mode its owner chose (e.g. a shared team folder).
            if p.exists():
                os.chmod(tmp, p.stat().st_mode & 0o777)
            os.replace(tmp, p)
        except BaseException:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            raise

    def _put_v3(self, doc_id, data):
        p = self.path(doc_id)
        if self.kind == "environments":
            if p.exists() and (not p.is_file() or p.is_symlink()):
                raise ValueError("Invalid id: that isn't an environment file")
            data = self._keep_secrets(doc_id, data, always=True)
            (v3.write_globals if GLOBALS_YAML_RE.fullmatch(p.name) else v3.write_environment)(p, data)
            return
        if p.exists() and not (p.is_dir() and v3.is_collection_dir(str(p))) and not (p.is_dir() and not any(p.iterdir())):
            raise ValueError("Invalid id: that folder isn't a collection")
        data = self._keep_secrets(doc_id, data, always=True)
        if p.is_dir() and any(p.iterdir()):
            self._attach_v3(doc_id, p, data)
        else:
            data[v3.PRIVATE] = {}  # a new collection: written with its definition, even with no requests, so it's found
        try:
            v3.write_collection(p, data)
        except v3.ConflictError:
            raise
        except v3.FormatError as e:
            raise ValueError(f"{doc_id}: {str(e).replace(str(p) + os.sep, '')}") from None
        self._remember_ids(doc_id, p, data)

    def _attach_v3(self, doc_id, p, data):
        """Gives each object of an incoming collection the private data postman_v3 needs for a minimal diff: the
        file it came from (matched by id against the folder as it is now) and the manifest of what was read, so a
        file changed in between is a conflict and only files read can be deleted. Objects with an unknown id are
        new; postman_v3 still matches them to an existing file of the same name in the same folder."""
        cur = self._read_v3(doc_id, p)
        priv = lambda o: {k: o[v3.PRIVATE][k] for k in ("path", "name") if k in o[v3.PRIVATE]}
        index = {}
        _walk_items(cur.get("item"), lambda it: index.setdefault(it.get("id"), it))

        def attach(it):
            src = index.pop(it.get("id"), None) if isinstance(it.get("id"), str) else None
            if src is None or isinstance(src.get("item"), list) != isinstance(it.get("item"), list):
                return
            it[v3.PRIVATE] = priv(src)
            pool = [r for r in src.get("response") or [] if isinstance(r, dict)]
            for r in it.get("response") or [] if isinstance(it.get("response"), list) else []:
                hit = next((x for x in pool if isinstance(r, dict) and x.get("name") == r.get("name")), None)
                if hit is not None:
                    pool.remove(hit)
                    r[v3.PRIVATE] = priv(hit)
        _walk_items(data.get("item"), attach)
        data[v3.PRIVATE] = {"path": "", "files": cur[v3.PRIVATE]["files"]}

    def _remember_ids(self, doc_id, p, data):
        """Ids the files don't carry (a request made in ApiMan, one that moved), kept in .apiman by file path."""
        back = v3.read_collection(p)
        ids = {}

        def pair(mine, theirs, depth=0):
            mine = [x for x in mine if isinstance(x, dict)] if isinstance(mine, list) else []
            for a, b in zip(mine, theirs if depth <= v3.MAX_DEPTH else []):
                if (a.get("name") or "Untitled") != b.get("name") or isinstance(a.get("item"), list) != isinstance(b.get("item"), list):
                    continue
                if isinstance(a.get("id"), str) and a["id"] and a["id"] != b.get("id"):
                    ids[b[v3.PRIVATE]["path"]] = a["id"]
                if isinstance(b.get("item"), list):
                    pair(a.get("item"), b["item"], depth + 1)
        pair(data.get("item"), back.get("item"))
        self.aliases.set(self._key(doc_id), ids or None)

    _create_lock = threading.Lock()  # two quick imports with the same name must not pick the same file

    def create(self, data, folder=None, layout=None):
        """layout "v3": a v3 collection folder (in postman/collections/ unless a folder is given) or a
        *.environment.yaml file (postman/environments/); otherwise a JSON file, as always."""
        with self._create_lock:
            return self._create(data, folder, layout)

    def _create(self, data, folder=None, layout=None, here=None):
        """here: folder segments that win over folder and the defaults (a conversion writes next to the original)."""
        self.validate(data)
        name = data["info"]["name"] if self.kind == "collections" else data["name"]
        base = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-._")[:80] or "untitled"
        if layout == "v3":
            default = ("postman", "collections" if self.kind == "collections" else "environments")
            segs = here if here is not None else default if folder in (None, "") else self.folder_segments(folder)
            parent = self._safe_dir(segs, create=True)
            existing = {n.lower() for n in os.listdir(parent)}
            if self.kind == "collections":
                stem = v3.sanitize_name(name, folder=True)
                stem, ext = (stem if FOLDER_RE.fullmatch(stem) else base), "/"
            else:
                stem = v3.sanitize_name(name)
                stem, ext = (stem if ENV_YAML_RE.fullmatch(stem + ".environment.yaml") else base), ".environment.yaml"
            fname, n = stem + ext, 2
            while fname.rstrip("/").lower() in existing:
                fname, n = f"{stem}-{n}{ext}", n + 1
            doc_id = self.id_of(segs, fname)
            self.put(doc_id, data)
            return doc_id
        segs = here if here is not None else self.default_dir if folder in (None, "") else self.folder_segments(folder)
        if base.lower() == "globals":
            base = "globals-env"  # globals.json is the Globals document, never a normal environment
        parent = self._safe_dir(segs, create=True)  # the folder is created if missing
        existing = {n.lower() for n in os.listdir(parent)}  # case-insensitive, like macOS/Windows
        fname, n = f"{base}.json", 2
        while fname.lower() in existing:
            fname, n = f"{base}-{n}.json", n + 1
        doc_id = self.id_of(segs, fname)
        self.put(doc_id, data)
        return doc_id

    def delete(self, doc_id):
        p = self._own(doc_id)
        key = self._key(doc_id)
        if p.is_dir():
            backup(self.data, p, "deleted")  # a whole folder: kept in .apiman/backups, not destroyed
        else:
            p.unlink()
        self.secrets.set(key, None)
        self.aliases.set(key, None)

    def find(self, ref):
        """A document by id or by name (case-insensitive), for `server.py run`. Returns its id or None."""
        try:
            if self.exists(ref):
                return self.canonical(ref)
        except ValueError:
            pass
        low = ref.lower()
        for key in ("id", "name"):
            hits = [d["id"] for d in self.list() if d[key].lower() in (low, low + ".json", low.rstrip("/\\") + "/")]
            if len(hits) > 1:
                raise ValueError(f"{ref!r} matches several documents: {', '.join(hits)}")
            if hits:
                return hits[0]
        return None


def make_stores(root, create=True):
    disc = Discovery(root)
    stores = {
        "collections": Store(disc, "collections", validate_collection),
        "environments": Store(disc, "environments", validate_environment, ("environments",)),
    }
    if create:
        for s in stores.values():
            s.root.mkdir(parents=True, exist_ok=True)
    return stores


MAX_BACKUPS = 30  # newest kept in <data>/.apiman/backups


def backup(root, path, why):
    """Moves a file or folder of the data folder into <data>/.apiman/backups/<time>-<why>-<name> (owner-only, never in
    git), keeps the newest MAX_BACKUPS there, and returns the backup's path."""
    d = private_dir(root) / "backups"
    d.mkdir(mode=0o700, exist_ok=True)
    dest = d / f"{time.strftime('%Y%m%d-%H%M%S')}-{why}-{Path(path).name}"
    n = 2
    while dest.exists():
        dest = d / f"{time.strftime('%Y%m%d-%H%M%S')}-{why}-{n}-{Path(path).name}"
        n += 1
    os.replace(path, dest)  # same disk: a rename, never a half-copied folder
    old = sorted(d.iterdir(), key=lambda x: x.name)[:-MAX_BACKUPS]
    for x in old:
        shutil.rmtree(x, ignore_errors=True) if x.is_dir() and not x.is_symlink() else x.unlink(missing_ok=True)
    return dest


def write_private(root, name, data):
    """<data>/.apiman/<name>: one JSON value, written atomically and owner-only (it can hold tokens)."""
    d = private_dir(root)
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")  # mkstemp creates the file 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, d / name)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def private_dir(root):
    """<data>/.apiman: ApiMan's own folder, owner-only and ignored by git (history, tabs and run logs can hold tokens)."""
    d = Path(root) / ".apiman"
    if not d.is_dir():
        d.mkdir(mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)  # every time: mkdir's mode is masked by the umask, and a loosened folder is tightened again
    ignore = d / ".gitignore"
    if not ignore.exists():
        ignore.write_text("# ApiMan's private, local-only state\n*\n", "utf-8")
    return d


class StateStore:
    """Workspace state: one JSON object in <data>/.apiman/state.json, ApiMan's private, local-only folder."""

    _lock = threading.Lock()

    def __init__(self, root):
        self.dir = Path(root) / ".apiman"
        self.file = self.dir / "state.json"

    @staticmethod
    def clean(data):
        if not isinstance(data, dict):
            raise ValueError("State must be a JSON object")
        return {k: data[k] for k in STATE_KEYS if k in data}  # allowlist: nothing else lands in the folder

    def get(self):
        try:
            return self.clean(json.loads(self.file.read_text("utf-8")))
        except FileNotFoundError:
            return None
        except ValueError:  # bad JSON, bad UTF-8, or not an object: treated as absent
            return None

    # Settings the server reads that today's page has no control for: a page save that doesn't carry one keeps it.
    SERVER_SETTINGS = ("gitLayout",)

    def put(self, data):
        data = self.clean(data)
        with self._lock:
            old = (self.get() or {}).get("settings")
            if isinstance(old, dict) and isinstance(data.get("settings"), dict):
                for k in self.SERVER_SETTINGS:
                    if k in old and k not in data["settings"]:
                        data["settings"][k] = old[k]
            write_private(self.dir.parent, self.file.name, data)  # atomic, owner-only: history and tabs can hold tokens

    def git_layout(self):
        """Settings > "new collections use the git layout" (settings.gitLayout, default off)."""
        settings = (self.get() or {}).get("settings")
        return isinstance(settings, dict) and settings.get("gitLayout") is True

    def set_git_layout(self, on):
        with self._lock:
            data = self.get() or {}
            settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
            data["settings"] = {**settings, "gitLayout": bool(on)}
            write_private(self.dir.parent, self.file.name, data)
