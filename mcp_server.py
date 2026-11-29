#!/usr/bin/env python3
"""ApiMan as an MCP server over stdio: AI assistants (Claude, Cursor, VS Code, any MCP client) use your collections,
environments and Robot Framework projects through ApiMan.

    claude mcp add apiman -- python3 /path/to/ApiMan/mcp_server.py --data ~/ApiMan-data

This file is only the entry point existing configs point at: the server is the backend/mcp/ package (docs/mcp.md).
The desktop app runs the same server as `ApiMan mcp`, and serves it over HTTP at /mcp while it is open.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backend.mcp.stdio import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
