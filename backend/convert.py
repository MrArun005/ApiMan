"""Moving a collection or environment between the two layouts (a JSON file, or the git layout: a Postman v3 folder or a
*.environment.yaml file), and exporting either as plain v2.1 JSON. The original goes to <data>/.apiman/backups."""
import json
import shutil

from . import runs
from .stores import FOLDER_RE, Conflict, backup, secret_rows, strip_private


def _clean(o, top=True):
    """The v2.1 view two layouts must agree on: ids are path-derived in v3, info's "_" fields are export metadata, and
    an empty list or object means the same as none ("header": [] and no header)."""
    if isinstance(o, dict):
        # what the git layout doesn't keep and nobody edits: Postman's preview language of an example, and a url as an
        # object (the layout stores its raw string, which says the same)
        out = {k: (v.get("raw") if k == "url" and isinstance(v, dict) and isinstance(v.get("raw"), str) else _clean(v, False))
               for k, v in o.items() if k not in ("id", "_postman_id", "_postman_previewlanguage") and v not in ([], {}, None)}
        # an example's originalRequest is a reference copy: the layout keeps what it was sent to (method, url)
        if "key" in out and out.get("type") == "string":
            out.pop("type")  # a key/value entry's type defaults to string (auth fields, variables)
        if "code" in out and "originalRequest" in o:
            out.pop("status", None)  # an example's reason phrase ("Created") follows from its code
        if isinstance(out.get("originalRequest"), dict):
            out["originalRequest"] = {k: v for k, v in out["originalRequest"].items() if k in ("method", "url")}
        if top and isinstance(out.get("info"), dict):
            out["info"] = {k: v for k, v in out["info"].items() if not k.startswith("_") and k != "schema"}
        return out
    if isinstance(o, list):
        return [_clean(v, False) for v in o]
    return o


def _env_view(env):
    rows = [(str(v.get("key")), str(v.get("value") if v.get("value") is not None else ""), v.get("enabled") is not False,
             v.get("type") or "default") for v in env.get("values") or [] if isinstance(v, dict)]
    return {"name": env.get("name"), "values": rows}


def _first_difference(a, b, path="$"):
    if type(a) is not type(b):
        return path
    if isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                return f"{path}.{k}"
            d = _first_difference(a[k], b[k], f"{path}.{k}")
            if d:
                return d
        return None
    if isinstance(a, list):
        if len(a) != len(b):
            return f"{path} (length)"
        return next((d for d in (_first_difference(x, y, f"{path}[{i}]") for i, (x, y) in enumerate(zip(a, b))) if d), None)
    return None if a == b else path


def _item_ids(items, out=None):
    out = [] if out is None else out
    for it in items if isinstance(items, list) else []:
        if isinstance(it, dict):
            out.append(it.get("id"))
            _item_ids(it.get("item"), out)
    return out


def convert(stores, body):
    """POST /api/convert {kind, id, to: "v3" | "json" (default: the other one), folder?, force?, version?}.
    Writes the document in the other layout next to the original (or in `folder`), checks that its v2.1 view is the
    same, then moves the original to .apiman/backups. Refused while a run is going. The answer maps old ids to new:
    {"from", "id", "kind", "layout", "backup", "items": {old item id: new}} (items is empty: ids are kept)."""
    if not isinstance(body, dict):
        raise ValueError("Invalid request body")
    kind, old_id, force = body.get("kind") or "collections", body.get("id"), body.get("force") is True
    if kind not in ("collections", "environments") or not isinstance(old_id, str):
        raise ValueError("kind (collections or environments) and id are required.")
    store = stores[kind]
    with runs.RUNS_LOCK:
        if runs.run_going():
            raise runs.RunBusy("A run is going: wait for it or stop it before converting.")
    with store._create_lock:
        if old_id == "globals.json" and kind == "environments":
            raise ValueError("Globals stay where they are: convert environments one by one.")
        was_v3 = store.is_v3(old_id)
        to = body.get("to") or ("json" if was_v3 else "v3")
        if to not in ("v3", "json") or (to == "v3") == was_v3:
            raise ValueError(f"{old_id} already uses that layout.")
        data, version = store.get_with_version(old_id)
        if body.get("version") and body["version"] != version:
            raise Conflict("This document was changed elsewhere since it was loaded: reload it, then convert.")
        src = store._own(old_id)
        here = store.segments(store._globals(old_id))[0] if body.get("folder") is None else store.folder_segments(body["folder"])
        key_old = store._key(old_id)
        if to == "v3":
            new_id = store._create(data, layout="v3", here=here)  # secret values go to .apiman, never the files
        else:
            blank = json.loads(json.dumps(data))  # the JSON file gets empty secret values; .apiman keeps them for it
            kept = {str(r.get("key")): r["value"] for r in secret_rows(kind, blank) if isinstance(r.get("value"), str) and r["value"]}
            for r in secret_rows(kind, blank):
                r["value"] = ""
            new_id = store._create(blank, here=here)
            store.secrets.set(store._key(new_id), kept or None)
        try:
            back = store.get(new_id)
            same = _env_view(back) == _env_view(data) if kind == "environments" else _clean(back) == _clean(data)
            if not same and not force:
                where = None if kind == "environments" else _first_difference(_clean(data), _clean(back))
                raise ValueError("Converting would change this " + ("environment" if kind == "environments" else "collection")
                                 + (f" (first difference at {where})" if where else "") + ": nothing was changed. "
                                 "Send force: true to convert anyway (the original is kept in .apiman/backups).")
        except BaseException:
            _undo(store, new_id)
            raise
        saved = backup(store.data, src, "converted")
        store.secrets.set(key_old, None)
        store.aliases.set(key_old, None)
        moved = {a: b for a, b in zip(_item_ids(data.get("item")), _item_ids(back.get("item"))) if a and a != b} \
            if kind == "collections" else {}
    return {"kind": kind, "from": store.canonical(old_id), "id": new_id, "layout": to,
            "backup": saved.relative_to(store.data).as_posix(), "items": moved}


def _undo(store, doc_id):
    """Removes what a failed conversion just wrote (and only that)."""
    try:
        p = store.path(doc_id)
        shutil.rmtree(p) if p.is_dir() else p.unlink(missing_ok=True)
    finally:
        store.secrets.set(store._key(doc_id), None)
        store.aliases.set(store._key(doc_id), None)


def export(stores, kind, doc_id):
    """GET /api/export/<kind>/<id>: the document as Postman v2.1 JSON (environments: Postman's environment JSON), with
    no private data and no secret values. Returns (file name, bytes)."""
    if kind not in ("collections", "environments"):
        raise FileNotFoundError(kind)
    store = stores[kind]
    data = strip_private(store.get(doc_id))
    rows = data.get("values") if kind == "environments" else data.get("variable")
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and r.get("type") == "secret":
            r["value"] = ""  # a download can end up anywhere
    name = (data["info"]["name"] if kind == "collections" else data["name"]) or "export"
    base = "".join(c if FOLDER_RE.fullmatch(c) or c in " -" else "-" for c in name).strip() or "export"
    suffix = ".postman_collection.json" if kind == "collections" else ".postman_environment.json"
    return base + suffix, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def import_v3_zip(stores, name, data):
    """POST /api/import/v3-zip {name, data: base64}: a zipped Postman v3 collection folder, unpacked (safely, see
    ziputil) into postman/collections/<Name>/. Refused unless the result reads as a v3 collection."""
    from . import postman_v3 as v3, ziputil
    store = stores["collections"]
    z, members, top = ziputil.open_zip(data)
    base = ziputil.folder_name(top, name, FOLDER_RE, "collection")
    segs = ("postman", "collections")
    parent = store._safe_dir(segs, create=True)

    def check(dest):
        if not v3.is_collection_dir(str(dest)):
            raise ValueError("That zip isn't a Postman v3 collection (no .resources/definition.yaml or *.request.yaml files).")
        try:
            v3.read_collection(str(dest))
        except Exception as e:  # a FormatError names the file and line
            raise ValueError(f"That collection can't be read: {e}")
    with store._create_lock:
        dest = ziputil.free_dir(parent, base)
        ziputil.unpack(z, members, top, dest, check)
    return {"id": store.id_of(list(segs), dest.name + "/"), "name": dest.name}
