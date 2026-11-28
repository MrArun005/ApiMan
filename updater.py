"""In-app updates for ApiMan's desktop app: check GitHub for a newer release, download it, verify it, unpack it next to
the installed app, and swap it in on restart. Standard library only. Used by server.py; docs/updater-integration.md
has the routes, the state shape and the UI flow.

    upd = updater.Updater()          # once, at start (desktop app only; a source checkout reports "dev" and never updates)
    upd.maybe_check()                # quietly, in the background, at most every CHECK_EVERY seconds
    upd.state()                      # {"current", "latest", "notes", "url", "status", "progress", "error", "enabled"}
    upd.download()                   # background: download -> verify -> unpack -> stage next to the app -> "restart"
    upd.restart()                    # spawns the helper; the caller then quits the app, the helper swaps and relaunches

What it trusts: the release list and the zip come from GitHub over verified TLS, and the zip's SHA-256 must equal the
`digest` GitHub's API reports for that asset. The build is unsigned, so there's no signature independent of GitHub:
anyone who can publish a release on the repo (or GitHub itself) can ship an update. Nothing about the user is sent.
"""
import base64
import errno
import hashlib
import json
import os
import re
import shlex
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from pathlib import Path

REPO = "MrArun005/ApiMan"  # the one place the repository is named (a rename is coming)
API_HOSTS = frozenset({"api.github.com"})
# Where a release asset may be served from: github.com answers with a redirect to release-assets.githubusercontent.com
# (seen for v1.4.1, Nov 2026); objects.githubusercontent.com is the older asset host GitHub still uses.
DOWNLOAD_HOSTS = frozenset({"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"})
ASSETS = {"darwin": "ApiMan-macOS.zip", "win32": "ApiMan-Windows.zip"}
USER_AGENT = "ApiMan-updater"  # generic: no user, machine or version details
CHECK_EVERY = 6 * 3600         # automatic checks; a check on demand still respects GitHub's rate-limit back-off
RETRY_FAILED = 15 * 60         # after a failed (offline) check
CHECK_TIMEOUT = 8
DOWNLOAD_TIMEOUT = 30          # per read, not for the whole download
MAX_API = 1024 * 1024
MAX_DOWNLOAD = 300 * 1024 * 1024
MAX_UNPACKED = 1024 * 1024 * 1024
MAX_ENTRIES = 20000
MAX_NOTES = 20000
LAUNCH_WAIT = 120              # seconds the helper waits for the new version to say it started, before rolling back
QUIT_WAIT = 120                # seconds the helper waits for the running app to quit
PENDING_FRESH = 10 * 60        # a helper this recent may still be working: don't clean up under it
VERSION_FILES = ("Contents/Resources/version.txt", "_internal/version.txt", "version.txt")

_ID = r"(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)"
SEMVER = re.compile(rf"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-({_ID}(?:\.{_ID})*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$")
DIGEST_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
STATUSES = ("idle", "checking", "available", "downloading", "ready", "installing", "restart", "error")


class UpdateError(Exception):
    """A failure the user should see (status "error"); the message says what to do."""


class Busy(Exception):
    """The operation doesn't fit the current status (another one is running, or it isn't time for it): HTTP 409."""


class Cancelled(Exception):
    pass


# ---- versions -------------------------------------------------------------------------------------------------------

def parse_version(s):
    """A sortable key for a semver string ("v1.4.1", "1.5.0-rc.1"), or None. Pre-releases sort before their release."""
    m = SEMVER.match(str(s or "").strip()[:80])
    if not m:
        return None
    pre = m.group(4)
    tail = (1,) if pre is None else (0, tuple((0, int(p)) if p.isdigit() else (1, p) for p in pre.split(".")))
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), tail)


def is_prerelease(s):
    m = SEMVER.match(str(s or "").strip()[:80])
    return bool(m and m.group(4))


def normalize(s):
    """"v1.4.1+build" -> "1.4.1"; "dev" stays "dev"."""
    m = SEMVER.match(str(s or "").strip()[:80])
    if not m:
        return "dev"
    return ".".join(m.group(1, 2, 3)) + (f"-{m.group(4)}" if m.group(4) else "")


def is_newer(latest, current):
    a, b = parse_version(latest), parse_version(current)
    return bool(a and b and a > b)


def current_version():
    """This build's version: version.txt bundled by CI from the release tag. A source checkout is "dev"."""
    if not getattr(sys, "frozen", False):
        return "dev"
    try:
        return normalize((Path(sys._MEIPASS) / "version.txt").read_text("utf-8").strip())
    except (OSError, AttributeError, UnicodeDecodeError):
        return "dev"


# ---- where things are -----------------------------------------------------------------------------------------------

def default_state_dir(platform=None):
    """The updater's own private folder, separate from the data folder (which you can switch or share)."""
    platform = platform or sys.platform
    if platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ApiMan" / "updates"
    if platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "ApiMan" / "updates"
    return Path.home() / ".local" / "share" / "ApiMan" / "updates"


def install_location(executable, platform=None):
    """(install root, executable relative to it) for a frozen app, or None. macOS: the enclosing X.app; Windows: the exe's folder."""
    platform = platform or sys.platform
    if not executable:
        return None
    exe = Path(os.path.realpath(executable))
    if platform == "darwin":
        if exe.parent.name == "MacOS" and exe.parent.parent.name == "Contents" and exe.parents[2].suffix == ".app":
            root = exe.parents[2]
            return root, Path("Contents", "MacOS", exe.name)
        return None
    root = exe.parent
    return (root, Path(exe.name)) if root.parent != root else None


def siblings(root):
    """Staged new version, backup of the old one, and a failed new one: next to the app, so the swap is a rename."""
    p, n = root.parent, root.name
    return p / f".{n}.update", p / f".{n}.old", p / f".{n}.failed"


def location_problem(root, platform=None):
    """Why ApiMan can't replace itself where it's installed, or None."""
    platform = platform or sys.platform
    if platform == "darwin" and "/AppTranslocation/" in str(root):
        return "macOS is running ApiMan from a temporary read-only copy. Move ApiMan to your Applications folder, open it from there, and update again"
    if str(root).startswith("/Volumes/") and not os.access(root.parent, os.W_OK):
        return "ApiMan is running from a disk image. Copy it to your Applications folder first"
    if not (os.access(root.parent, os.W_OK) and os.access(root, os.W_OK)):
        return f"ApiMan can't write to {root.parent}"
    return None


def _private_dir(p):
    """Create p owner-only (0700) and make sure it's a real directory of ours, not a link someone planted."""
    p = Path(p)
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = os.lstat(p)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise UpdateError(f"{p} isn't a folder")
    if os.name == "posix":
        if st.st_uid != os.getuid():
            raise UpdateError(f"{p} belongs to another user")
        os.chmod(p, 0o700)
    return p


def _remove(p):
    """Delete a file, link or folder without following links."""
    p = Path(p)
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode):
        shutil.rmtree(p)
    else:
        os.unlink(p)


def _write_private(path, text):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _inside(path, root):
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


# ---- HTTP -----------------------------------------------------------------------------------------------------------

def check_url(url, allowed, insecure_http=False):
    """Refuse anything but https:// to an allowed host (bare host = port 443; "host:port" entries exist for tests)."""
    u = urllib.parse.urlsplit(str(url))
    try:
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        raise UpdateError("bad download address")
    ok_scheme = u.scheme == "https" or (insecure_http and u.scheme == "http")
    ok_host = (host in allowed and port in (None, 443)) or f"{host}:{port}" in allowed
    if not ok_scheme or not ok_host or u.username or u.password:
        raise UpdateError(f"refused to download from {u.scheme}://{u.netloc}: not one of GitHub's hosts")
    return url


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to an allowed host over HTTPS; checks every hop."""
    max_redirections = 5

    def __init__(self, allowed, insecure_http):
        self.allowed, self.insecure_http = allowed, insecure_http

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl, self.allowed, self.insecure_http)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def tls_context():
    ctx = ssl.create_default_context()
    # The frozen macOS app's OpenSSL looks for CAs where the build machine's Python keeps them; most Macs don't have
    # that file, so fall back to the system's bundle (or HTTPS would fail on every Mac without python.org's Python).
    if not ctx.get_ca_certs() and os.path.isfile("/etc/ssl/cert.pem"):
        ctx.load_verify_locations("/etc/ssl/cert.pem")
    return ctx


def _opener(allowed, insecure_http):
    return urllib.request.build_opener(_Redirects(allowed, insecure_http), urllib.request.HTTPSHandler(context=tls_context()))


# ---- releases -------------------------------------------------------------------------------------------------------

def parse_release(data, asset_name, repo=REPO, download_hosts=DOWNLOAD_HOSTS, insecure_http=False):
    """The update a GitHub release offers for this OS, or None (draft, pre-release, no usable asset, no digest)."""
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    tag = str(data.get("tag_name") or "")
    if not parse_version(tag) or is_prerelease(tag):
        return None
    for a in data.get("assets") or []:
        if not isinstance(a, dict) or a.get("name") != asset_name or a.get("state", "uploaded") != "uploaded":
            continue
        size, m = a.get("size"), DIGEST_RE.match(str(a.get("digest") or ""))
        if not isinstance(size, int) or not 0 < size <= MAX_DOWNLOAD or not m:
            return None
        try:
            url = check_url(str(a.get("browser_download_url") or ""), download_hosts, insecure_http)
        except UpdateError:
            return None
        page = str(data.get("html_url") or "")
        if not page.startswith(f"https://github.com/{repo}/releases/"):
            page = f"https://github.com/{repo}/releases/latest"
        notes = data.get("body") if isinstance(data.get("body"), str) else ""
        return {"version": normalize(tag), "tag": tag, "notes": notes[:MAX_NOTES], "url": page,
                "asset": {"name": asset_name, "size": size, "sha256": m.group(1), "download": url}}
    return None


def _trim_release(data):
    """What parse_release needs, for the check cache."""
    keys = ("tag_name", "draft", "prerelease", "html_url", "body")
    akeys = ("name", "state", "size", "digest", "browser_download_url")
    return {**{k: data.get(k) for k in keys},
            "assets": [{k: a.get(k) for k in akeys} for a in data.get("assets") or [] if isinstance(a, dict)]}


# ---- unpacking ------------------------------------------------------------------------------------------------------

def safe_unpack(zip_path, dest, max_total=MAX_UNPACKED, max_entries=MAX_ENTRIES, allow_links=None):
    """Unpack a release zip into dest (must not exist) and return its one top-level folder. Refuses paths that climb out
    (.., absolute, drive letters, backslashes), duplicate names (case-insensitively), zip bombs (counts the bytes really
    written), and links that point outside the top folder (checked lexically, then again on disk after all are made, so
    a chain of links can't escape). Keeps executable bits and the symlinks macOS app bundles need; nothing is setuid
    or group/world-writable. Anything wrong: dest is removed and UpdateError raised."""
    allow_links = (os.name == "posix") if allow_links is None else allow_links
    dest = Path(dest)
    dest.mkdir(mode=0o700)
    try:
        with zipfile.ZipFile(zip_path) as z:
            infos = z.infolist()
            if len(infos) > max_entries:
                raise UpdateError("the update has too many files")
            dirs, files, links, seen = set(), [], [], set()
            for i in infos:
                name = i.filename
                if "\\" in name or "\x00" in name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                    raise UpdateError(f"unsafe path in the update: {name!r}")
                parts = [p for p in name.split("/") if p not in ("", ".")]
                if not parts or ".." in parts or any(":" in p for p in parts):
                    raise UpdateError(f"unsafe path in the update: {name!r}")
                key = "/".join(parts)
                if key.lower() in seen:
                    raise UpdateError(f"duplicate path in the update: {name!r}")
                seen.add(key.lower())
                mode = (i.external_attr >> 16) if i.create_system == 3 else 0
                if stat.S_ISLNK(mode):
                    if not allow_links:
                        raise UpdateError(f"unexpected link in the update: {name!r}")
                    links.append((parts, i))
                elif i.is_dir() or stat.S_ISDIR(mode):
                    dirs.add(tuple(parts))
                else:
                    files.append((parts, i, mode))
            tops = {p[0] for p in [*dirs, *(f[0] for f in files), *(l[0] for l in links)]}
            if len(tops) != 1 or any(len(f[0]) < 2 for f in files) or any(len(l[0]) < 2 for l in links):
                raise UpdateError("the update isn't one folder")
            link_keys = {"/".join(p).lower() for p, _ in links}
            for parts in [*(f[0] for f in files), *(l[0] for l in links), *dirs]:
                for n in range(1, len(parts)):
                    if "/".join(parts[:n]).lower() in link_keys:
                        raise UpdateError(f"a path in the update goes through a link: {'/'.join(parts)!r}")
            top = dest / tops.pop()
            # 1. folders and files: no links exist yet, and dest is new and ours, so nothing here can be redirected
            for parts in sorted(dirs):
                (dest.joinpath(*parts)).mkdir(parents=True, exist_ok=True, mode=0o700)
            total = 0
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            for parts, i, mode in files:
                path = dest.joinpath(*parts)
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with z.open(i) as src, os.fdopen(os.open(path, flags, 0o600), "wb") as out:
                    while chunk := src.read(1 << 16):
                        total += len(chunk)
                        if total > max_total:
                            raise UpdateError("the update unpacks to more than expected; refused")
                        out.write(chunk)
                perm = mode & 0o755 if mode & 0o777 else 0o644
                os.chmod(path, perm | 0o600)
            # 2. links, each checked lexically first
            for parts, i in links:
                target = z.read(i)[:4097].decode("utf-8", "strict") if i.file_size <= 4096 else None
                if not target or "\x00" in target or "\\" in target or target.startswith("/") or ":" in target:
                    raise UpdateError(f"unsafe link in the update: {'/'.join(parts)!r}")
                lexical = os.path.normpath(os.path.join(*parts[1:-1], target)) if len(parts) > 2 else os.path.normpath(target)
                if lexical == ".." or lexical.startswith(".." + os.sep):
                    raise UpdateError(f"a link in the update points outside it: {'/'.join(parts)!r}")
                path = dest.joinpath(*parts)
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                os.symlink(target, path)
            # 3. on disk, every link (through any chain) must end up inside the top folder
            check_links(top)
            for parts in sorted(dirs, key=len, reverse=True):
                os.chmod(dest.joinpath(*parts), 0o755)
            return top
    except (zipfile.BadZipFile, UnicodeDecodeError, EOFError, zlib.error) as e:
        _remove(dest)
        raise UpdateError(f"the update file is damaged ({e})")
    except BaseException:
        _remove(dest)
        raise


def check_links(top):
    """Every symlink under top resolves (following chains) to somewhere inside top."""
    for dirpath, dirnames, filenames in os.walk(top):  # os.walk doesn't descend into linked folders
        for n in dirnames + filenames:
            p = os.path.join(dirpath, n)
            if os.path.islink(p) and not _inside(p, top):
                raise UpdateError(f"a link in the update points outside it: {os.path.relpath(p, top)!r}")


def check_tree(tree, version, exe_rel, platform=None):
    """The unpacked update looks like ApiMan: the executable is there (and executable), and its version.txt says version."""
    tree = Path(tree)
    exe = tree / exe_rel
    try:
        st = os.lstat(exe)
    except OSError:
        raise UpdateError(f"the update has no {exe_rel.as_posix()}")
    if not stat.S_ISREG(st.st_mode) or ((platform or sys.platform) != "win32" and not st.st_mode & 0o100):
        raise UpdateError(f"the update's {exe_rel.as_posix()} isn't a program")
    for rel in VERSION_FILES:
        p = tree / rel
        if os.path.lexists(p):
            if not _inside(p, tree):
                raise UpdateError("the update's version file points outside it")
            with open(p, "rb") as f:
                got = f.read(100).decode("utf-8", "replace").strip()
            if parse_version(got) is None or parse_version(got) != parse_version(version):
                raise UpdateError(f"the update says it's version {got[:40]!r}, not {version}")
            return
    raise UpdateError("the update has no version file")


# ---- the helper that swaps folders after the app quits --------------------------------------------------------------

def sh_quote(s):
    s = str(s)
    if "\x00" in s:
        raise ValueError("NUL in path")
    return shlex.quote(s)


def ps_quote(s):
    """A PowerShell expression for the exact string s. Base64 has no quote, $, backtick or smart-quote characters, so
    nothing in a path can end the string or run code, and any Unicode survives (PowerShell 5 reads scripts as ANSI)."""
    s = str(s)
    if "\x00" in s:
        raise ValueError("NUL in path")
    return f"[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{base64.b64encode(s.encode('utf-8')).decode()}'))"


SH_BODY = r'''
log() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$1" >>"$LOG"; }
launch() { /usr/bin/open "$1" 2>>"$LOG" || ("$1/$EXE" </dev/null >/dev/null 2>&1 &); }
finish() { rm -f -- "$PENDING" "$0"; exit "$1"; }
log "waiting for ApiMan ($PID) to quit"
i=0
while kill -0 "$PID" 2>/dev/null; do
  i=$((i+1)); if [ "$i" -gt $((QUIT_WAIT*5)) ]; then log "ApiMan didn't quit; update not applied"; finish 1; fi
  sleep 0.2
done
if [ -L "$NEW" ] || [ ! -d "$NEW" ]; then log "the staged update is missing"; finish 1; fi
rm -rf -- "$OLD" "$FAILED"
if ! mv -- "$APP" "$OLD"; then log "couldn't move the old version aside; nothing changed"; launch "$APP"; finish 1; fi
if [ -e "$APP" ] || ! mv -- "$NEW" "$APP"; then
  log "couldn't move the new version in; restoring the old one"
  [ -e "$APP" ] || mv -- "$OLD" "$APP"
  launch "$APP"; finish 1
fi
rm -f -- "$MARKER"
log "starting $VER"
launch "$APP"
i=0
while [ "$i" -lt $((LAUNCH_WAIT*5)) ]; do
  if [ "$(cat -- "$MARKER" 2>/dev/null)" = "$VER" ]; then rm -rf -- "$OLD"; log "updated to $VER"; finish 0; fi
  i=$((i+1)); sleep 0.2
done
log "the new version didn't start; restoring the old one"
mv -- "$APP" "$FAILED" && mv -- "$OLD" "$APP"
launch "$APP"
rm -rf -- "$FAILED"
finish 1
'''

PS_BODY = r'''
$ErrorActionPreference = 'Stop'
function Log($m) { try { Add-Content -LiteralPath $LogFile -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $m) } catch {} }
function Launch($dir) {
  try {
    $psi = New-Object System.Diagnostics.ProcessStartInfo ([System.IO.Path]::Combine($dir, $Exe))
    $psi.WorkingDirectory = $dir; $psi.UseShellExecute = $true
    [void][System.Diagnostics.Process]::Start($psi)
  } catch { Log ("couldn't start " + $dir + ": " + $_) }
}
function Finish($code) {
  try { [System.IO.File]::Delete($Pending) } catch {}
  try { [System.IO.File]::Delete($PSCommandPath) } catch {}
  exit $code
}
function Remove-Tree($p) { if ([System.IO.Directory]::Exists($p)) { [System.IO.Directory]::Delete($p, $true) } }
function Move-Dir($a, $b) {
  for ($i = 0; $i -lt 25; $i++) {  # a virus scanner or the old process's last handles can hold files for a moment
    try { [System.IO.Directory]::Move($a, $b); return $true } catch { Start-Sleep -Milliseconds 400 }
  }
  Log ("couldn't move " + $a + ": " + $_)
  return $false
}
Log ("waiting for ApiMan (" + $AppPid + ") to quit")
try {
  $p = Get-Process -Id $AppPid -ErrorAction Stop
  if (-not $p.WaitForExit($QuitWait * 1000)) { Log "ApiMan didn't quit; update not applied"; Finish 1 }
} catch {}
if (-not [System.IO.Directory]::Exists($New)) { Log "the staged update is missing"; Finish 1 }
try { Remove-Tree $Old; Remove-Tree $Failed } catch { Log ("couldn't remove an old backup: " + $_) }
if (-not (Move-Dir $App $Old)) { Log "couldn't move the old version aside; nothing changed"; Launch $App; Finish 1 }
if ([System.IO.Directory]::Exists($App) -or -not (Move-Dir $New $App)) {
  Log "couldn't move the new version in; restoring the old one"
  if (-not [System.IO.Directory]::Exists($App)) { [void](Move-Dir $Old $App) }
  Launch $App; Finish 1
}
try { [System.IO.File]::Delete($Marker) } catch {}
Log ("starting " + $Ver)
Launch $App
for ($i = 0; $i -lt $LaunchWait * 5; $i++) {
  try { $got = [System.IO.File]::ReadAllText($Marker).Trim() } catch { $got = '' }
  if ($got -eq $Ver) {
    try { Remove-Tree $Old } catch { Log ("couldn't remove the backup: " + $_) }
    Log ("updated to " + $Ver); Finish 0
  }
  Start-Sleep -Milliseconds 200
}
Log "the new version didn't start; restoring the old one"
if (Move-Dir $App $Failed) { [void](Move-Dir $Old $App) }
Launch $App
try { Remove-Tree $Failed } catch {}
Finish 1
'''


def helper_script(platform, *, app, new, old, failed, marker, pending, log, exe_rel, version, pid,
                  launch_wait=LAUNCH_WAIT, quit_wait=QUIT_WAIT):
    """The helper's text. Every value is quoted by sh_quote / ps_quote into a fixed header; the body is constant."""
    if parse_version(version) is None:
        raise ValueError("bad version")
    pid, launch_wait, quit_wait = int(pid), int(launch_wait), int(quit_wait)
    if platform == "win32":
        vals = {"App": app, "New": new, "Old": old, "Failed": failed, "Marker": marker, "Pending": pending,
                "LogFile": log, "Exe": str(exe_rel), "Ver": version}
        head = "".join(f"${k} = {ps_quote(v)}\n" for k, v in vals.items())
        return ("# ApiMan update helper: written by ApiMan, runs once after it quits, then deletes itself.\n"
                + head + f"$AppPid = {pid}\n$LaunchWait = {launch_wait}\n$QuitWait = {quit_wait}\n" + PS_BODY)
    vals = {"APP": app, "NEW": new, "OLD": old, "FAILED": failed, "MARKER": marker, "PENDING": pending,
            "LOG": log, "EXE": Path(exe_rel).as_posix(), "VER": version}
    head = "".join(f"{k}={sh_quote(v)}\n" for k, v in vals.items())
    return ("#!/bin/sh\n# ApiMan update helper: written by ApiMan, runs once after it quits, then deletes itself.\n"
            + head + f"PID={pid}\nLAUNCH_WAIT={launch_wait}\nQUIT_WAIT={quit_wait}\n" + SH_BODY)


def helper_command(platform, script):
    if platform == "win32":
        ps = Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        return [str(ps), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(script)]
    return ["/bin/sh", str(script)]


def _clean_env():
    """Our environment minus PyInstaller's own variables, so the relaunched app starts as a fresh launch would."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("_PYI_", "_MEIPASS")) and k not in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH", "TCL_LIBRARY", "TK_LIBRARY")}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def spawn_helper(platform, script, cwd):
    """Starts the helper detached from us (it must outlive this process), with no console window on Windows."""
    common = dict(cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                  close_fds=True, env=_clean_env())
    if platform == "win32":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
        return subprocess.Popen(helper_command(platform, script), creationflags=flags, **common)
    return subprocess.Popen(helper_command(platform, script), start_new_session=True, **common)


# ---- the updater ----------------------------------------------------------------------------------------------------

class Updater:
    """One per app. Thread-safe; one operation at a time. The keyword arguments after `platform` exist for tests only
    (a local server instead of GitHub); production code passes none of them."""

    def __init__(self, current=None, *, executable=None, state_dir=None, platform=None, repo=REPO,
                 api_url=None, api_hosts=API_HOSTS, download_hosts=DOWNLOAD_HOSTS, insecure_http=False,
                 launch_wait=LAUNCH_WAIT, quit_wait=QUIT_WAIT):
        self.platform = platform or sys.platform
        self.repo = repo
        self.api_url = api_url or f"https://api.github.com/repos/{repo}/releases/latest"
        self.api_hosts, self.download_hosts, self.insecure_http = api_hosts, download_hosts, insecure_http
        self.launch_wait, self.quit_wait = launch_wait, quit_wait
        self.dir = Path(state_dir) if state_dir else default_state_dir(self.platform)
        cur = normalize(current) if current is not None else current_version()
        if executable is None and getattr(sys, "frozen", False):
            executable = sys.executable
        loc = install_location(executable, self.platform)
        self.root, self.exe_rel = loc if loc else (None, None)
        self.asset_name = ASSETS.get(self.platform)
        enabled = bool(parse_version(cur) and loc and self.asset_name)
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._release = None
        self._tree = self._work = None
        self._s = {"enabled": enabled, "current": cur, "latest": None, "notes": "", "url": self.releases_page,
                   "status": "idle", "progress": 0.0, "error": ""}

    @property
    def releases_page(self):
        return f"https://github.com/{self.repo}/releases/latest"

    def state(self):
        with self._lock:
            return dict(self._s)

    def _set(self, **kw):
        with self._lock:
            self._s.update(kw)

    def _begin(self, allowed, status):
        """Atomically move from one of `allowed` to `status`, or raise Busy."""
        with self._lock:
            if not self._s["enabled"]:
                raise Busy("updates aren't available in this copy of ApiMan")
            if self._s["status"] not in allowed:
                raise Busy(f"can't do that while the update is {self._s['status']}")
            prev = self._s["status"]
            self._s.update(status=status, error="")
            return prev

    def _manual(self, why):
        v = self._release["version"] if self._release else "the new version"
        return f"{why}. Download ApiMan {v} yourself from {self._s['url']} and replace the app."

    # -- check --

    def _cache_path(self):
        return self.dir / "check.json"

    def _load_cache(self):
        try:
            c = json.loads(self._cache_path().read_text("utf-8"))
            return c if isinstance(c, dict) else {}
        except (OSError, ValueError):
            return {}

    def due(self, now=None):
        c, now = self._load_cache(), now or time.time()
        if now < float(c.get("backoff_until") or 0):
            return False
        return now >= float(c.get("checked") or 0) + CHECK_EVERY and now >= float(c.get("failed") or 0) + RETRY_FAILED

    def _fetch_latest(self):
        """The latest release (trimmed API JSON) or None, from GitHub or the cache. Never raises."""
        _private_dir(self.dir)
        c, now = self._load_cache(), time.time()
        if now < float(c.get("backoff_until") or 0):
            return c.get("release")
        headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if c.get("etag") and "release" in c:
            headers["If-None-Match"] = str(c["etag"])
        try:
            with _opener(self.api_hosts, self.insecure_http).open(
                    urllib.request.Request(check_url(self.api_url, self.api_hosts, self.insecure_http), headers=headers),
                    timeout=CHECK_TIMEOUT) as r:
                body = r.read(MAX_API + 1)
                if len(body) > MAX_API:
                    raise ValueError("too big")
                c = {"etag": r.headers.get("ETag"), "release": _trim_release(json.loads(body)), "checked": now}
        except urllib.error.HTTPError as e:
            e.close()
            if e.code == 304:
                c.update(checked=now, failed=0)
            elif e.code == 404:  # no releases yet
                c = {"release": None, "checked": now}
            elif e.code in (403, 429):  # rate limited: wait as long as GitHub says, 1 hour if it doesn't
                wait = 3600
                try:
                    if e.headers.get("Retry-After"):
                        wait = int(e.headers["Retry-After"])
                    elif e.headers.get("X-RateLimit-Reset"):
                        wait = int(e.headers["X-RateLimit-Reset"]) - int(now)
                except ValueError:
                    pass
                c["backoff_until"] = now + min(max(wait, 60), 24 * 3600)
            else:
                c["failed"] = now
        except (OSError, ValueError, UpdateError, ssl.SSLError, AttributeError, TypeError):  # offline, proxy, bad JSON
            c["failed"] = now
        try:
            _write_private(self._cache_path(), json.dumps(c))
        except OSError:
            pass
        return c.get("release")

    def check(self, force=False):
        """Blocking check. Quiet: offline or any failure just means no update. Returns the state."""
        try:
            self._begin(("idle", "available", "error"), "checking")
        except Busy:
            return self.state()
        rel = None
        try:
            if force or self.due():
                raw = self._fetch_latest()
            else:
                raw = self._load_cache().get("release")
            rel = parse_release(raw, self.asset_name, self.repo, self.download_hosts, self.insecure_http) if raw else None
        except Exception:  # never let a check break the app
            rel = None
        with self._lock:
            if rel and is_newer(rel["version"], self._s["current"]):
                self._release = rel
                self._s.update(status="available", latest=rel["version"], notes=rel["notes"], url=rel["url"], progress=0.0)
            elif self._release:  # keep offering what we found before
                self._s.update(status="available")
            else:
                self._s.update(status="idle")
        return self.state()

    def maybe_check(self):
        """Starts a background check when one is due, else reads the last result from the cache (no network, so an update
        found earlier is offered right after a restart). Returns the state at once."""
        s = self.state()
        if s["enabled"] and s["status"] in ("idle", "available"):
            if self.due():
                threading.Thread(target=self.check, daemon=True, name="update-check").start()
            else:
                return self.check()
        return self.state()

    # -- download, verify, unpack --

    def download(self, install=True):
        """Starts downloading the update in the background; with install, goes on to stage it ("restart" when done)."""
        self._begin(("available", "error"), "downloading")
        if not self._release:
            self._set(status="idle")
            raise Busy("there's no update to download")
        problem = location_problem(self.root, self.platform)
        if problem:
            self._set(status="error", error=self._manual(problem))
            return self.state()
        self._cancel.clear()
        self._set(progress=0.0)
        threading.Thread(target=self._download_job, args=(install,), daemon=True, name="update-download").start()
        return self.state()

    def cancel(self):
        """Stops a download; the update is offered again."""
        self._cancel.set()
        return self.state()

    def _download_job(self, install):
        rel, work = self._release, None
        try:
            staging = _private_dir(_private_dir(self.dir) / "staging")
            work = Path(tempfile.mkdtemp(dir=staging, prefix="dl-"))
            zpath = work / rel["asset"]["name"]
            self._fetch_asset(rel["asset"], zpath)
            tree = safe_unpack(zpath, work / "unpacked")
            zpath.unlink()
            check_tree(tree, rel["version"], self.exe_rel, self.platform)
            self._tree, self._work = tree, work
            self._set(status="ready", progress=1.0)
        except Cancelled:
            work and _remove(work)
            self._set(status="available", progress=0.0)
            return
        except UpdateError as e:
            work and _remove(work)
            self._set(status="error", error=f"Couldn't download the update: {e}.", progress=0.0)
            return
        except Exception as e:  # network trouble mid-download, disk full...
            work and _remove(work)
            self._set(status="error", error=f"Couldn't download the update ({type(e).__name__}: {e}). Try again later.", progress=0.0)
            return
        if install:
            with self._lock:
                self._s.update(status="installing")
            self._install_job()

    def _fetch_asset(self, asset, dest):
        url = check_url(asset["download"], self.download_hosts, self.insecure_http)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/octet-stream"})
        h, n, size = hashlib.sha256(), 0, asset["size"]
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with _opener(self.download_hosts, self.insecure_http).open(req, timeout=DOWNLOAD_TIMEOUT) as r:
            check_url(r.geturl(), self.download_hosts, self.insecure_http)
            cl = r.headers.get("Content-Length")
            if cl is not None and cl.isdigit() and int(cl) != size:
                raise UpdateError("the download isn't the size GitHub lists")
            with os.fdopen(os.open(dest, flags, 0o600), "wb") as f:
                while chunk := r.read(1 << 16):
                    if self._cancel.is_set():
                        raise Cancelled()
                    n += len(chunk)
                    if n > size:
                        raise UpdateError("the download is bigger than GitHub lists")
                    h.update(chunk)
                    f.write(chunk)
                    self._set(progress=round(n / size, 4))
        if n != size:
            raise UpdateError("the download stopped early")
        if h.hexdigest() != asset["sha256"]:
            raise UpdateError("the download doesn't match GitHub's SHA-256 checksum; refused")

    # -- stage next to the app --

    def install(self):
        """Moves the verified update next to the installed app (background); "restart" when done."""
        self._begin(("ready",), "installing")
        threading.Thread(target=self._install_job, daemon=True, name="update-install").start()
        return self.state()

    def _install_job(self):
        new = siblings(self.root)[0]
        try:
            problem = location_problem(self.root, self.platform)
            if problem:
                raise PermissionError(errno.EACCES, problem)
            _remove(new)
            shutil.move(str(self._tree), str(new))  # a rename on the same disk, else a copy that keeps links and modes
            check_links(new)
            check_tree(new, self._release["version"], self.exe_rel, self.platform)
            _remove(self._work)
            self._set(status="restart", progress=1.0)
            return
        except OSError as e:
            denied = e.errno in (errno.EACCES, errno.EPERM, errno.EROFS)
            error = self._manual(problem if denied and problem else f"ApiMan can't write to {self.root.parent}" if denied
                                 else f"ApiMan couldn't copy the update next to itself in {self.root.parent} ({e})")
        except UpdateError as e:
            error = f"The update didn't check out: {e}."
        for p in (new, self._work):
            try:
                _remove(p)
            except (OSError, TypeError):
                pass
        self._set(status="error", error=error)

    # -- restart --

    def restart(self, pid=None):
        """Writes and starts the helper. The caller must then quit the app promptly (close the window / exit): the helper
        waits for this process (or pid, for tests) to exit, swaps, relaunches, and rolls back if the new one doesn't start."""
        with self._lock:
            if self._s["status"] != "restart":
                raise Busy("there's no installed update waiting for a restart")
        app = self.root
        new, old, failed = siblings(app)
        if not os.path.isdir(new) or os.path.islink(new):
            self._set(status="error", error="The staged update disappeared. Check for updates again.")
            raise Busy("staged update missing")
        d = _private_dir(self.dir)
        pending = d / "pending"
        try:
            fresh = time.time() - os.lstat(pending).st_mtime < PENDING_FRESH
        except FileNotFoundError:
            fresh = False
        if fresh:
            raise Busy("an update is already being applied")
        _write_private(pending, str(os.getpid()))
        ext = ".ps1" if self.platform == "win32" else ".sh"
        script = d / f"apply-update{ext}"
        text = helper_script(self.platform, app=app, new=new, old=old, failed=failed, marker=d / "started",
                             pending=pending, log=d / "update.log", exe_rel=self.exe_rel, version=self._release["version"],
                             pid=pid or os.getpid(), launch_wait=self.launch_wait, quit_wait=self.quit_wait)
        _remove(script)
        # utf-8-sig: Windows PowerShell 5 reads a script without a BOM as ANSI and would garble non-ASCII paths
        with os.fdopen(os.open(script, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o700), "w",
                       encoding="utf-8-sig" if self.platform == "win32" else "utf-8", newline="\n") as f:
            f.write(text)
        try:
            self._helper = spawn_helper(self.platform, script, d)  # kept: it outlives us; no wait
        except OSError as e:
            _remove(pending)
            self._set(status="error", error=self._manual(f"ApiMan couldn't start its update helper ({e})"))
            raise UpdateError(str(e))
        return self.state()


def on_startup(state_dir=None, executable=None, version=None, platform=None):
    """Call once early in the desktop app, after it knows it's the instance that serves (not a second launch).
    Tells a waiting update helper that this version started, and removes leftovers of an interrupted update."""
    platform = platform or sys.platform
    d = Path(state_dir) if state_dir else default_state_dir(platform)
    try:
        if not d.is_dir() or d.is_symlink():
            return
        pending = d / "pending"
        version = normalize(version) if version is not None else current_version()
        if os.path.lexists(pending):
            _write_private(d / "started", version)
            try:
                if time.time() - os.lstat(pending).st_mtime < PENDING_FRESH:
                    return  # the helper is still at work: it removes the backup itself
            except FileNotFoundError:
                pass
            _remove(pending)
        _remove(d / "staging")
        _remove(d / "started")
        if executable is None and getattr(sys, "frozen", False):
            executable = sys.executable
        loc = install_location(executable, platform)
        if loc:
            for p in siblings(loc[0]):
                _remove(p)
    except OSError:
        pass  # cleanup is best effort; nothing here may stop the app from starting
