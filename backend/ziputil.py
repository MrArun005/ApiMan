"""Unpacking an uploaded zip into the data folder, safely: no absolute paths, no "..", no links, no .git, bounded
size and file count. Used by Robot project imports and by v3 collection imports."""
import io
import re
import shutil
import zipfile
from pathlib import Path

MAX_ZIP = 36 * 1024 * 1024            # the zip itself: it travels as base64 in JSON (+1/3), under MAX_REQUEST
MAX_ZIP_UNPACKED = 300 * 1024 * 1024  # what it may unpack to
MAX_ZIP_FILES = 10000


def open_zip(data):
    """(zipfile, members, top folder or None): the zip checked member by member before anything is written."""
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
            raise ValueError(f"Refused: {m.filename} would land outside the folder (or is a link).")
    tops = {m.filename.split("/")[0] for m in members}
    top = next(iter(tops)) if len(tops) == 1 and all("/" in m.filename for m in members) else None
    return z, members, top


def folder_name(top, name, pattern, fallback):
    """A safe folder name: the zip's single top folder, else the zip's file name, else `fallback`."""
    base = re.sub(r"[^\w.-]+", "-", top or Path(str(name or fallback)).stem).strip("-._")[:60]
    return base if pattern.fullmatch(base or "") else fallback


def free_dir(parent, base):
    """parent/base, or base-2, base-3… when taken; created."""
    dest, n = parent / base, 2
    while dest.exists():
        dest, n = parent / f"{base}-{n}", n + 1
    dest.mkdir(parents=True)
    return dest


def unpack(z, members, top, dest, check=None):
    """Write the members into dest (a folder this import just created), the top folder stripped. `check(dest)`
    raises to refuse the result; on any failure dest is removed."""
    try:
        for m in members:
            rel = m.filename.split("/", 1)[1] if top else m.filename
            if not rel:
                continue
            target = (dest / rel).resolve()
            if target == dest:
                continue  # "proj/./"
            if dest not in target.parents:
                raise ValueError(f"Refused: {m.filename} would land outside the folder.")
            if m.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(m) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
        if check:
            check(dest)
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)  # only the folder this import just created
        raise
