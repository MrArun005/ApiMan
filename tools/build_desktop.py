"""Builds the ApiMan desktop app with PyInstaller: dist/ApiMan.app (macOS) or dist/ApiMan/ApiMan.exe (Windows, Linux).

    python3 -m pip install pyinstaller pillow pywebview && python3 tools/build_desktop.py
    (Pillow turns tools/icon.png into the app icon; pywebview gives it a native window)

The app is server.py (with the backend/ package it imports, found by PyInstaller's analysis) plus the page files and desktop.py: a standalone app with its own native window (WebKit on
macOS, Edge WebView2 on Windows), no browser needed. It keeps data in ~/ApiMan and quits when the window closes. The same executable is the MCP server: `ApiMan mcp` (backend/mcp/). Robot Framework isn't bundled: a project's own .venv, <data>/.venv-robot or python3 runs it.
"""
import os
import sys
import tempfile
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import updater  # noqa: E402

DATA = ["index.html", "js", "app.css", "oauth-callback.html", "robot_listener.py", "fonts", "vendor"]  # js: the page's ES modules
# The app's own version, for in-app updates: CI sets APIMAN_VERSION to the release tag (vX.Y.Z). Anything else builds
# "dev", which never updates itself.
VERSION = os.environ.get("APIMAN_VERSION", "").strip()
VERSION = VERSION if updater.parse_version(VERSION) else "dev"
STAMP = Path(tempfile.mkdtemp(prefix="apiman-version-")) / "version.txt"
STAMP.write_text(VERSION, "utf-8")
# The release's commit, so monitors can pin the CI job to exactly this release (backend/monitors.py apiman_pin()).
COMMIT = STAMP.with_name("commit.txt")
COMMIT.write_text(os.environ.get("APIMAN_COMMIT", "").strip() if VERSION != "dev" else "", "utf-8")
print(f"ApiMan version: {VERSION}")

# Code signing on macOS (docs/signing.md): CI sets APIMAN_CODESIGN_IDENTITY to a "Developer ID Application: …" identity
# when the repository has a certificate. PyInstaller then signs every binary in the bundle with the hardened runtime and
# a timestamp, which notarisation needs. Without it the build is ad-hoc signed, as before.
IDENTITY = os.environ.get("APIMAN_CODESIGN_IDENTITY", "").strip() if sys.platform == "darwin" else ""
print(f"Code signing: {IDENTITY or 'none (ad-hoc)'}")

PyInstaller.__main__.run([
    str(ROOT / "server.py"),
    "--name", "ApiMan",
    "--windowed",  # no console window; server.py sends print() nowhere when there's no stdout
    "--onedir",    # starts at once (onefile unpacks itself on every launch)
    "--noconfirm", "--clean",
    "--icon", str(ROOT / "tools" / "icon.png"),
    "--collect-submodules", "backend.mcp",  # MCP tool modules (backend/mcp/tools_*.py) are found by name at run time, not by an import
    "--hidden-import", "desktop",  # imported only in the desktop app (server.py falls back to a browser without it)  # ApiMan's logo (the one in the app's header), not PyInstaller's default
    "--distpath", str(ROOT / "dist"), "--workpath", str(ROOT / "build"), "--specpath", str(ROOT / "build"),
    *[a for f in DATA for a in ("--add-data", f"{ROOT / f}{':'}{'.' if (ROOT / f).is_file() else f}")],
    "--add-data", f"{STAMP}:.",  # read by updater.current_version() from sys._MEIPASS
    "--add-data", f"{COMMIT}:.",
    *(["--osx-bundle-identifier", "dev.apiman.desktop"] if sys.platform == "darwin" else []),
    *(["--codesign-identity", IDENTITY, "--osx-entitlements-file", str(ROOT / "tools" / "entitlements.plist")] if IDENTITY else []),
])
