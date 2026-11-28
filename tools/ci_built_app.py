"""CI check: the built desktop app starts and serves the page, its modules and the API.

    python tools/ci_built_app.py      (after tools/build_desktop.py)

Starts the app PyInstaller built (dist/) with no window on a throwaway data folder, then fetches the page, every ES
module the page can import, and two API routes. A build that left out a file or a module fails here, not on a user's
computer. Used by .github/workflows/desktop.yml on macOS and Windows.
"""
import json
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = 5588
BASE = f"http://127.0.0.1:{PORT}"
EXE = ROOT / "dist" / ("ApiMan.app/Contents/MacOS/ApiMan" if sys.platform == "darwin" else "ApiMan/ApiMan.exe" if sys.platform == "win32" else "ApiMan/ApiMan")


def get(path, token=None):
    req = urllib.request.Request(BASE + path, headers={"X-ApiMan-Token": token} if token else {})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.read()


def main():
    data = tempfile.mkdtemp(prefix="apiman-built-")
    app = subprocess.Popen([str(EXE), "--no-browser", "--no-window", "--port", str(PORT), "--data", data])
    try:
        for _ in range(120):
            try:
                page = get("/").decode()
                break
            except OSError:
                if app.poll() is not None:
                    raise SystemExit(f"The built app exited with code {app.returncode} before serving anything")
                time.sleep(0.5)
        else:
            raise SystemExit("The built app didn't start serving within 60 s")
        token = re.search(r'name="apiman-token" content="([^"]+)"', page).group(1)
        modules = sorted(p.name for p in (ROOT / "js").glob("*.js"))
        for name in modules:
            if not get(f"/js/{name}"):
                raise SystemExit(f"/js/{name} is empty in the built app")
        get("/app.css"), get("/vendor/codemirror.js")
        info = json.loads(get("/api/info", token))
        update = json.loads(get("/api/update", token))
        if not Path(info["dataDir"]).samefile(data):
            raise SystemExit(f"The built app uses {info['dataDir']}, not the folder it was given")
        print(f"Built app: page, {len(modules)} modules and the API answer; update state: {update}")
    finally:
        app.terminate()
        try:
            app.wait(15)
        except subprocess.TimeoutExpired:
            app.kill()
    print(f"PASS: the built app starts on {sys.platform}")


if __name__ == "__main__":
    main()
