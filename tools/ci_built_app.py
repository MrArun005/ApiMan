"""CI check: the built desktop app starts and serves the page, its modules and the API, and is an MCP server.

    python tools/ci_built_app.py      (after tools/build_desktop.py)

Starts the app PyInstaller built (dist/) with no window on a throwaway data folder, then fetches the page, every ES
module the page can import, and two API routes; then speaks MCP with it both ways an AI app would: over stdio
(`ApiMan mcp`, started with pipes, no Python and no repo involved) and over HTTP at /mcp. A build that left out a
file or a module fails here, not on a user's computer. Used by .github/workflows/desktop.yml on macOS and Windows.
"""
import json
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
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


META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}}
MIN_TOOLS = 9  # the tools ApiMan has always had; a build that lost backend/mcp/tools_*.py has fewer


def check_mcp(name, rpc):
    """initialize + tools/list as an older AI app does it, and server/discover + tools/list as the current protocol does."""
    init = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "ci", "version": "1"}}})
    if init["result"]["protocolVersion"] != "2025-06-18" or init["result"]["serverInfo"]["name"] != "apiman":
        raise SystemExit(f"MCP over {name}: unexpected initialize answer: {init}")
    rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
    legacy = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})["result"]["tools"]
    found = rpc({"jsonrpc": "2.0", "id": 3, "method": "server/discover", "params": {"_meta": META}})["result"]
    modern = rpc({"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {"_meta": META}})["result"]
    names = [t["name"] for t in modern["tools"]]
    if len(legacy) < MIN_TOOLS or [t["name"] for t in legacy] != names or "send_request" not in names or modern.get("resultType") != "complete":
        raise SystemExit(f"MCP over {name}: tools/list is wrong: {names}")
    call = rpc({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "list_collections", "arguments": {}, "_meta": META}})["result"]
    if call.get("isError"):
        raise SystemExit(f"MCP over {name}: list_collections failed: {call}")
    print(f"MCP over {name}: {len(names)} tools, protocol {found['supportedVersions'][0]} and initialize, server {found['_meta']['io.modelcontextprotocol/serverInfo']}")


def mcp_stdio(data):
    """`ApiMan mcp` started the way an AI app starts it: with pipes, no console, no window."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    p = subprocess.Popen([str(EXE), "mcp", "--data", data], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)

    def rpc(msg):
        p.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        p.stdin.flush()
        if "id" not in msg:
            return None
        line = p.stdout.readline()
        if not line:
            raise SystemExit(f"`{EXE.name} mcp` closed its output (exit code {p.poll()}): {p.stderr.read().decode('utf-8', 'replace')[-2000:]}")
        return json.loads(line.decode("utf-8"))
    try:
        check_mcp("stdio", rpc)
        p.stdin.close()
        if p.wait(30) != 0:
            raise SystemExit(f"`{EXE.name} mcp` exited with code {p.returncode} after its input closed")
    finally:
        if p.poll() is None:
            p.kill()


def mcp_http(token):
    info = json.loads(get("/api/mcp", token))
    session = {}

    def rpc(msg):
        meta = (msg.get("params") or {}).get("_meta")
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "Authorization": f"Bearer {info['http']['token']}",
                   **({"MCP-Protocol-Version": "2026-07-28", "Mcp-Method": msg["method"], **({"Mcp-Name": msg["params"]["name"]} if "name" in msg["params"] else {})} if meta else session)}
        req = urllib.request.Request(info["http"]["url"], data=json.dumps(msg).encode(), headers=headers)
        with urllib.request.urlopen(req, timeout=20) as r:
            if r.headers.get("Mcp-Session-Id"):
                session["Mcp-Session-Id"] = r.headers["Mcp-Session-Id"]
            body = r.read()
        return json.loads(body) if body else None
    check_mcp("HTTP", rpc)
    try:
        urllib.request.urlopen(urllib.request.Request(info["http"]["url"], data=b"{}", headers={"Content-Type": "application/json"}), timeout=10)
        raise SystemExit("MCP over HTTP answered a request that carried no token")
    except urllib.error.HTTPError as e:
        if e.code != 401:
            raise SystemExit(f"MCP over HTTP without a token: {e.code}, expected 401")
    listed = subprocess.run([str(EXE), "mcp-install", "--list", "--data", str(Path(info["stdio"]["args"][-1]) if "--data" in info["stdio"]["args"] else tempfile.gettempdir())],
                            capture_output=True, timeout=60)
    if listed.returncode != 0:
        raise SystemExit(f"`{EXE.name} mcp-install --list` exited with code {listed.returncode}: {listed.stderr.decode('utf-8', 'replace')[-1000:]}")
    if not Path(info["stdio"]["command"]).samefile(EXE) or info["stdio"]["args"][0] != "mcp":
        raise SystemExit(f"The built app tells AI apps to start {info['stdio']}, not itself")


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
        mcp_http(token)
        mcp_stdio(data)  # a second process on the same data folder, as when an AI app starts it while ApiMan is open
    finally:
        app.terminate()
        try:
            app.wait(15)
        except subprocess.TimeoutExpired:
            app.kill()
    print(f"PASS: the built app starts on {sys.platform}")


if __name__ == "__main__":
    main()
