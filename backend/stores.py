"""Collections, environments and workspace state in the data folder: discovery by content, safe ids and paths,
atomic owner-only writes, and <data>/.apiman, ApiMan's private folder."""
import hashlib
import json
import os
import re
import tempfile
import threading
from pathlib import Path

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


class Discovery:
    """Finds every collection and environment anywhere in the data folder, classified by content.
    Skips hidden folders (.apiman, .git, ...), node_modules, symlinks, anything deeper than MAX_DEPTH folders and
    files over MAX_SCAN_FILE, and stops after MAX_SCAN_FILES .json files. Results are cached by (path, mtime, size)."""

    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self._cache = {}  # absolute path -> (mtime_ns, size, kind, name)
        self._lock = threading.Lock()

    def info(self, path, st=None):
        """(kind, name) of one file; kind is None when it's neither a collection nor an environment."""
        try:
            st = st or os.stat(path, follow_symlinks=False)
        except OSError:
            return None, None
        key = str(path)
        with self._lock:
            hit = self._cache.get(key)
        if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            return hit[2], hit[3]
        kind = name = None
        if st.st_size <= MAX_SCAN_FILE:
            try:
                data = json.loads(Path(path).read_bytes().decode("utf-8-sig"))
                kind = classify(data)
                name = kind and doc_name(kind, data, path)
            except (OSError, ValueError):
                pass
        with self._lock:
            self._cache[key] = (st.st_mtime_ns, st.st_size, kind, name)
        return kind, name

    def scan(self):
        """[(folder segments, file name, kind, name)] for every collection and environment in the data folder."""
        found, seen, count = [], set(), 0
        level = [()]  # breadth-first: when the file limit is reached, what's nearer the top is listed
        while level and count < MAX_SCAN_FILES:
            nxt = []
            for segs in level:
                try:
                    with os.scandir(self.root.joinpath(*segs)) as it:
                        entries = sorted(it, key=lambda e: e.name)
                except OSError:
                    continue
                for e in entries:
                    try:
                        if e.is_symlink():
                            continue  # never followed: a link could lead out of the data folder
                        if e.is_dir(follow_symlinks=False):
                            # hidden folders (.apiman, .git) and names no id can address are skipped
                            if len(segs) < MAX_DEPTH and FOLDER_RE.fullmatch(e.name) and e.name != "node_modules":
                                nxt.append((*segs, e.name))
                            continue
                        if not (e.name.lower().endswith(".json") and e.is_file(follow_symlinks=False)):
                            continue
                        if count >= MAX_SCAN_FILES:
                            break
                        count += 1
                        if not ID_RE.fullmatch(e.name):
                            continue  # a file name no id can address
                        seen.add(e.path)
                        kind, name = self.info(e.path, e.stat(follow_symlinks=False))
                        if kind:
                            found.append((segs, e.name, kind, name))
                    except OSError:
                        continue
            level = nxt
        with self._lock:  # forget files that are gone
            for k in [k for k in self._cache if k not in seen]:
                del self._cache[k]
        return found


class Store:
    """Collections or environments: one document = one JSON file anywhere in the data folder.

    Ids are POSIX paths relative to the data folder ("Orders.json", "payments/v2/Orders.json"). For environments,
    an id without "/" means environments/<id> (so existing ids keep working); any other is relative to the data
    folder, written "./Local.json" for a file at the top."""

    def __init__(self, discovery, kind, validate, default_dir=()):
        self.disc = discovery
        self.data = discovery.root
        self.kind = kind
        self.validate = validate
        self.default_dir = tuple(default_dir)
        self.root = self.data.joinpath(*self.default_dir)  # where new documents go when no folder is given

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
        """(folder segments, file name) of an id, validated segment by segment."""
        if not isinstance(doc_id, str):
            raise ValueError("Invalid id")
        if self.kind == "environments":
            if "/" not in doc_id:
                doc_id = "/".join((*self.default_dir, doc_id))
            elif doc_id.startswith("./"):
                doc_id = doc_id[2:]
        *folder, name = doc_id.split("/")
        if not ID_RE.fullmatch(name):  # fullmatch: "$" would also accept a trailing newline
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
        segs, name = self.segments(doc_id)
        parent = self._safe_dir(segs)
        p = (parent / name).resolve()
        if p.parent != parent:  # a symlinked file may not point anywhere else
            raise ValueError("Invalid id")
        self._check_clash(parent, name)
        return p

    def _own(self, doc_id):
        """The path of an existing document of this kind. Other JSON in the data folder is never read or changed."""
        p = self.path(doc_id)
        if not p.is_file() or self.disc.info(p)[0] != self.kind:
            raise FileNotFoundError(doc_id)
        return p

    # ---- documents ----
    def list(self):
        out = []
        for segs, fname, kind, name in self.disc.scan():
            if kind == self.kind:
                top = self.kind == "environments" and segs == self.default_dir
                out.append({"id": self.id_of(segs, fname), "name": name, "folder": "" if top else "/".join(segs)})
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
        # a content hash, not mtime: coarse timestamps (network shares, FAT) can't hide a change
        return hashlib.sha256(self._own(doc_id).read_bytes()).hexdigest()[:32]

    def get_with_version(self, doc_id):
        raw = self._own(doc_id).read_bytes()  # one read: the content and its version always match
        return json.loads(raw.decode("utf-8-sig")), hashlib.sha256(raw).hexdigest()[:32]

    def put(self, doc_id, data):
        """Writes the document in place: an existing id keeps its folder and file name."""
        self.validate(data)
        p = self.path(doc_id)
        if p.exists() and (not p.is_file() or self.disc.info(p)[0] != self.kind):
            raise ValueError("Invalid id: that file isn't " + ("a collection" if self.kind == "collections" else "an environment"))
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

    _create_lock = threading.Lock()  # two quick imports with the same name must not pick the same file

    def create(self, data, folder=None):
        with self._create_lock:
            return self._create(data, folder)

    def _create(self, data, folder=None):
        self.validate(data)
        segs = self.default_dir if folder in (None, "") else self.folder_segments(folder)
        name = data["info"]["name"] if self.kind == "collections" else data["name"]
        base = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-._")[:80] or "untitled"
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
        self._own(doc_id).unlink()

    def find(self, ref):
        """A document by id or by name (case-insensitive), for `server.py run`. Returns its id or None."""
        try:
            if self.exists(ref):
                return self.id_of(*self.segments(ref))
        except ValueError:
            pass
        for key in ("id", "name"):
            hits = [d["id"] for d in self.list() if d[key].lower() in (ref.lower(), ref.lower() + ".json")]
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

    def put(self, data):
        data = self.clean(data)
        with self._lock:
            private_dir(self.dir.parent)
            # Atomic, owner-only: history and tabs can hold tokens. mkstemp creates the file 0600.
            fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False)
                os.chmod(tmp, 0o600)
                os.replace(tmp, self.file)
            except BaseException:
                try:
                    os.unlink(tmp)
                except FileNotFoundError:
                    pass
                raise
