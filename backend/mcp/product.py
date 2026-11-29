"""The names ApiMan goes by towards AI apps, in one place: a rename of the product changes this file only."""
import sys
from pathlib import Path

import updater

from ..config import FROZEN, HERE

PRODUCT = "ApiMan"            # shown to people: the server's title, the name in an AI app's list
SERVER_NAME = "apiman"        # serverInfo.name
ENTRY_KEY = "apiman"          # the key of ApiMan's entry in every AI app's config ("mcpServers": {"apiman": …})
BINARY = "ApiMan"             # the desktop app's executable: ApiMan.app/Contents/MacOS/ApiMan, ApiMan.exe
MCP_COMMAND = "mcp"           # `ApiMan mcp [--data DIR]`: the stdio server
URI_SCHEME = "apiman"         # resources: apiman://collections, …
HTTP_PATH = "/mcp"            # the Streamable HTTP endpoint on the app's local server


def version():
    """The app's version for serverInfo ("1.5.0"); a source checkout has none."""
    v = updater.current_version()
    return v.lstrip("v") if updater.parse_version(v) else "0.0.0-dev"


def stdio_command(data=None):
    """How an AI app starts the stdio server on this computer: the desktop app's own executable when this is the
    desktop app, else this Python running mcp_server.py from the checkout. Returns (command, args)."""
    tail = ["--data", str(data)] if data else []
    if FROZEN:
        return str(Path(sys.executable).resolve()), [MCP_COMMAND, *tail]
    return str(Path(sys.executable).resolve()), [str(HERE / "mcp_server.py"), *tail]
