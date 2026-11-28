"""This running copy and its data folder: the instance file and its HMAC proof (a second launch finds and trusts
the running copy), the desktop app's chosen folder, and the data folder's change fingerprint."""
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import urllib.request
from pathlib import Path

from . import config
from .config import DEFAULT_DATA
from .robot_projects import ROBOT_SKIP_DIRS, robot_links
from .stores import private_dir

INSTANCE_SECRET = secrets.token_urlsafe(32)  # in <data>/.apiman/instance: lets a second launch recognise this copy
DESKTOP_CONFIG = Path.home() / ".apiman-desktop.json"  # the desktop app's chosen data folder
WATCH_EXTS = (".json", ".robot", ".resource", ".csv", ".tsv", ".yaml", ".yml", ".py", ".txt", ".xlsx")
INSTANCE_FILE = None  # this server's instance file, removed when it stops


def data_signature(root):
    """A fingerprint of the files ApiMan reads from the data folder (collections, environments, Robot projects, test
    data) and the project folders linked to it: it changes when any of them is added, edited or deleted, so open
    pages reload what changed. Hidden folders, virtualenvs and outputs are skipped; at most 20,000 files are read."""
    h, n = hashlib.sha1(), 0
    tops = [Path(root)] + [Path(p) for p in robot_links(root).values() if Path(p).is_dir()]
    for top in tops:
        for dirpath, dirs, files in os.walk(top):
            # .resources: a v3 collection's definitions and saved examples (the git layout) are part of the collection
            dirs[:] = sorted(d for d in dirs if (d == ".resources" or not d.startswith(".")) and d.lower() not in ROBOT_SKIP_DIRS)
            for f in sorted(files):
                if f.startswith(".") or not f.lower().endswith(WATCH_EXTS):
                    continue
                try:
                    st = os.stat(os.path.join(dirpath, f))
                except OSError:
                    continue
                h.update(f"{dirpath}/{f}:{st.st_mtime_ns}:{st.st_size}\n".encode("utf-8", "replace"))
                n += 1
                if n >= 20000:
                    return h.hexdigest()
    return h.hexdigest()


def write_instance(root):
    """<data>/.apiman/instance: this copy's secret and port, so a second launch finds and trusts it."""
    global INSTANCE_FILE
    instance = private_dir(root) / "instance"
    fd, tmp = tempfile.mkstemp(dir=instance.parent)  # a new owner-only file, renamed over the old: never follows a link
    with os.fdopen(fd, "w") as f:
        f.write(f"{INSTANCE_SECRET}\n{config.SERVER_PORT}")
    os.replace(tmp, instance)
    INSTANCE_FILE = instance


def drop_instance():
    """Stopping or leaving a folder: remove our instance file (only if it's still ours)."""
    try:
        if INSTANCE_FILE and INSTANCE_FILE.read_text("utf-8").split("\n")[0].strip() == INSTANCE_SECRET:
            INSTANCE_FILE.unlink()
    except OSError:
        pass


def desktop_data_dir():
    """The desktop app's data folder: the one you chose (Settings → Data folder), else ~/ApiMan."""
    try:
        chosen = Path(json.loads(DESKTOP_CONFIG.read_text("utf-8"))["dataDir"])
        if chosen.is_dir():
            return chosen
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return DEFAULT_DATA


def instance_port(data):
    """The port the ApiMan using this data folder said it runs on (its instance file), or None."""
    try:
        port = int((Path(data) / ".apiman" / "instance").read_text("utf-8").split("\n")[1])
        return port if 0 < port < 65536 else None
    except (OSError, ValueError, IndexError):
        return None


def instance_proof(token, nonce):
    return hmac.new(token.encode(), b"apiman-instance:" + nonce.encode(), "sha256").hexdigest()


def is_our_server(url, data):
    """Whether ApiMan with this data folder is what answers at url. It must prove it knows the secret in
    <data>/.apiman/instance (owner-only) by signing a fresh random challenge; the secret itself is never sent, so
    anything squatting on the port learns nothing and gets no window."""
    try:
        token = (Path(data) / ".apiman" / "instance").read_text("utf-8").split("\n")[0].strip()
        nonce = secrets.token_hex(16)
        got = json.loads(urllib.request.urlopen(f"{url}/api/instance?nonce={nonce}", timeout=3).read(4096)).get("proof", "")
        return bool(token) and hmac.compare_digest(str(got), instance_proof(token, nonce))
    except (OSError, ValueError, AttributeError):
        return False
