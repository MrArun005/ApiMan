"""Collection docs saved into the data folder: docs/<name>.html, a static page the app generates (js/docs-gen.js).
Commit it and turn on GitHub Pages for the docs folder to publish it. Only that folder is ever written."""
import hashlib
import os
import re
import tempfile

MAX_DOCS = 20 * 1024 * 1024


def _base(name):
    return re.sub(r"[^A-Za-z0-9._-]+", "-", str(name or "")).strip("-._")[:80] or "api"


_DATED = re.compile(r"Made with ApiMan on .*?\. Secret-looking")


def fingerprint(html):
    """What a page says, whenever it was made: its hash with the footer's date taken out. js/docs-ui.js computes the same
    for the page it would save now, so the app can tell a saved page from one the collection has moved on from."""
    return hashlib.sha256(_DATED.sub("Made with ApiMan. Secret-looking", html).encode("utf-8")).hexdigest()


def docs_status(root, names):
    """For each collection name: its saved page ({path, saved (seconds), hash}) or None. Reads only pages ApiMan made,
    directly in <root>/docs; never follows a link."""
    if not isinstance(names, list) or len(names) > 500:
        raise ValueError("names must be a list of collection names")
    folder = os.path.join(os.path.realpath(root), "docs")
    out = {}
    for name in names:
        name = str(name)
        base, found = _base(name), None
        target = os.path.join(folder, f"{base}.html")
        if not os.path.islink(folder) and not os.path.islink(target) and os.path.isfile(target) and os.path.getsize(target) <= MAX_DOCS:
            with open(target, encoding="utf-8", errors="replace", newline="") as f:  # as written: the hash is of the page itself
                html = f.read()
            if 'name="generator" content="ApiMan"' in html[:4000]:
                found = {"path": f"docs/{base}.html", "saved": int(os.path.getmtime(target)), "hash": fingerprint(html)}
        out[name] = found
    return out


def save_docs(root, name, html):
    """Write the page as <root>/docs/<safe name>.html (replacing an older copy). Answers its path in the data folder."""
    if not isinstance(html, str) or not html.startswith("<!doctype html>") or 'name="generator" content="ApiMan"' not in html[:2000]:
        raise ValueError("Only pages ApiMan generates are saved here.")
    if len(html.encode("utf-8")) > MAX_DOCS:
        raise ValueError("Those docs are too large (limit 20 MB).")
    base = _base(name)
    folder = os.path.join(os.path.realpath(root), "docs")
    if os.path.islink(folder):
        raise ValueError("docs is a link: refusing to write through it.")
    os.makedirs(folder, exist_ok=True)
    target = os.path.join(folder, f"{base}.html")
    if os.path.islink(target):
        raise ValueError(f"docs/{base}.html is a link: refusing to write through it.")
    if os.path.exists(target):  # replace an older copy of ours, never a page someone wrote
        with open(target, encoding="utf-8", errors="replace") as f:
            if 'name="generator" content="ApiMan"' not in f.read(4000):
                raise ValueError(f"docs/{base}.html wasn't made by ApiMan: rename the collection or move that file first.")
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        f.write(html)
    os.chmod(tmp, 0o644)
    os.replace(tmp, target)
    return {"path": f"docs/{base}.html"}
