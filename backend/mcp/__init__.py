"""ApiMan as an MCP server (docs/mcp.md): AI apps use your collections, environments and Robot projects through it.

    product   the server's advertised name, the config entry key and the binary name: the one place to rename
    context   the data folder as tools see it (ApiMan), one call's Context, and the masking every result goes through
    registry  tools, resources and prompts, and how a module declares them; loads every tools_*.py here
    protocol  JSON-RPC and MCP itself: the stateless 2026-07-28 revision and the earlier initialize-based ones
    tools_core, resources, prompts   what ApiMan offers (other tools_*.py modules add tools without touching the core)
    approvals "ask in ApiMan first": a destructive call waits for the user's yes in the app's window (a file per question in <data>/.apiman)
    spec_yaml the YAML reader for OpenAPI specs (tools_import), the same subset as the page's js/yaml.js
    stdio     the stdio transport (`ApiMan mcp`, `python3 mcp_server.py`)
    http      Streamable HTTP at /mcp on the app's local server, and its bearer token
    clients   setting ApiMan up in AI apps (Claude Desktop, Cursor, VS Code…): detect, install, uninstall

Imports go one way: http_handler -> http -> protocol -> registry -> context -> the rest of backend/. Nothing here
imports http_handler. One exception to the direction: approvals reads http.TOKEN_FILE (the one file ApiMan keeps in the
home folder) and imports http only inside the functions that need it. State and its owners: http.TOKEN_FILE and http.SESSIONS; registry.REGISTRY; protocol's in-flight
requests belong to each Server.
"""
