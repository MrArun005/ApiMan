"""Self-check for updater.py. Run: python3 test_updater.py  (stdlib only, no network beyond localhost).

APIMAN_LIVE_UPDATE=1 also runs a read-only check against the real GitHub API (downloads v1.4.1's asset for this OS).
"""
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import updater

sys.path.insert(0, str(Path(__file__).resolve().parent / "tools"))
import ci_updater  # noqa: E402

# Trimmed from the real GET https://api.github.com/repos/MrArun005/ApiMan/releases/latest (v1.4.1, Nov 2026)
V141 = json.loads(r'''{
 "url": "https://api.github.com/repos/MrArun005/ApiMan/releases/460408835",
 "html_url": "https://github.com/MrArun005/ApiMan/releases/tag/v1.4.1",
 "id": 460408835, "tag_name": "v1.4.1", "name": "v1.4.1", "draft": false, "prerelease": false, "immutable": false,
 "created_at": "2026-11-27T09:42:51Z", "published_at": "2026-11-27T09:47:47Z", "body": null,
 "assets": [
  {"url": "https://api.github.com/repos/MrArun005/ApiMan/releases/assets/799892104", "id": 799892104,
   "name": "ApiMan-macOS.zip", "label": "", "content_type": "application/zip", "state": "uploaded", "size": 11291018,
   "digest": "sha256:6c8c34c78c38696243dd1e7ac09dc9d2d388584021a69b1f8885fd9a283f17ae",
   "created_at": "2026-11-27T09:47:46Z", "updated_at": "2026-11-27T09:47:47Z",
   "browser_download_url": "https://github.com/MrArun005/ApiMan/releases/download/v1.4.1/ApiMan-macOS.zip"},
  {"url": "https://api.github.com/repos/MrArun005/ApiMan/releases/assets/799892111", "id": 799892111,
   "name": "ApiMan-Windows.zip", "label": "", "content_type": "application/zip", "state": "uploaded", "size": 13615191,
   "digest": "sha256:fc091098d3867604737c571fe2f7f3c6949bd60ff03e0fbf3f53bca48014987b",
   "created_at": "2026-11-27T09:47:46Z", "updated_at": "2026-11-27T09:47:47Z",
   "browser_download_url": "https://github.com/MrArun005/ApiMan/releases/download/v1.4.1/ApiMan-Windows.zip"}
 ]
}''')


def wait_for(cond, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


class Site(BaseHTTPRequestHandler):
    """A fake GitHub: routes maps a path to (status, headers, body); every hit is recorded."""
    routes = {}
    hits = []
    slow = False

    def do_GET(self):
        type(self).hits.append((self.path, dict(self.headers)))
        status, headers, body = type(self).routes.get(self.path, (404, {}, b"no"))
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            for i in range(0, len(body), 1024 if type(self).slow else len(body) or 1):
                self.wfile.write(body[i:i + (1024 if type(self).slow else len(body))])
                self.wfile.flush()
                time.sleep(0.01 if type(self).slow else 0)
        except (BrokenPipeError, ConnectionResetError):  # the updater hung up (cancel, refused redirect)
            pass

    def log_message(self, *a):
        pass


def site():
    handler = type("S", (Site,), {"routes": {}, "hits": [], "slow": False})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, handler, f"http://127.0.0.1:{srv.server_address[1]}", f"127.0.0.1:{srv.server_address[1]}"


def make_zip(entries):
    """entries: (name, content, mode) with mode an st_mode (S_IFLNK for links) or None."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content, mode in entries:
            info = zipfile.ZipInfo(name)
            if mode is not None:
                info.create_system = 3
                info.external_attr = mode << 16
            else:
                info.create_system = 0  # as Windows' Compress-Archive writes it
            z.writestr(info, content)
    return buf.getvalue()


class Versions(unittest.TestCase):
    def test_semver_order(self):
        order = ["1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-alpha.beta", "1.0.0-beta", "1.0.0-beta.2", "1.0.0-beta.11",
                 "1.0.0-rc.1", "1.0.0", "v1.0.1", "1.1.0", "1.10.0", "2.0.0"]
        keys = [updater.parse_version(v) for v in order]
        self.assertTrue(all(keys), keys)
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(set(keys)), len(keys))

    def test_newer_only(self):
        self.assertTrue(updater.is_newer("1.4.2", "1.4.1"))
        self.assertTrue(updater.is_newer("v1.5.0", "1.5.0-rc.2"))
        self.assertFalse(updater.is_newer("1.4.1", "v1.4.1"))
        self.assertFalse(updater.is_newer("1.4.1+build.7", "1.4.1"))
        self.assertFalse(updater.is_newer("1.4.0", "1.4.1"))
        self.assertFalse(updater.is_newer("9.9.9", "dev"))
        self.assertFalse(updater.is_newer("garbage", "1.0.0"))

    def test_rejects_malformed(self):
        for bad in ["", "dev", "1.2", "01.2.3", "1.2.3-", "1.2.3-01", "1.2.3.4", " v1.2.3 x", "1.2.3-a..b", None]:
            self.assertIsNone(updater.parse_version(bad), bad)
        self.assertEqual(updater.normalize("v1.4.1+abc"), "1.4.1")
        self.assertEqual(updater.normalize("1.5.0-rc.1"), "1.5.0-rc.1")
        self.assertEqual(updater.normalize("nope"), "dev")

    def test_source_checkout_is_dev(self):
        self.assertEqual(updater.current_version(), "dev")
        self.assertFalse(updater.Updater().state()["enabled"])


class Releases(unittest.TestCase):
    def test_real_response(self):
        mac = updater.parse_release(V141, "ApiMan-macOS.zip")
        self.assertEqual(mac["version"], "1.4.1")
        self.assertEqual(mac["asset"]["sha256"], "6c8c34c78c38696243dd1e7ac09dc9d2d388584021a69b1f8885fd9a283f17ae")
        self.assertEqual(mac["asset"]["size"], 11291018)
        self.assertEqual(mac["url"], "https://github.com/MrArun005/ApiMan/releases/tag/v1.4.1")
        self.assertEqual(mac["notes"], "")
        win = updater.parse_release(V141, "ApiMan-Windows.zip")
        self.assertTrue(win["asset"]["download"].endswith("/ApiMan-Windows.zip"))
        self.assertIsNone(updater.parse_release(V141, None))  # no asset for Linux

    def test_refusals(self):
        def variant(**kw):
            d = json.loads(json.dumps(V141))
            asset = kw.pop("asset", {})
            d.update(kw)
            d["assets"][0].update(asset)
            return updater.parse_release(d, "ApiMan-macOS.zip")
        self.assertIsNone(variant(draft=True))
        self.assertIsNone(variant(prerelease=True))
        self.assertIsNone(variant(tag_name="v1.5.0-rc.1"))
        self.assertIsNone(variant(tag_name="latest"))
        self.assertIsNone(variant(asset={"digest": None}))
        self.assertIsNone(variant(asset={"digest": "md5:abc"}))
        self.assertIsNone(variant(asset={"size": 10 ** 10}))
        self.assertIsNone(variant(asset={"state": "starter"}))
        self.assertIsNone(variant(asset={"browser_download_url": "https://evil.example/ApiMan-macOS.zip"}))
        self.assertIsNone(variant(asset={"browser_download_url": "http://github.com/x.zip"}))
        forged = variant(html_url="https://evil.example/", body="x" * 50000)
        self.assertEqual(forged["url"], "https://github.com/MrArun005/ApiMan/releases/latest")
        self.assertEqual(len(forged["notes"]), updater.MAX_NOTES)

    def test_check_url(self):
        ok = updater.check_url
        for good in ["https://github.com/a", "https://release-assets.githubusercontent.com/x?y=1",
                     "https://objects.githubusercontent.com:443/x", "https://GitHub.com/a"]:
            ok(good, updater.DOWNLOAD_HOSTS)
        for bad in ["http://github.com/a", "https://github.com.evil.com/a", "https://evil.com/github.com",
                    "https://user@github.com/a", "https://github.com:8443/a", "ftp://github.com/a", "file:///etc/passwd",
                    "https://api.github.com/a", "https://githubusercontent.com/a"]:
            with self.assertRaises(updater.UpdateError, msg=bad):
                ok(bad, updater.DOWNLOAD_HOSTS)


class Unpack(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def unpack(self, entries, **kw):
        z = self.tmp / "u.zip"
        z.write_bytes(make_zip(entries))
        return updater.safe_unpack(z, self.tmp / "out", **kw)

    def refused(self, entries, **kw):
        with self.assertRaises(updater.UpdateError):
            self.unpack(entries, **kw)
        self.assertFalse((self.tmp / "out").exists(), "a refused unpack must leave nothing behind")
        self.assertFalse((self.tmp / "escaped").exists())

    F, X, L, D = stat.S_IFREG | 0o644, stat.S_IFREG | 0o755, stat.S_IFLNK | 0o755, stat.S_IFDIR | 0o755

    def test_bundle_with_links_and_exec_bits(self):
        top = self.unpack([("A.app/", "", self.D), ("A.app/Contents/MacOS/A", "#!/bin/sh\n", self.X | 0o4000 | 0o022),
                           ("A.app/Contents/Resources/version.txt", "v2.0.0", self.F),
                           ("A.app/Contents/Frameworks/version.txt", "../Resources/version.txt", self.L),
                           ("A.app/Contents/Frameworks/Py.framework/Versions/3.12/Py", "bin", self.F),
                           ("A.app/Contents/Frameworks/Py.framework/Versions/Current", "3.12", self.L),
                           ("A.app/Contents/Frameworks/Py.framework/Py", "Versions/Current/Py", self.L),
                           ("A.app/Contents/Resources/Py", "../Frameworks/Py.framework/Py", self.L)])
        self.assertEqual(top.name, "A.app")
        mode = os.stat(top / "Contents/MacOS/A").st_mode & 0o7777
        self.assertEqual(mode, 0o755, "exec bits kept, setuid and group/world write dropped")
        self.assertEqual((top / "Contents/Frameworks/version.txt").read_text(), "v2.0.0")
        self.assertEqual((top / "Contents/Resources/Py").read_text(), "bin")  # a chain of links, all inside
        updater.check_tree(top, "2.0.0", Path("Contents/MacOS/A"))
        with self.assertRaises(updater.UpdateError):
            updater.check_tree(top, "2.0.1", Path("Contents/MacOS/A"))
        with self.assertRaises(updater.UpdateError):
            updater.check_tree(top, "2.0.0", Path("Contents/MacOS/B"))

    def test_slip_and_absolute(self):
        for name in ["A/../../escaped", "../escaped", "/tmp/escaped", "C:/escaped", "A\\..\\..\\escaped", "A/b:stream"]:
            with self.subTest(name=name):
                self.refused([("A/x", "1", self.F), (name, "pwned", self.F)])

    def test_link_escapes(self):
        self.refused([("A/x", "1", self.F), ("A/l", "../../escaped", self.L)])
        self.refused([("A/x", "1", self.F), ("A/l", "/etc/passwd", self.L)])
        self.refused([("A/x", "1", self.F), ("A/l", "..", self.L)])  # the top folder's parent
        # passes the lexical check, escapes only through the chain on disk
        self.refused([("A/a/x", "1", self.F), ("A/a/l1", "..", self.L), ("A/a/l2", "l1/..", self.L)])
        # writing through a link
        self.refused([("A/d", "/tmp", self.L), ("A/d/escaped", "pwned", self.F)])
        self.refused([("A/x", "1", self.F), ("A/l", "x", self.L)], allow_links=False)  # Windows: no links at all

    def test_bomb_and_shape(self):
        self.refused([("A/big", b"\0" * (2 << 20), self.F)], max_total=1 << 20)
        self.refused([(f"A/{i}", "", self.F) for i in range(30)], max_entries=20)
        self.refused([("A/x", "1", self.F), ("B/x", "1", self.F)])  # two top folders
        self.refused([("x", "1", self.F)])  # a loose file
        self.refused([("A/x", "1", self.F), ("A/X", "2", self.F)])  # same name on a case-insensitive disk
        z = self.tmp / "bad.zip"
        z.write_bytes(b"PK\x03\x04 not a zip")
        with self.assertRaises(updater.UpdateError):
            updater.safe_unpack(z, self.tmp / "out")

    def test_windows_zip_without_modes(self):
        top = self.unpack([("ApiMan/ApiMan.exe", "MZ", None), ("ApiMan/_internal/version.txt", "v1.0.0", None)])
        updater.check_tree(top, "1.0.0", Path("ApiMan.exe"), "win32")
        self.assertEqual(os.stat(top / "ApiMan.exe").st_mode & 0o777, 0o644)


class Helper(unittest.TestCase):
    NASTY = "/tmp/a b/it's \"q\" $(touch /tmp/pwned) `id` ; & | \\ \n ‘’ é %PATH% !x!"

    def script(self, platform, path):
        return updater.helper_script(platform, app=path, new=path + ".n", old=path + ".o", failed=path + ".f",
                                     marker=path + "m", pending=path + "p", log=path + "l", exe_rel=Path("Contents/MacOS/A"),
                                     version="1.2.3", pid=4242)

    def test_sh_quoting_round_trips(self):
        text = self.script("darwin", self.NASTY)
        head = text.split("PID=")[0]
        out = subprocess.run(["/bin/sh", "-c", head + 'printf "%s" "$APP"'], capture_output=True, text=True, timeout=10)
        self.assertEqual(out.stdout, self.NASTY)
        self.assertFalse(Path("/tmp/pwned").exists())
        self.assertIn("PID=4242\n", text)
        self.assertEqual(subprocess.run(["/bin/sh", "-n", "-c", text]).returncode, 0, "syntax")

    def test_ps_quoting(self):
        text = self.script("win32", self.NASTY)
        self.assertNotIn("touch", text)
        self.assertNotIn("it's", text)
        import base64
        import re
        m = re.search(r"\$App = \[Text\.Encoding\]::UTF8\.GetString\(\[Convert\]::FromBase64String\('([A-Za-z0-9+/=]+)'\)\)", text)
        self.assertEqual(base64.b64decode(m.group(1)).decode(), self.NASTY)
        self.assertIn("$AppPid = 4242\n", text)
        self.assertNotIn("$PID =", text)  # PowerShell's own automatic variable
        for literal in ("-Path ", "Rename-Item", "Move-Item", "Remove-Item", "Invoke-Expression", "iex "):
            self.assertNotIn(literal, text, "only .NET calls on exact paths, no wildcard-expanding cmdlets")
        with self.assertRaises(ValueError):
            updater.ps_quote("a\x00b")
        with self.assertRaises(ValueError):
            updater.helper_script("win32", app="a", new="b", old="c", failed="d", marker="e", pending="f", log="g",
                                  exe_rel="ApiMan.exe", version="1.0; rm -rf /", pid=1)

    def test_commands(self):
        self.assertEqual(updater.helper_command("darwin", "/x y/s.sh"), ["/bin/sh", "/x y/s.sh"])
        with mock.patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}):
            cmd = updater.helper_command("win32", r"C:\Users\A B\s.ps1")
        self.assertTrue(cmd[0].endswith("powershell.exe") and cmd[0].startswith("C:"))
        self.assertEqual(cmd[-2:], ["-File", r"C:\Users\A B\s.ps1"])
        self.assertIn("Hidden", cmd)
        with mock.patch.dict(os.environ, {"_PYI_APPLICATION_HOME_DIR": "x", "_MEIPASS2": "y", "HOME": "/h"}):
            env = updater._clean_env()
        self.assertNotIn("_PYI_APPLICATION_HOME_DIR", env)
        self.assertNotIn("_MEIPASS2", env)
        self.assertEqual(env["PYINSTALLER_RESET_ENVIRONMENT"], "1")

    def test_install_location(self):
        self.assertEqual(updater.install_location("/Applications/My Apps/ApiMan.app/Contents/MacOS/ApiMan", "darwin"),
                         (Path("/Applications/My Apps/ApiMan.app"), Path("Contents/MacOS/ApiMan")))
        self.assertIsNone(updater.install_location("/usr/local/bin/python3", "darwin"))
        self.assertIsNone(updater.install_location(None, "darwin"))
        root, rel = updater.install_location("/opt/Api Man/ApiMan.exe", "win32")  # path logic, separators aside
        self.assertEqual((root.name, rel), ("Api Man", Path("ApiMan.exe")))
        self.assertEqual([p.name for p in updater.siblings(Path("/A/ApiMan.app"))],
                         [".ApiMan.app.update", ".ApiMan.app.old", ".ApiMan.app.failed"])
        self.assertIn("read-only", updater.location_problem(Path("/private/var/folders/x/AppTranslocation/y/d/ApiMan.app"), "darwin"))


class StateMachine(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.srv, self.h, self.base, self.host = site()
        files = ci_updater.fake_app_files("1.0.0", self.tmp / "state", self.tmp / "launched")
        ci_updater.write_tree(self.tmp / "Apps", files)
        self.exe = self.tmp / "Apps/Fake.app/Contents/MacOS/Fake"
        self.zip = make_zip([("Fake.app/Contents/MacOS/Fake", "#!/bin/sh\n", stat.S_IFREG | 0o755),
                             ("Fake.app/Contents/Resources/version.txt", "v1.1.0", stat.S_IFREG | 0o644)])
        self.publish(self.zip)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def publish(self, data, digest=None, tag="v1.1.0", headers=None, asset="ApiMan-macOS.zip"):
        rel = {"tag_name": tag, "draft": False, "prerelease": False, "body": "Notes", "html_url": "https://github.com/MrArun005/ApiMan/releases/tag/" + tag,
               "assets": [{"name": asset, "state": "uploaded", "size": len(data),
                           "digest": "sha256:" + (digest or hashlib.sha256(data).hexdigest()), "browser_download_url": self.base + "/dl"}]}
        self.h.routes["/latest"] = (200, {"ETag": '"v1"', **(headers or {})}, json.dumps(rel).encode())
        self.h.routes["/dl"] = (200, {}, data)

    def updater(self, **kw):
        args = dict(executable=self.exe, state_dir=self.tmp / "state", platform="darwin", api_url=self.base + "/latest",
                    api_hosts={self.host}, download_hosts={self.host}, insecure_http=True)
        args.update(kw)
        return updater.Updater("1.0.0", **args)

    def settle(self, u):
        wait_for(lambda: u.state()["status"] not in ("checking", "downloading", "installing"))
        return u.state()

    def test_full_flow_to_restart(self):
        u = self.updater()
        self.assertEqual(u.state()["status"], "idle")
        with self.assertRaises(updater.Busy):
            u.download()
        s = u.check(force=True)
        self.assertEqual((s["status"], s["latest"], s["notes"], s["current"]), ("available", "1.1.0", "Notes", "1.0.0"))
        u.download()
        s = self.settle(u)
        self.assertEqual((s["status"], s["progress"], s["error"]), ("restart", 1.0, ""))
        staged = self.tmp / "Apps/.Fake.app.update"
        self.assertEqual((staged / "Contents/Resources/version.txt").read_text(), "v1.1.0")
        if os.name == "posix":
            self.assertEqual(os.stat(self.tmp / "state").st_mode & 0o777, 0o700)
            self.assertEqual(os.stat(self.tmp / "state/staging").st_mode & 0o777, 0o700)
        self.assertEqual(list((self.tmp / "state/staging").iterdir()), [], "download and unpack leave nothing behind")
        ua = [h for p, h in self.h.hits if p == "/latest"][0]
        self.assertEqual(ua.get("User-Agent"), "ApiMan-updater")
        self.assertFalse({"Cookie", "Authorization"} & set(ua), "the check sends nothing about the user")
        with self.assertRaises(updater.Busy):
            u.install()

    def test_digest_mismatch(self):
        self.publish(self.zip, digest="0" * 64)
        u = self.updater()
        u.check(force=True)
        u.download()
        s = self.settle(u)
        self.assertEqual(s["status"], "error")
        self.assertIn("SHA-256", s["error"])
        self.assertFalse((self.tmp / "Apps/.Fake.app.update").exists())
        self.assertEqual(list((self.tmp / "state/staging").iterdir()), [])

    def test_version_file_must_match_release(self):
        self.publish(self.zip, tag="v1.2.0")  # zip says 1.1.0
        u = self.updater()
        u.check(force=True)
        u.download()
        s = self.settle(u)
        self.assertEqual(s["status"], "error")
        self.assertIn("version", s["error"])

    def test_redirects_checked_every_hop(self):
        evil, eh, ebase, _ = site()
        try:
            eh.routes["/x"] = (200, {}, self.zip)
            self.h.routes["/hop"] = (302, {"Location": self.base + "/dl"}, b"")
            self.h.routes["/dl"] = (302, {"Location": ebase + "/x"}, b"")
            rel = json.loads(self.h.routes["/latest"][2])
            rel["assets"][0]["browser_download_url"] = self.base + "/hop"
            self.h.routes["/latest"] = (200, {}, json.dumps(rel).encode())
            u = self.updater()
            u.check(force=True)
            u.download()
            s = self.settle(u)
            self.assertEqual(s["status"], "error")
            self.assertIn("refused to download", s["error"])
            self.assertEqual(eh.hits, [], "the disallowed host is never contacted")
            self.assertEqual([p for p, _ in self.h.hits].count("/hop"), 1, "allowed hop followed")
        finally:
            evil.shutdown()
            evil.server_close()

    def test_older_or_equal_never_offered(self):
        for tag in ("v1.0.0", "v0.9.9", "v1.1.0-rc.1"):
            self.publish(self.zip, tag=tag)
            u = self.updater(state_dir=self.tmp / ("s" + tag))
            self.assertEqual(u.check(force=True)["status"], "idle", tag)

    def test_offline_is_quiet(self):
        u = self.updater(api_url="http://127.0.0.1:9/latest", api_hosts={"127.0.0.1:9"})
        s = u.check(force=True)
        self.assertEqual((s["status"], s["error"]), ("idle", ""))
        self.assertFalse(u.due(), "a failed check waits before retrying")

    def test_etag_and_rate_limit(self):
        u = self.updater()
        u.check(force=True)
        self.h.routes["/latest"] = (304, {}, b"")
        u2 = self.updater()  # a new start: the cached release is still offered after a 304
        self.assertEqual(u2.check(force=True)["latest"], "1.1.0")
        self.assertEqual(self.h.hits[-1][1].get("If-None-Match"), '"v1"')
        self.assertFalse(u2.due(), "checked recently")
        n = len(self.h.hits)
        self.assertEqual(self.updater().maybe_check()["status"], "available", "a new start offers the cached update")
        self.assertEqual(len(self.h.hits), n, "from the cache, without asking GitHub")
        self.h.routes["/latest"] = (403, {"Retry-After": "600"}, b"rate limited")
        u3 = self.updater()
        u3.check(force=True)
        n = len(self.h.hits)
        self.assertEqual(u3.check(force=True)["latest"], "1.1.0")
        self.assertEqual(len(self.h.hits), n, "backing off: GitHub isn't asked again")
        cache = json.loads((self.tmp / "state/check.json").read_text())
        self.assertGreater(cache["backoff_until"], time.time() + 500)

    def test_one_operation_at_a_time(self):
        self.h.slow = True
        self.publish(self.zip + b"\0" * 300000, digest="0" * 64)  # slow and big enough to overlap
        u = self.updater()
        u.check(force=True)
        results = []

        def go():
            try:
                u.download()
                results.append("ok")
            except updater.Busy:
                results.append("busy")
        threads = [threading.Thread(target=go) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(results), ["busy"] * 7 + ["ok"])
        self.assertEqual(u.check(force=True)["status"], "downloading", "a check doesn't interrupt a download")
        u.cancel()
        s = self.settle(u)
        self.assertEqual((s["status"], s["progress"]), ("available", 0.0))
        self.assertEqual(list((self.tmp / "state/staging").iterdir()), [])

    def test_not_writable_tells_user_to_download(self):
        u = self.updater()
        u.check(force=True)
        with mock.patch.object(updater, "location_problem", return_value="ApiMan can't write to /Applications"):
            s = u.download()
        self.assertEqual(s["status"], "error")
        self.assertIn("https://github.com/MrArun005/ApiMan/releases/tag/v1.1.0", s["error"])
        self.assertIn("can't write", s["error"])
        self.assertFalse(any(p == "/dl" for p, _ in self.h.hits), "nothing downloaded")

    def test_real_read_only_folder(self):
        if os.name != "posix" or os.geteuid() == 0:
            self.skipTest("needs a non-root POSIX user")
        u = self.updater()
        u.check(force=True)
        os.chmod(self.tmp / "Apps", 0o555)
        try:
            s = u.download()
        finally:
            os.chmod(self.tmp / "Apps", 0o755)
        self.assertEqual(s["status"], "error")
        self.assertIn("releases/tag/v1.1.0", s["error"])

    def test_windows_flow_writes_helper(self):
        """The Windows path on this machine: folder layout, staging next to the exe's folder, a BOM'd .ps1 with every
        path base64-quoted, started hidden through powershell.exe (the spawn itself is mocked here)."""
        app = self.tmp / "My Apps" / "ApiMan"
        app.mkdir(parents=True)
        (app / "ApiMan.exe").write_text("MZ")
        self.publish(make_zip([("ApiMan/ApiMan.exe", "MZ", None), ("ApiMan/_internal/version.txt", "v1.1.0", None)]),
                     asset="ApiMan-Windows.zip")
        u = self.updater(executable=app / "ApiMan.exe", platform="win32")
        u.check(force=True)
        u.download()
        s = self.settle(u)
        self.assertEqual(s["status"], "restart", s)
        self.assertTrue((self.tmp / "My Apps/.ApiMan.update/ApiMan.exe").is_file())
        with mock.patch.object(updater, "spawn_helper") as spawn:
            u.restart(pid=12345)
        script = self.tmp / "state/apply-update.ps1"
        raw = script.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM for Windows PowerShell 5")
        import base64
        self.assertIn(base64.b64encode(str(app.resolve()).encode()).decode(), raw.decode("utf-8-sig"))
        self.assertIn("$AppPid = 12345", raw.decode("utf-8-sig"))
        self.assertEqual(spawn.call_args[0][0], "win32")
        self.assertTrue((self.tmp / "state/pending").exists())
        with self.assertRaises(updater.Busy):  # a second restart while the first helper is fresh
            u.restart(pid=12345)

    def test_restart_refuses_without_staged_update(self):
        u = self.updater()
        with self.assertRaises(updater.Busy):
            u.restart()

    def test_startup_cleans_leftovers(self):
        state = self.tmp / "state"
        u = self.updater()
        u.check(force=True)
        u.download()
        self.settle(u)
        (self.tmp / "Apps/.Fake.app.old").mkdir()
        (state / "staging" / "dl-x").mkdir()
        (state / "pending").write_text("1")
        old = time.time() - 3600
        os.utime(state / "pending", (old, old))  # a helper that died long ago
        updater.on_startup(state, executable=self.exe, version="1.0.0", platform="darwin")
        for gone in ("Apps/.Fake.app.update", "Apps/.Fake.app.old", "state/staging", "state/pending", "state/started"):
            self.assertFalse((self.tmp / gone).exists(), gone)
        self.assertTrue(self.exe.exists())

    def test_startup_leaves_a_working_helper_alone(self):
        state = self.tmp / "state"
        updater._private_dir(state)
        (self.tmp / "Apps/.Fake.app.old").mkdir()
        (state / "pending").write_text("1")
        updater.on_startup(state, executable=self.exe, version="v1.1.0", platform="darwin")
        self.assertEqual((state / "started").read_text(), "1.1.0")
        self.assertTrue((self.tmp / "Apps/.Fake.app.old").exists())


@unittest.skipUnless(sys.platform == "darwin", "the real helper end to end runs on macOS here; tools/ci_updater.py runs it on Windows CI")
class EndToEnd(unittest.TestCase):
    def test_update_swaps_and_launches(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(ci_updater.scenario(tmp, new_starts=True), [])

    def test_rollback_when_new_version_does_not_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(ci_updater.scenario(tmp, new_starts=False), [])


@unittest.skipUnless(os.environ.get("APIMAN_LIVE_UPDATE") == "1", "set APIMAN_LIVE_UPDATE=1 for the live GitHub check")
class Live(unittest.TestCase):
    def test_real_github(self):
        """Read-only: GitHub's latest release, its asset for this OS downloaded, digest verified, unpacked, sanity-checked."""
        with tempfile.TemporaryDirectory() as tmp:
            u = updater.Updater("0.0.1", executable="/Applications/X/ApiMan.app/Contents/MacOS/ApiMan" if sys.platform == "darwin" else r"C:\X\ApiMan\ApiMan.exe",
                                state_dir=Path(tmp) / "state")
            s = u.check(force=True)
            print("\nlive check:", {k: s[k] for k in ("status", "latest", "url")})
            self.assertEqual(s["status"], "available")
            hops = []
            orig = updater._Redirects.redirect_request

            def spy(self_, req, fp, code, msg, headers, newurl):
                hops.append(updater.urllib.parse.urlsplit(newurl).hostname)
                return orig(self_, req, fp, code, msg, headers, newurl)
            dest = Path(tmp) / "dl.zip"
            with mock.patch.object(updater._Redirects, "redirect_request", spy):
                u._fetch_asset(u._release["asset"], dest)
            print("redirect hosts:", hops, "sha256 ok:", u._release["asset"]["sha256"])
            top = updater.safe_unpack(dest, Path(tmp) / "unpacked")
            try:
                updater.check_tree(top, u._release["version"], u.exe_rel)
                print("sanity: ok")
            except updater.UpdateError as e:
                print("sanity:", e)  # releases before the version stamp have no version.txt
            if sys.platform == "darwin":
                xattrs = subprocess.run(["xattr", "-r", str(top)], capture_output=True, text=True).stdout
                print("quarantine attributes on unpacked files:", "com.apple.quarantine" in xattrs)
                sig = subprocess.run(["codesign", "--verify", "--deep", "--strict", str(top)], capture_output=True, text=True)
                print("codesign --verify --deep:", sig.returncode, sig.stderr.strip()[:200])


if __name__ == "__main__":
    unittest.main(verbosity=1)
