"""Chrome, Chromium or Edge already on this computer: the desktop app's window and `server.py run`'s headless page."""
import os
import shutil
import subprocess
import threading
from pathlib import Path


def find_browser(explicit=None):
    names = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge", "microsoft-edge", "microsoft-edge-stable"]
    paths = [explicit, os.environ.get("APIMAN_BROWSER"), os.environ.get("CHROME_PATH"),
             *[shutil.which(n) for n in names],
             "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/Applications/Chromium.app/Contents/MacOS/Chromium",
             "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
             *[os.path.expandvars(p) for p in (r"%ProgramFiles%\Google\Chrome\Application\chrome.exe", r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
                                               r"%LocalAppData%\Google\Chrome\Application\chrome.exe", r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
                                               r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe")],
             "/opt/pw-browsers/chromium"]
    for p in paths:
        if p and Path(p).is_file() and os.access(p, os.X_OK):
            return p
    return None


def open_window(url, server, data):
    """The desktop app's window: Chrome/Edge in app mode with its own profile (kept in <data>/.apiman/window), so
    it's a separate process and closing it quits ApiMan. False when no such browser is installed."""
    browser = find_browser()
    if not browser:
        return False
    proc = subprocess.Popen([browser, f"--app={url}", f"--user-data-dir={Path(data) / '.apiman' / 'window'}",
                             "--no-first-run", "--no-default-browser-check", "--window-size=1440,900"])
    if server:  # same profile as a running copy: Chrome hands the window to it and this process ends at once
        threading.Thread(target=lambda: (proc.wait(), server.shutdown()), daemon=True).start()
    return True
