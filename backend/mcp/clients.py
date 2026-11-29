"""Setting ApiMan up in AI apps: which are installed, whether ApiMan is already in each one's configuration, and
adding or removing its entry there in one step (docs/mcp.md → AI apps lists every path and where it is documented).

Each app is a Client: where its configuration file is on this system, the shape of a server entry in it, and what
else it offers (an install link, a command). Paths and formats come from each app's own documentation, never from
guesses: where the documentation names no file (LM Studio, Claude Code's user scope, Cline's editor extension),
ApiMan writes nothing and gives the app's own install link or command instead.

Nothing here reads the real home folder directly: every function takes an Env (home, platform, environment
variables), which tests replace with a fake one.
"""
import base64
import io
import json
import os
import shutil
import subprocess
import sys
import urllib.parse
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .. import instance
from . import configfiles, product
from .configfiles import ConfigError


@dataclass
class Env:
    """The system as the installers see it. Tests pass their own (a temporary home, any platform)."""
    home: Path = field(default_factory=Path.home)
    platform: str = sys.platform
    environ: dict = field(default_factory=lambda: dict(os.environ))
    which: object = shutil.which   # finds a program on PATH
    run: object = subprocess.run   # runs an app's own command-line tool

    @property
    def os(self):
        return "macos" if self.platform == "darwin" else "windows" if self.platform.startswith("win") else "linux"

    def appdata(self):
        """%APPDATA% on Windows (Roaming)."""
        return Path(self.environ.get("APPDATA") or self.home / "AppData" / "Roaming")

    def xdg(self):
        """$XDG_CONFIG_HOME, else ~/.config."""
        return Path(self.environ.get("XDG_CONFIG_HOME") or self.home / ".config")


DEFAULT_ENV = None  # tests put a fake Env here, so nothing ever reads or writes the real home folder


def _env(env):
    return env or DEFAULT_ENV or Env()


@dataclass
class Launch:
    """How an AI app reaches ApiMan: the stdio command, and the HTTP endpoint of the running app."""
    command: str
    args: list
    url: str = ""
    token: str = ""

    @property
    def bearer(self):
        return {"Authorization": f"Bearer {self.token}"}


@dataclass
class Client:
    id: str
    name: str
    docs: str                    # where the app documents its MCP configuration
    method: str                  # "file": ApiMan edits its config; "command": its own CLI; "link": its install link; "manual": instructions only
    path: object = None          # path(env) -> (file, the folder a link may not lead out of) for method "file"
    format: str = "json"         # "json" (JSONC is handled too) or "toml"
    key: tuple = ("mcpServers",)  # where server entries live in the file
    stdio: object = None         # stdio(launch) -> the entry
    http: object = None          # http(launch) -> the entry, where the app takes a static Authorization header
    seen: object = None          # seen(env) -> whether the app looks installed
    link: object = None          # link(launch) -> a one-click install URL
    note: str = ""               # what the user should know (restart the app, where to look)


def _plain(l):
    return {"command": l.command, "args": l.args}


def _b64(obj):
    return base64.b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode()


def _config_home(env, name_unix, name_win=None):
    """<config>/<name>: ~/.config (or $XDG_CONFIG_HOME) on macOS and Linux, %APPDATA% on Windows."""
    if env.os == "windows":
        return env.appdata() / (name_win or name_unix), env.appdata()
    base = env.xdg()
    return base / name_unix, base


def _claude_desktop(env):
    # macOS ~/Library/Application Support/Claude, Windows %APPDATA%\Claude, Linux $XDG_CONFIG_HOME/Claude or ~/.config/Claude
    if env.os == "macos":
        base = env.home / "Library" / "Application Support"
    elif env.os == "windows":
        base = env.appdata()
    else:
        base = env.xdg()
    return base / "Claude" / "claude_desktop_config.json", base


def _copilot(env):
    # $COPILOT_HOME/mcp-config.json, or ~/.copilot/mcp-config.json when COPILOT_HOME is unset
    home = env.environ.get("COPILOT_HOME")
    d = Path(home) if home else env.home / ".copilot"
    return d / "mcp-config.json", d if home else env.home


def _devin(env):
    d, base = _config_home(env, "devin")
    return d / "mcp_config.json", base


def _zed(env):
    # macOS ~/.config/zed, Linux $XDG_CONFIG_HOME/zed or ~/.config/zed, Windows %APPDATA%\Zed
    if env.os == "windows":
        return env.appdata() / "Zed" / "settings.json", env.appdata()
    base = env.xdg() if env.os == "linux" else env.home / ".config"
    return base / "zed" / "settings.json", base


def _in_home(*parts):
    return lambda env: (env.home.joinpath(*parts), env.home)


def _cline(env):
    override = env.environ.get("CLINE_MCP_SETTINGS_PATH")
    if override:
        return Path(override), Path(override).parent
    return env.home / ".cline" / "data" / "settings" / "cline_mcp_settings.json", env.home


def _exists(*paths):
    return lambda env: any(p(env).exists() for p in paths)


CLIENTS = [
    Client("claude-desktop", "Claude Desktop", "https://modelcontextprotocol.io/docs/develop/connect-local-servers", "file",
           path=_claude_desktop, stdio=_plain, seen=lambda env: _claude_desktop(env)[0].parent.is_dir(),
           note="Quit Claude Desktop completely and open it again: ApiMan then shows under Connectors."),
    Client("claude-code", "Claude Code", "https://code.claude.com/docs/en/mcp", "command",
           stdio=lambda l: {"type": "stdio", "command": l.command, "args": l.args},
           http=lambda l: {"type": "http", "url": l.url, "headers": l.bearer},
           seen=lambda env: bool(env.which("claude")) or _claude_code_file(env).exists() or (env.home / ".claude").is_dir(),
           note="Added for every project (user scope). In a session, /mcp shows it."),
    Client("cursor", "Cursor", "https://cursor.com/docs/context/mcp", "file",
           path=_in_home(".cursor", "mcp.json"), stdio=lambda l: {"type": "stdio", "command": l.command, "args": l.args},
           http=lambda l: {"url": l.url, "headers": l.bearer}, seen=lambda env: (env.home / ".cursor").is_dir(),
           link=lambda l: "cursor://anysphere.cursor-deeplink/mcp/install?" + urllib.parse.urlencode({"name": product.ENTRY_KEY, "config": _b64(_plain(l))}),
           note="Cursor picks it up at once: Settings → MCP shows ApiMan."),
    Client("vscode", "VS Code (GitHub Copilot)", "https://code.visualstudio.com/docs/copilot/reference/mcp-configuration", "file",
           path=_copilot, stdio=lambda l: {"type": "stdio", "command": l.command, "args": l.args, "tools": ["*"]},
           http=lambda l: {"type": "http", "url": l.url, "headers": l.bearer, "tools": ["*"]},
           seen=lambda env: _copilot(env)[0].parent.is_dir() or bool(env.which("code")) or bool(env.which("copilot")),
           note="This is Copilot's own configuration, also read by the GitHub Copilot CLI. In VS Code: Chat → Open Customizations → MCP Servers."),
    Client("windsurf", "Windsurf / Devin Desktop", "https://docs.devin.ai/windsurf/plugins/cascade/mcp", "file",
           path=_devin, stdio=_plain, http=lambda l: {"serverUrl": l.url, "headers": l.bearer},
           seen=lambda env: _devin(env)[0].parent.is_dir() or (env.home / ".codeium" / "windsurf").is_dir(),
           note="In Cascade's MCP menu, refresh the servers."),
    Client("zed", "Zed", "https://zed.dev/docs/ai/mcp", "file", path=_zed, key=("context_servers",),
           stdio=lambda l: {"command": l.command, "args": l.args, "env": {}}, http=lambda l: {"url": l.url, "headers": l.bearer},
           seen=lambda env: _zed(env)[0].parent.is_dir(), note="Zed reloads its settings at once: Settings → AI → MCP Servers."),
    Client("gemini-cli", "Gemini CLI", "https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md", "file",
           path=_in_home(".gemini", "settings.json"), stdio=_plain, http=lambda l: {"httpUrl": l.url, "headers": l.bearer},
           seen=lambda env: (env.home / ".gemini").is_dir() or bool(env.which("gemini")), note="In Gemini CLI, /mcp lists it."),
    Client("codex", "OpenAI Codex CLI", "https://developers.openai.com/codex/mcp", "file", format="toml", key=("mcp_servers",),
           path=_in_home(".codex", "config.toml"), stdio=_plain, http=lambda l: {"url": l.url, "http_headers": l.bearer},
           seen=lambda env: (env.home / ".codex").is_dir() or bool(env.which("codex")), note="Start a new Codex session; /mcp lists it."),
    Client("lm-studio", "LM Studio", "https://lmstudio.ai/docs/app/mcp", "link", stdio=_plain, http=lambda l: {"url": l.url, "headers": l.bearer},
           seen=lambda env: (env.home / ".lmstudio").is_dir(),
           link=lambda l: "lmstudio://add_mcp?" + urllib.parse.urlencode({"name": product.ENTRY_KEY, "config": _b64(_plain(l))}),
           note="LM Studio documents no file path for its mcp.json, so ApiMan doesn't write it: use the link, or Program → Install → Edit mcp.json and paste the entry."),
    Client("cline", "Cline", "https://docs.cline.bot/mcp/configuring-mcp-servers", "file", path=_cline,
           stdio=lambda l: {"command": l.command, "args": l.args, "disabled": False, "autoApprove": []},
           http=lambda l: {"type": "streamableHttp", "url": l.url, "headers": l.bearer, "disabled": False, "autoApprove": []},
           seen=lambda env: (env.home / ".cline").is_dir() or bool(env.which("cline")),
           note="This is the Cline CLI's file. In the editor extension: MCP Servers → Configure → Configure MCP Servers, and paste the entry."),
    Client("chatgpt", "ChatGPT", "https://platform.openai.com/docs/mcp", "manual", seen=lambda env: False,
           note="ChatGPT connects only to MCP servers on a public HTTPS address, from OpenAI's servers. ApiMan listens on this computer only and is not "
                "reachable from there, on purpose: it can send requests into your network. Use an app that runs on this computer instead."),
]
BY_ID = {c.id: c for c in CLIENTS}


def launch(root, port=None, token="", env=None):
    """How to reach ApiMan from here: the stdio command (with --data only when this isn't the default folder), and
    the running app's HTTP endpoint when its port is known."""
    try:
        default = Path(root).resolve() == Path(instance.desktop_data_dir()).resolve()
    except OSError:
        default = False
    command, args = product.stdio_command(None if default else root)
    return Launch(command, args, f"http://127.0.0.1:{port}{product.HTTP_PATH}" if port else "", token or "")


def _entry(client, l, transport):
    if transport == "http":
        if not client.http:
            raise ValueError(f"{client.name} is set up with ApiMan's command, not over HTTP.")
        if not l.url or not l.token:
            raise ValueError("HTTP needs ApiMan running: open the app and try again.")
        return client.http(l)
    return client.stdio(l) if client.stdio else None


def _snippet(client, entry):
    if entry is None:
        return ""
    if client.format == "toml":
        return configfiles._toml_block(client.key[0], product.ENTRY_KEY, entry)
    doc = {product.ENTRY_KEY: entry}
    for k in reversed(client.key):
        doc = {k: doc}
    return json.dumps(doc, indent=2)


def _current(client, env):
    """(path, base, the entry now in the file or None, error text or None) for a file client."""
    path, base = client.path(env)
    try:
        text = configfiles.read(path, base)
        if not text.strip():
            return path, base, None, None
        if client.format == "toml":
            return path, base, configfiles.toml_get(text, client.key[0], product.ENTRY_KEY), None
        return path, base, configfiles.jsonc_get(text, [*client.key, product.ENTRY_KEY]), None
    except (ConfigError, ValueError, OSError) as e:
        return path, base, None, str(e) if isinstance(e, ConfigError) else f"{path} can't be read as {client.format.upper()}: {e}"


def _claude_code_command(client, l, transport, remove=False):
    if remove:
        return ["claude", "mcp", "remove", product.ENTRY_KEY, "--scope", "user"]
    return ["claude", "mcp", "add-json", product.ENTRY_KEY, json.dumps(_entry(client, l, transport), separators=(",", ":")), "--scope", "user"]


def _shell(argv):
    import shlex
    return " ".join(shlex.quote(a) for a in argv)


def _claude_code_file(env):
    """Claude Code's own state file: ~/.claude.json, or inside $CLAUDE_CONFIG_DIR when that is set."""
    custom = env.environ.get("CLAUDE_CONFIG_DIR")
    return Path(custom) / ".claude.json" if custom else env.home / ".claude.json"


def _claude_code_entry(env):
    """ApiMan's user-scope entry as Claude Code keeps it (read only: the file is Claude Code's own to write)."""
    try:
        doc = json.loads(_claude_code_file(env).read_text("utf-8"))
        hit = (doc.get("mcpServers") or {}).get(product.ENTRY_KEY)
        return hit if isinstance(hit, dict) else None
    except (OSError, ValueError, AttributeError):
        return None


def describe(client, root, port=None, token="", env=None):
    """One app's state for the page: installed, configured, up to date, and what installing would do."""
    env = _env(env)
    l = launch(root, port, token, env)
    out = {"id": client.id, "name": client.name, "method": client.method, "docs": client.docs, "note": client.note,
           "installed": bool(client.seen(env)) if client.seen else False, "configured": False, "upToDate": False,
           "transports": [t for t, f in (("stdio", client.stdio), ("http", client.http)) if f]}
    stdio = client.stdio(l) if client.stdio else None
    if stdio is not None:
        out["snippet"] = _snippet(client, stdio)
    if client.http and l.url and l.token:
        out["httpSnippet"] = _snippet(client, client.http(l))
    if client.link:
        out["link"] = client.link(l)
    if client.method == "file":
        path, _, current, problem = _current(client, env)
        out.update(path=str(path), configured=current is not None, transport="http" if current and any(k in current for k in ("url", "serverUrl", "httpUrl")) else "stdio" if current else None,
                   upToDate=current is not None and current in (stdio, client.http(l) if client.http and l.url and l.token else None))
        if problem:
            out["problem"] = problem
    elif client.method == "command":
        current = _claude_code_entry(env)
        out.update(configured=current is not None, upToDate=current is not None and {k: v for k, v in current.items() if k != "type"} == {k: v for k, v in stdio.items() if k != "type"},
                   command=_shell(_claude_code_command(client, l, "stdio")), available=bool(env.which("claude")))
    return out


def status(root, port=None, token="", env=None):
    return [describe(c, root, port, token, env) for c in CLIENTS]


def _client(client_id):
    c = BY_ID.get(str(client_id))
    if not c:
        raise ValueError(f"Unknown AI app {client_id!r}. Known: {', '.join(BY_ID)}.")
    return c


def install(client_id, root, port=None, token="", transport=None, env=None):
    """Adds (or updates) ApiMan's entry in the app's configuration. Returns the app's new state, with `changed`
    (False when the file already said this: nothing is written) and `backup` (the original, kept once)."""
    client, env = _client(client_id), _env(env)
    transport = transport or "stdio"
    if transport not in ("stdio", "http"):
        raise ValueError('transport is "stdio" or "http".')
    l = launch(root, port, token, env)
    changed, backup = False, None
    if client.method == "file":
        entry = _entry(client, l, transport)
        path, base = client.path(env)
        try:
            old = configfiles.read(path, base)
            new = (configfiles.toml_set(old, client.key[0], product.ENTRY_KEY, entry) if client.format == "toml"
                   else configfiles.jsonc_set(old, [*client.key, product.ENTRY_KEY], entry))
            if new != old:
                backup = configfiles.write(path, base, new)
                changed = True
        except ValueError as e:
            raise ValueError(str(e) if isinstance(e, ConfigError) else f"{path} is not valid {client.format.upper()} ({e}). Fix it, or add ApiMan's entry by hand.") from None
    elif client.method == "command":
        if not env.which("claude"):
            raise ValueError("The `claude` command isn't on this computer's PATH. Run this where Claude Code is installed: " + _shell(_claude_code_command(client, l, transport)))
        if _claude_code_entry(env) is not None:  # add-json refuses a name that exists: replace it
            env.run(_claude_code_command(client, l, transport, remove=True), capture_output=True, text=True, timeout=30)
        res = env.run(_claude_code_command(client, l, transport), capture_output=True, text=True, timeout=30)
        if res.returncode != 0:
            raise ValueError(f"Claude Code said: {(res.stderr or res.stdout or '').strip()[:400] or 'exit code ' + str(res.returncode)}")
        changed = True
    else:
        raise ValueError(f"ApiMan can't write {client.name}'s configuration. {client.note}")
    return {**describe(client, root, port, token, env), "changed": changed, "backup": backup}


def uninstall(client_id, root, env=None):
    """Removes ApiMan's entry from the app's configuration (other servers stay as they are)."""
    client, env = _client(client_id), _env(env)
    changed, backup = False, None
    if client.method == "file":
        path, base = client.path(env)
        try:
            old = configfiles.read(path, base)
            new = (configfiles.toml_remove(old, client.key[0], product.ENTRY_KEY) if client.format == "toml"
                   else configfiles.jsonc_remove(old, [*client.key, product.ENTRY_KEY]))
            if new != old:
                backup = configfiles.write(path, base, new)
                changed = True
        except ValueError as e:
            raise ValueError(str(e) if isinstance(e, ConfigError) else f"{path} is not valid {client.format.upper()} ({e}).") from None
    elif client.method == "command":
        if not env.which("claude"):
            raise ValueError("The `claude` command isn't on this computer's PATH. Run: " + _shell(_claude_code_command(client, None, "stdio", remove=True)))
        if _claude_code_entry(env) is not None:
            res = env.run(_claude_code_command(client, None, "stdio", remove=True), capture_output=True, text=True, timeout=30)
            if res.returncode != 0:
                raise ValueError(f"Claude Code said: {(res.stderr or res.stdout or '').strip()[:400]}")
            changed = True
    else:
        raise ValueError(f"ApiMan wrote nothing to {client.name}: remove it in the app itself.")
    return {**describe(client, root, env=env), "changed": changed, "backup": backup}


# ---------------------------------------------------------------- Claude Desktop extension (.mcpb)
LAUNCHER_JS = """// Starts ApiMan's MCP server and connects it to Claude Desktop. Made by ApiMan (Connect an AI app).
const { spawn } = require("node:child_process");
const [command, ...args] = JSON.parse(process.env.APIMAN_MCP_COMMAND);
const child = spawn(command, args, { stdio: "inherit", windowsHide: true });
child.on("exit", (code) => process.exit(code ?? 0));
child.on("error", (e) => { console.error(`ApiMan could not be started (${command}): ${e.message}`); process.exit(1); });
process.on("SIGTERM", () => child.kill());
"""


def claude_bundle(root):
    """A Claude Desktop extension (.mcpb: a zip with manifest.json) that starts this ApiMan's MCP server. It holds
    no copy of ApiMan, only where this one is installed, so it is made on this computer for this computer."""
    l = launch(root)
    manifest = {"manifest_version": "0.3", "name": product.ENTRY_KEY, "display_name": product.PRODUCT, "version": product.version().replace("-dev", ""),
                "description": "Use your ApiMan collections, environments and Robot Framework tests from Claude.",
                "author": {"name": product.PRODUCT},
                "server": {"type": "node", "entry_point": "server/index.js",
                           "mcp_config": {"command": "node", "args": ["${__dirname}/server/index.js"],
                                          "env": {"APIMAN_MCP_COMMAND": json.dumps([l.command, *l.args])}}},
                "tools_generated": True, "prompts_generated": True,
                "compatibility": {"platforms": ["darwin", "win32", "linux"]}}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, indent=2))
        z.writestr("server/index.js", LAUNCHER_JS)
    return f"{product.PRODUCT}.mcpb", buf.getvalue()


# ---------------------------------------------------------------- `ApiMan mcp-install <app>`
def cli(argv=None, env=None, out=None):
    import argparse
    out = out or sys.stdout
    ap = argparse.ArgumentParser(prog=f"{product.BINARY} mcp-install", description=f"Set {product.PRODUCT} up as an MCP server in an AI app")
    ap.add_argument("client", nargs="?", help="one of: " + ", ".join(BY_ID) + ", or all (every installed app ApiMan can write to)")
    ap.add_argument("--list", action="store_true", help="show the AI apps found here and whether ApiMan is set up in each")
    ap.add_argument("--uninstall", action="store_true", help="remove ApiMan from the app instead")
    ap.add_argument("--data", default=None, help="ApiMan's data folder (default: the desktop app's)")
    ap.add_argument("--http", action="store_true", help="connect over HTTP to the running app instead of starting `mcp` (needs ApiMan open)")
    args = ap.parse_args(argv)
    env = _env(env)
    root = Path(args.data).expanduser().resolve() if args.data else Path(instance.desktop_data_dir())
    port, token = None, ""
    if args.http:
        from . import http  # the token is the HTTP transport's
        port, token = instance.instance_port(root), http.token()
        if not port:
            print(f"{product.PRODUCT} isn't running on {root}: open it first, or leave out --http.", file=out)
            return 1
    if args.list or not args.client:
        for s in status(root, port, token, env):
            state = "set up" if s["upToDate"] else "set up (older entry)" if s["configured"] else "not set up"
            print(f"{s['id']:<16} {s['name']:<26} {'found' if s['installed'] else 'not found':<10} {state}" + (f"   {s['path']}" if s.get("path") else ""), file=out)
        return 0
    targets = [c.id for c in CLIENTS if c.method in ("file", "command") and c.seen(env)] if args.client == "all" else [args.client]
    if not targets:
        print("No AI app ApiMan can set up was found on this computer.", file=out)
        return 1
    code = 0
    for cid in targets:
        try:
            r = uninstall(cid, root, env) if args.uninstall else install(cid, root, port, token, "http" if args.http else "stdio", env)
            what = ("removed from" if r["changed"] else "wasn't in") if args.uninstall else ("added to" if r["changed"] else "already in")
            print(f"{product.PRODUCT} {what} {r['name']}" + (f" ({r['path']})" if r.get("path") else "") + (f". Backup: {r['backup']}" if r.get("backup") else "")
                  + (f"\n  {r['note']}" if r.get("note") and not args.uninstall else ""), file=out)
        except ValueError as e:
            c = BY_ID.get(cid)
            print(f"{c.name if c else cid}: {e}", file=out)
            if c and c.link and not args.uninstall:
                print(f"  Install link: {c.link(launch(root, port, token, env))}", file=out)
            code = 1
    return code
