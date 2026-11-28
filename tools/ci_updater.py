"""CI check: the in-app update, end to end, on this OS (macOS or Windows), with the real helper script.

    python tools/ci_updater.py

In a temp folder: a fake installed app at version 1.0.0 (macOS: Fake.app with a shell-script executable; Windows: a
folder with Fake.cmd), a fake 1.1.0 release zip and its API JSON served by a local server, then the real Updater:
check -> download -> verify -> unpack -> stage -> restart. A stand-in process plays the running app and quits; the
helper must swap the folders, launch the new version (which reports in through updater.on_startup, as the real app
does), and remove the backup. Then the same with a new version that never starts: the helper must roll back.
Exits 1 when anything doesn't pass. Used by test_updater.py and .github/workflows/desktop.yml.
"""
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import updater  # noqa: E402

PLATFORM = "win32" if sys.platform == "win32" else "darwin"
ASSET = updater.ASSETS[PLATFORM]


def fake_app_files(version, state_dir, launched, starts=True):
    """{relative path: (content, mode, is_link)} of a fake app. Its executable records that it ran and, like the real
    app, calls updater.on_startup (which tells the waiting helper this version started)."""
    py = (f"import sys; sys.path.insert(0, {str(ROOT)!r}); import updater; "
          f"updater.on_startup(state_dir={str(state_dir)!r}, version={version!r}, platform={PLATFORM!r})")
    if PLATFORM == "win32":
        exe = f'@echo off\r\necho {version}>"{launched}"\r\n' + (f'"{sys.executable}" -c "{py}"\r\n' if starts else "")
        return {"Fake/Fake.cmd": (exe, 0o755, False), "Fake/_internal/version.txt": (version, 0o644, False)}
    exe = f"#!/bin/sh\necho {version} > '{launched}'\n" + (f"'{sys.executable}' -c \"{py}\"\n" if starts else "")
    plist = ('<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict>'
             "<key>CFBundleExecutable</key><string>Fake</string><key>CFBundleIdentifier</key><string>dev.apiman.updater-test</string>"
             "<key>CFBundlePackageType</key><string>APPL</string><key>LSUIElement</key><true/></dict></plist>\n")
    return {"Fake.app/Contents/MacOS/Fake": (exe, 0o755, False), "Fake.app/Contents/Info.plist": (plist, 0o644, False),
            "Fake.app/Contents/Resources/version.txt": (version, 0o644, False),
            "Fake.app/Contents/Frameworks/version.txt": ("../Resources/version.txt", 0o755, True)}


def write_tree(base, files):
    for rel, (content, mode, link) in files.items():
        p = Path(base, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        if link:
            os.symlink(content, p)
        else:
            p.write_text(content, "utf-8", newline="")
            os.chmod(p, mode)


def write_zip(path, files):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for rel, (content, mode, link) in files.items():
            info = zipfile.ZipInfo(rel)
            info.create_system = 3
            info.external_attr = ((stat.S_IFLNK if link else stat.S_IFREG) | mode) << 16
            z.writestr(info, content)


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def serve(folder):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(folder)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def release_json(base, version, zpath):
    data = zpath.read_bytes()
    return {"tag_name": f"v{version}", "draft": False, "prerelease": False, "body": "Fixes.",
            "html_url": f"https://github.com/{updater.REPO}/releases/tag/v{version}",
            "assets": [{"name": ASSET, "state": "uploaded", "size": len(data), "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
                        "browser_download_url": f"{base}/{ASSET}"}]}


def wait_for(cond, seconds):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.2)
    return cond()


def scenario(tmp, new_starts):
    """One update attempt; returns a list of failures."""
    fails = []
    tmp = Path(tmp)
    install_dir, state, site = tmp / "Apps Folder (with spaces)", tmp / "state", tmp / "site"
    for d in (install_dir, site):
        d.mkdir()
    launched = tmp / "launched.txt"
    old_files = fake_app_files("1.0.0", state, launched)
    write_tree(install_dir, old_files)
    app_name = next(iter(old_files)).split("/")[0]
    app = install_dir / app_name
    exe = app / ("Fake.cmd" if PLATFORM == "win32" else "Contents/MacOS/Fake")
    zpath = site / ASSET
    write_zip(zpath, fake_app_files("1.1.0", state, launched, starts=new_starts))
    srv, u = serve(site), None
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        (site / "latest.json").write_text(json.dumps(release_json(base, "1.1.0", zpath)), "utf-8")
        hosts = {f"127.0.0.1:{srv.server_address[1]}"}
        u = updater.Updater("1.0.0", executable=exe, state_dir=state, platform=PLATFORM, api_url=f"{base}/latest.json",
                            api_hosts=hosts, download_hosts=hosts, insecure_http=True, launch_wait=6 if not new_starts else 60)
        s = u.check(force=True)
        if s["status"] != "available" or s["latest"] != "1.1.0":
            return [f"check: {s}"]
        u.download()
        if not wait_for(lambda: u.state()["status"] in ("restart", "error"), 30) or u.state()["status"] != "restart":
            return [f"download/install: {u.state()}"]
        new = updater.siblings(app)[0]
        if not new.is_dir():
            fails.append("staged copy missing next to the app")
        if PLATFORM == "darwin" and not os.access(new / "Contents/MacOS/Fake", os.X_OK):
            fails.append("staged executable lost its executable bit")
        stand_in = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])  # plays the running app
        u.restart(pid=stand_in.pid)
        time.sleep(1)
        if launched.exists():
            fails.append("the helper didn't wait for the app to quit")
        stand_in.kill()
        stand_in.wait()
        if not wait_for(lambda: launched.exists(), 30):
            return fails + ["nothing was launched", read_log(state)]
        launched_version = launched.read_text().strip()
        done = wait_for(lambda: not (state / "pending").exists(), 90)
        installed = (app / ("_internal" if PLATFORM == "win32" else "Contents/Resources") / "version.txt").read_text().strip()
        backup, failed = updater.siblings(app)[1], updater.siblings(app)[2]
        script = state / ("apply-update.ps1" if PLATFORM == "win32" else "apply-update.sh")
        if not done:
            fails.append("the helper didn't finish")
        if script.exists():
            fails.append("the helper didn't delete itself")
        if new.exists() or failed.exists():
            fails.append("a staged or failed copy was left next to the app")
        if new_starts:
            if launched_version != "1.1.0" or installed != "1.1.0":
                fails.append(f"expected 1.1.0 installed and launched, got installed {installed}, launched {launched_version}")
            if backup.exists():
                fails.append("the backup wasn't removed after the new version started")
            if "updated to 1.1.0" not in read_log(state):
                fails.append("log doesn't say updated")
        else:
            if installed != "1.0.0":
                fails.append(f"no rollback: installed is {installed}")
            if not wait_for(lambda: launched.read_text().strip() == "1.0.0", 10):
                fails.append("the old version wasn't relaunched after the rollback")
            if "restoring the old one" not in read_log(state):
                fails.append("log doesn't mention the rollback")
        if fails:
            fails.append(read_log(state))
        return fails
    finally:
        if u is not None and getattr(u, "_helper", None):
            try:
                u._helper.wait(30)
            except subprocess.TimeoutExpired:
                pass
        srv.shutdown()
        srv.server_close()


def read_log(state):
    try:
        return "helper log:\n" + (Path(state) / "update.log").read_text("utf-8", "replace")
    except OSError:
        return "(no helper log)"


def main():
    failures = []
    for new_starts in (True, False):
        with tempfile.TemporaryDirectory(prefix="apiman-upd-", ignore_cleanup_errors=True) as tmp:
            got = scenario(tmp, new_starts)
            label = "update" if new_starts else "rollback"
            print(f"{label}: {'ok' if not got else 'FAILED'}")
            failures += [f"{label}: {f}" for f in got]
    for f in failures:
        print(f)
    print("PASS: in-app update works on this OS" if not failures else "FAIL")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
