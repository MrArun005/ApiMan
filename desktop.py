"""ApiMan's desktop window: a native web view (WebKit on macOS, Edge WebView2 on Windows) through pywebview, so the
desktop app is a standalone app with its own window and icon, not a browser window.

Only the desktop build has pywebview; server.py imports this module when it's there and otherwise opens a browser.
The page talks to this shell through window.pywebview.api (the Bridge below) only to open more windows:
  - open_window(path): another ApiMan window on the same server (Automation), never another site
  - open_auth(url):    an OAuth provider's sign-in page; that window gets only AuthBridge.close()
  - window_chrome(theme): makes the window's title bar part of ApiMan's header (see "One bar" below)

One bar: ApiMan's header is the window's title bar, as in other desktop apps.
  - macOS: the window has no separate title strip; the system's close, minimise and zoom buttons stay, over the left
    end of ApiMan's header, and the header's empty space moves the window (double-click zooms).
  - Windows 11: the system title bar keeps its buttons, edge resizing and Snap, and is painted in the header's colours
    for the current theme, so it reads as part of the header. Windows 10 keeps its standard title bar.
  APIMAN_NATIVE_TITLEBAR=1 turns this off (the system's standard title bar everywhere).
"""
import os
import sys
import threading
import urllib.parse
from pathlib import Path

import webview


class AuthBridge:
    """The only call a sign-in window (the provider's own pages) can make: close itself."""

    def __init__(self, shell):
        self._shell = shell

    def close(self):
        self._shell._close_auth()


class Bridge:
    """window.pywebview.api in ApiMan's own windows. Names starting with _ are never exposed to the page."""

    def __init__(self, base):
        self._base = base.rstrip("/")
        self._auth = []

    def open_window(self, path, title="ApiMan"):
        p = str(path or "")
        if not p.startswith("/") or p.startswith("//"):  # a path on ApiMan's own server, nothing else
            return False
        webview.create_window(str(title)[:80] or "ApiMan", self._base + p, js_api=self, width=1400, height=880, min_size=(720, 520))
        return True

    def choose_folder(self):
        """The system's folder picker; the chosen path, or "" when cancelled."""
        win = webview.active_window() or (webview.windows[0] if webview.windows else None)
        picked = win.create_file_dialog(webview.FOLDER_DIALOG) if win else None
        return str(picked[0]) if picked else ""

    def open_auth(self, url):
        u = urllib.parse.urlsplit(str(url or ""))
        if u.scheme not in ("http", "https") or not u.netloc:
            return False
        self._close_auth()  # one sign-in at a time
        self._auth.append(webview.create_window("Sign in", str(url), js_api=AuthBridge(self), width=520, height=720))
        return True

    def close_auth(self):
        self._close_auth()

    def window_chrome(self, theme="light"):
        """Fits the title bar to the page's theme. Returns "inset" on macOS (the header makes room for the window
        buttons), "painted" on Windows, "" when the standard title bar is kept."""
        win = webview.active_window() or (webview.windows[0] if webview.windows else None)
        if not win or NATIVE_TITLEBAR:
            return ""
        try:
            if sys.platform == "darwin":
                return "inset" if MAC_INSET and getattr(win, "frameless", False) else ""
            if sys.platform == "win32":
                return "painted" if _paint_caption(win, "dark" if theme == "dark" else "light") else ""
        except Exception:  # an older system without these window attributes keeps its standard title bar
            pass
        return ""

    def window_zoom(self):
        """Double-clicking the header's empty space: maximise, or back to the earlier size (macOS: zoom)."""
        win = webview.active_window()
        if not win:
            return
        if getattr(win, "_apiman_zoomed", False):
            win.restore()
        else:
            win.maximize()
        win._apiman_zoomed = not getattr(win, "_apiman_zoomed", False)

    def _close_auth(self):
        for w in self._auth:
            try:
                w.destroy()
            except Exception:  # already closed by the user
                pass
        self._auth.clear()


NATIVE_TITLEBAR = os.environ.get("APIMAN_NATIVE_TITLEBAR") == "1"
MAC_INSET = sys.platform == "darwin" and not NATIVE_TITLEBAR
# the header's colours (app.css --bg and --ink) for the Windows title bar, as 0x00BBGGRR
CAPTION = {"light": (0x00F5F3F3, 0x00141212), "dark": (0x000C0A0A, 0x00F0EDED)}


def _paint_caption(win, theme):
    """Windows 11: the title bar in the header's colours (DWMWA_CAPTION_COLOR 35, DWMWA_TEXT_COLOR 36, dark mode 20)."""
    import ctypes
    hwnd = int(win.native.Handle.ToInt64())
    dwm = ctypes.windll.dwmapi
    def put(attr, value):
        v = ctypes.c_int(value)
        return dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v)) == 0
    put(20, 1 if theme == "dark" else 0)
    caption, text = CAPTION[theme]
    return put(35, caption) and put(36, text)


def _show_mac_buttons(win):
    """macOS: a frameless window hides the system buttons; ApiMan keeps them, over its header."""
    try:
        import AppKit
        from PyObjCTools import AppHelper

        def show():
            for b in (AppKit.NSWindowCloseButton, AppKit.NSWindowMiniaturizeButton, AppKit.NSWindowZoomButton):
                button = win.native.standardWindowButton_(b)
                if button is not None:
                    button.setHidden_(False)
        AppHelper.callAfter(show)
    except Exception:
        pass


def quit():
    """Closes every window, so run() returns and ApiMan stops (restarting into an update)."""
    for w in list(webview.windows):
        try:
            w.destroy()
        except Exception:  # already closed
            pass


def run(url, server, data):
    """Serves ApiMan in the background and shows it in a native window until that window closes."""
    webview.settings["ALLOW_DOWNLOADS"] = True  # Save body, Export report
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True  # links to other sites open in your browser
    webview.settings["DRAG_REGION_DIRECT_TARGET_ONLY"] = True  # only the header's empty space moves the window, never its buttons
    main = webview.create_window("ApiMan", url, js_api=Bridge(url), width=1440, height=900, min_size=(720, 520),
                                 frameless=MAC_INSET, easy_drag=False)
    if MAC_INSET:
        main.events.shown += lambda: _show_mac_buttons(main)

    def closed():  # closing the main window quits ApiMan, Automation windows included
        for w in list(webview.windows):
            if w is not main:
                try:
                    w.destroy()
                except Exception:
                    pass

    main.events.closed += closed
    if server:  # None: a second launch showing the copy that's already running
        threading.Thread(target=server.serve_forever, daemon=True).start()
    # private_mode off: localStorage persists and is shared by ApiMan's windows (sign-in results travel through it)
    webview.start(private_mode=False, storage_path=str(Path(data) / ".apiman" / "webview"))
    if server:
        server.shutdown()
