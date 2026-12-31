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
  - Windows 11: the page fills the title bar's place too, and draws minimise, maximise and close at the header's right
    end. The window keeps its system frame, so side and bottom resizing, Snap, the shadow and the round corners are
    Windows' own; the header is a real caption (CSS app-region), so dragging, double-click and right-click are too.
    Windows 10, or a WebView2 without app-region, keeps the standard title bar.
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
        self._win = None  # the window this bridge belongs to

    def open_window(self, path, title="ApiMan"):
        p = str(path or "")
        if not p.startswith("/") or p.startswith("//"):  # a path on ApiMan's own server, nothing else
            return False
        api = Bridge(self._base)  # its own, so its window buttons act on that window
        api._win = webview.create_window(str(title)[:80] or "ApiMan", self._base + p, js_api=api, width=1400, height=880, min_size=(720, 520))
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
        buttons), "controls" on Windows 11 (the page draws them), "painted" on a Windows window that has its title bar,
        "" when the standard title bar is kept."""
        win = self._win
        if not win or NATIVE_TITLEBAR:
            return ""
        try:
            if sys.platform == "darwin":
                return "inset" if MAC_INSET and getattr(win, "frameless", False) else ""
            if sys.platform == "win32":
                painted = _paint_caption(win, "dark" if theme == "dark" else "light")  # also the frame's own dark mode
                return "controls" if getattr(win, "_apiman_one_bar", False) else "painted" if painted else ""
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

    def window_command(self, name):
        """The header's own window buttons (Windows): the same system commands the title bar's buttons send."""
        win = self._win
        command = {"minimise": 0xF020, "maximise": 0xF030, "restore": 0xF120, "close": 0xF060}.get(str(name))
        if not win or not command or not getattr(win, "_apiman_one_bar", False):
            return False
        import ctypes
        from ctypes import wintypes
        post = ctypes.WinDLL("user32").PostMessageW
        post.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        send = lambda hwnd=int(win.native.Handle.ToInt64()): post(hwnd, 0x0112, command, 0)  # WM_SYSCOMMAND
        if name == "close":  # after this call has answered the page: its window must still be there for that
            threading.Timer(0.15, send).start()
            return True
        return bool(send())

    def _close_auth(self):
        for w in self._auth:
            try:
                w.destroy()
            except Exception:  # already closed by the user
                pass
        self._auth.clear()


NATIVE_TITLEBAR = os.environ.get("APIMAN_NATIVE_TITLEBAR") == "1"
MAC_INSET = sys.platform == "darwin" and not NATIVE_TITLEBAR
WIN_ONE_BAR = sys.platform == "win32" and not NATIVE_TITLEBAR and sys.getwindowsversion().build >= 22000  # Windows 11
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


_WNDPROCS = {}  # hwnd: (our window procedure, the one before it); ctypes callbacks must outlive their window


def _one_bar(main):
    """Windows 11: gives the title bar's place to the page, in every window that shows ApiMan's own pages (a Bridge), not
    in a sign-in window. Anything missing (an old WebView2) leaves the standard title bar."""
    if not WIN_ONE_BAR:
        return

    def before_show():  # the main window's form and WebView2 control exist, nothing has loaded yet
        try:
            browser = type(main.native.browser)
            load = browser.load_url
        except AttributeError:
            return

        def load_url(self, url):  # app-region works on pages loaded after the setting, so it goes on just before the first
            win = self.pywebview_window
            api = getattr(win, "_js_api", None)
            if isinstance(api, Bridge) and not hasattr(win, "_apiman_one_bar"):
                api._win = win
                win._apiman_one_bar = False
                try:
                    self.webview.CoreWebView2.Settings.IsNonClientRegionSupportEnabled = True
                    _drop_caption(int(win.native.Handle.ToInt64()))
                    win._apiman_one_bar = True
                except Exception:  # no app-region here: keep the title bar, show the page
                    pass
            load(self, url)
        browser.load_url = load_url

    main.events.before_show += before_show


def _drop_caption(hwnd):
    """The window keeps its frame (WS_CAPTION, WS_THICKFRAME) but its client area starts at the very top: WM_NCCALCSIZE
    puts back the top edge the default handling gave to the title bar."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32")  # our own handle: pywebview's prototypes stay as they are
    PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_void_p
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.CallWindowProcW.restype = ctypes.c_ssize_t
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.IsZoomed.argtypes = user32.GetDpiForWindow.argtypes = [wintypes.HWND]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]

    state = {"moved": 0}

    def proc(h, msg, wp, lp):
        before = _WNDPROCS[hwnd][1]
        if msg == 0x0083 and wp:  # WM_NCCALCSIZE: lp starts with the window's proposed rectangle
            rect = wintypes.RECT.from_address(lp)
            top = rect.top
            result = user32.CallWindowProcW(before, h, msg, wp, lp)
            if user32.IsZoomed(h):  # maximised, Windows puts the frame outside the screen: stay inside it
                dpi = user32.GetDpiForWindow(h)
                top += user32.GetSystemMetricsForDpi(33, dpi) + user32.GetSystemMetricsForDpi(92, dpi)  # SM_CYSIZEFRAME, SM_CXPADDEDBORDER
            rect.top = top
            return result
        if msg == 0x0047:  # WM_WINDOWPOSCHANGED: on a restore WinForms sets the size again here, a title bar too tall
            state["moved"] += 1
            try:
                return user32.CallWindowProcW(before, h, msg, wp, lp)
            finally:
                state["moved"] -= 1
        if msg == 0x0046 and state["moved"]:  # WM_WINDOWPOSCHANGING from inside that: keep the size Windows restored
            flags = ctypes.c_uint.from_address(lp + 2 * ctypes.sizeof(ctypes.c_void_p) + 4 * ctypes.sizeof(ctypes.c_int))
            flags.value |= 0x0003  # WINDOWPOS.flags: SWP_NOSIZE | SWP_NOMOVE
        result = user32.CallWindowProcW(before, h, msg, wp, lp)
        if msg == 0x0084 and result == 2:  # WM_NCHITTEST, "caption": only the side borders' top ends are left of it
            rect = wintypes.RECT()
            user32.GetWindowRect(h, ctypes.byref(rect))
            x = ctypes.c_short(lp & 0xFFFF).value
            return 13 if x < (rect.left + rect.right) // 2 else 14  # HTTOPLEFT, HTTOPRIGHT: the corners resize
        return result

    ours = PROC(proc)
    _WNDPROCS[hwnd] = (ours, user32.GetWindowLongPtrW(hwnd, -4))
    user32.SetWindowLongPtrW(hwnd, -4, ctypes.cast(ours, ctypes.c_void_p))  # GWLP_WNDPROC
    user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0037)  # same place and size, recalculate the frame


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
    api = Bridge(url)
    main = api._win = webview.create_window("ApiMan", url, js_api=api, width=1440, height=900, min_size=(720, 520),
                                 frameless=MAC_INSET, easy_drag=False)
    _one_bar(main)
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
