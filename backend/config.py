"""Settings every part of the server reads: where the app's files and the default data folder are, and the
process-wide values main() or `server.py run` set once at startup (SERVER_PORT, CA_FILE). Mutable values are read as
config.NAME, never copied with `from backend.config import NAME`, so a change (or a test's patch) is seen everywhere."""
import os
import sys
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)  # the packaged desktop app (PyInstaller)
HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))  # app files: next to server.py, or inside the bundle
# The bundle is read-only and replaced on every update, so the desktop app keeps its data in your home folder.
DEFAULT_DATA = Path.home() / "ApiMan" if FROZEN else HERE / "collections"
if FROZEN and sys.platform == "darwin":  # opened from Finder: no shell PATH, so Homebrew's python3 and node (Robot's Browser) go missing
    os.environ["PATH"] = os.pathsep.join([os.environ.get("PATH", "/usr/bin:/bin"), "/opt/homebrew/bin", "/usr/local/bin"])


CA_FILE = None  # extra trusted CA bundle (PEM), set by --ca-file
SERVER_PORT = None  # set in main(); the proxy refuses to call ApiMan itself
MAX_REPORT = 50 * 1024 * 1024     # `run --html`: the report the headless page sends back
TOKEN_HEADER = "X-ApiMan-Token"
