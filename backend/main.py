"""`python3 server.py`: starts the local server (or hands over to the copy already running), opens the window."""
import argparse
import os
import ssl
import sys
import webbrowser
from pathlib import Path

import updater

from . import config, http_handler
from .browser import open_window
from .config import DEFAULT_DATA, FROZEN
from .headless_run import run_main
from .http_handler import AppServer, Handler
from .instance import desktop_data_dir, drop_instance, instance_port, is_our_server, write_instance
from . import demo, mock, streams
from .mcp import product as mcp_product
from .ai import chat as ai_chat
from .runs import stop_all_runs
from .stores import make_stores


def console_for_cli():
    """The Windows desktop app is a windowed program: started from a terminal it has no output. A command that
    prints (mcp-install) borrows the terminal it was started from."""
    if sys.platform == "win32" and sys.stdout is None:
        try:
            import ctypes
            if ctypes.windll.kernel32.AttachConsole(-1):  # ATTACH_PARENT_PROCESS
                sys.stdout = sys.stderr = open("CONOUT$", "w", encoding="utf-8")
        except (OSError, AttributeError):
            pass
    if sys.stdout is None:
        sys.stdout = sys.stderr = open(os.devnull, "w")


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "run":
        sys.exit(run_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == mcp_product.MCP_COMMAND:  # `ApiMan mcp`: the MCP server over stdio, no window, no HTTP
        from .mcp import stdio
        sys.exit(stdio.main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "mcp-install":  # `ApiMan mcp-install cursor`: set ApiMan up in an AI app
        from .mcp import clients
        console_for_cli()
        sys.exit(clients.cli(sys.argv[2:]))
    ap = argparse.ArgumentParser(description="ApiMan local server (or: server.py run COLLECTION.json --help)")
    ap.add_argument("--port", type=int, default=5577)
    ap.add_argument("--data", default=None,
                    help=f"data folder: collections, environments and Robot projects, in subfolders too (default: {DEFAULT_DATA}; "
                         "the desktop app uses the one chosen in Settings)")
    ap.add_argument("--ca-file", help="PEM file with your company's root CA, for internal HTTPS APIs")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--window", action=argparse.BooleanOptionalAction, default=FROZEN,
                    help="open ApiMan in its own app window (Chrome/Edge) and quit when it closes (default in the desktop app)")
    args = ap.parse_args()
    if sys.stdout is None:  # desktop app without a console: print() must not crash
        sys.stdout = sys.stderr = open(os.devnull, "w")

    if args.ca_file:
        config.CA_FILE = str(Path(args.ca_file).expanduser().resolve())
        ssl.create_default_context().load_verify_locations(cafile=config.CA_FILE)  # fail fast on a bad file

    config.SERVER_PORT = args.port
    Handler.stores = make_stores(args.data or (desktop_data_dir() if FROZEN else DEFAULT_DATA))
    root = Handler.stores["collections"].root
    if args.window:  # desktop app opened twice: show the running copy (on whatever port it found) instead of a second one
        running = instance_port(root)
        if running and is_our_server(f"http://127.0.0.1:{running}", root):
            try:  # the desktop build: a native window on the running copy
                import desktop
                desktop.run(f"http://127.0.0.1:{running}", None, root)
            except ImportError:
                if not open_window(f"http://127.0.0.1:{running}", None, root):
                    webbrowser.open(f"http://127.0.0.1:{running}")
            return
    if http_handler.UPDATER:  # the desktop app: a second launch (above) never gets here
        updater.on_startup()  # tells a waiting update helper the new version started, and removes leftovers
        http_handler.UPDATER.maybe_check()  # in the background, at most every few hours
    server = None
    # the desktop app takes the next free port when another program (an ApiMan started from a terminal) has this one
    for port in range(args.port, args.port + (20 if args.window else 1)):
        try:
            server = AppServer(("127.0.0.1", port), Handler)  # localhost only, never the LAN
            break
        except OSError:
            if not args.window or port == args.port + 19:
                raise
    config.SERVER_PORT = server.server_address[1]
    url = f"http://127.0.0.1:{config.SERVER_PORT}"
    write_instance(Handler.stores["collections"].root)  # proves to a second launch that this is us
    try:
        demo.resume(Handler.stores)  # the demo shop, when the demo environment is in the data folder
    except (OSError, ValueError) as e:
        print(f"Demo shop not started: {e}")
    print(f"ApiMan running at {url}\nData folder: {Handler.stores['collections'].root}\nCtrl+C to stop.")
    native = None
    if args.window and not args.no_browser:
        try:
            import desktop as native  # the desktop build: a native window (pywebview); absent from a plain checkout
        except ImportError:
            native = None
    if not native and not args.no_browser and not (args.window and open_window(url, server, Handler.stores["collections"].root)):
        webbrowser.open(url)
    try:
        if native:
            native.run(url, server, Handler.stores["collections"].root)  # returns when the window is closed
        else:
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        drop_instance()  # stopped: nothing left to recognise
        stop_all_runs()
        mock.stop_all()
        streams.stop_all()
        ai_chat.stop_all()
        demo.stop()
