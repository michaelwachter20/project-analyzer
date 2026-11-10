"""The window's icon in the notification area (beside the clock), as the Claude app has: closing the window with X
hides it there, and the icon brings it back or closes it for good.

    Tray(icon, tip, on_open, on_close)  adds the icon, on a thread of its own; None from Tray.start() when Windows
                                        won't (then X closes the window as before)
    tray.tell(title, text)              a balloon from the icon (the first time the window hides there)
    tray.remove()                       takes the icon away (before the window closes, so no dead icon stays)

Left-click (or double-click) the icon: on_open. Right-click: a menu with "Open Project Analyzer" and "Close". The
callbacks run on the icon's thread, so the window hands them to its own thread (App._from_tray). Explorer restarting
(its "TaskbarCreated" message) puts the icon back.

Only the Windows API through ctypes: nothing to install, as for the rest of the window. Off Windows there is no icon.
Used only by window.py (App.start_tray, hide_to_tray, close_from_tray); it reads nothing of a job and writes nothing.
"""

from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes
from pathlib import Path

WM_USER = 0x0400
CALLBACK_MESSAGE = WM_USER + 20
WM_CLOSE, WM_DESTROY, WM_COMMAND = 0x0010, 0x0002, 0x0111
WM_LBUTTONUP, WM_LBUTTONDBLCLK, WM_RBUTTONUP, WM_CONTEXTMENU = 0x0202, 0x0203, 0x0205, 0x007B
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x01, 0x02, 0x04, 0x10
NIIF_INFO = 0x01
IMAGE_ICON, LR_LOADFROMFILE, LR_DEFAULTSIZE = 1, 0x10, 0x40
MF_STRING, MF_SEPARATOR, MF_DEFAULT = 0x0000, 0x0800, 0x1000
TPM_RIGHTBUTTON, TPM_BOTTOMALIGN, TPM_RETURNCMD = 0x0002, 0x0020, 0x0100
OPEN_ID, CLOSE_ID = 1, 2
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class _GUID(ctypes.Structure):
    """Windows' GUID, only so NOTIFYICONDATAW has its full size (guidItem is never set)."""
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class _NOTIFYICONDATAW(ctypes.Structure):
    """Shell_NotifyIconW's NOTIFYICONDATAW (the Vista-and-later size)."""
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
                ("szInfo", wintypes.WCHAR * 256), ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64),
                ("dwInfoFlags", wintypes.DWORD), ("guidItem", _GUID), ("hBalloonIcon", wintypes.HICON)]


class _WNDCLASSEXW(ctypes.Structure):
    """RegisterClassExW's WNDCLASSEXW: the class of the hidden window that receives the icon's messages."""
    _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON)]


def _api():
    """user32 and shell32 with the argument types the icon uses (set once: other code may use them too)."""
    user32, shell32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                       wintypes.HINSTANCE, wintypes.LPVOID]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                  wintypes.UINT]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterWindowMessageW.restype = wintypes.UINT
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = LRESULT
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                      wintypes.HWND, wintypes.LPVOID]
    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(_NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    return user32, shell32, kernel32


class Tray:
    """One icon in the notification area, run by a thread of its own with its own Windows message loop."""

    def __init__(self, icon: Path, tip: str, on_open, on_close):
        """`icon`: the .ico file; `tip`: the words on hover (cut to Windows' 127 characters); `on_open` / `on_close`:
        what a click and the menu's Close do, called on the icon's thread. Nothing is shown until start()."""
        self.icon_path, self.tip = Path(icon), tip[:127]
        self.on_open, self.on_close = on_open, on_close
        self.hwnd = None
        self.added = False
        self._ready = threading.Event()
        self._icon = None
        self._proc = WNDPROC(self._window_proc)   # kept: Windows calls it as long as the window lives
        self._taskbar_created = 0

    def start(self, timeout: float = 5.0) -> "Tray | None":
        """Add the icon; self when it's there, None when Windows wouldn't (no notification area, not Windows)."""
        try:
            self._api = _api()
        except (AttributeError, OSError):
            return None
        self._thread = threading.Thread(target=self._run, name="tray icon", daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        return self if self.added else None

    def _data(self, flags: int) -> _NOTIFYICONDATAW:
        """The icon's NOTIFYICONDATAW (window, id 1, message, icon, tip), with `flags` saying which parts count."""
        data = _NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        data.hWnd, data.uID, data.uFlags = self.hwnd, 1, flags
        data.uCallbackMessage, data.hIcon = CALLBACK_MESSAGE, self._icon
        data.szTip = self.tip
        return data

    def _add(self) -> bool:
        """Put the icon in the notification area; False when Windows refuses."""
        user32, shell32, _ = self._api
        return bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._data(NIF_MESSAGE | NIF_ICON | NIF_TIP))))

    def _run(self) -> None:
        """The icon's thread: a hidden window to receive the icon's clicks, the icon, then Windows' message loop."""
        user32, shell32, kernel32 = self._api
        try:
            instance = kernel32.GetModuleHandleW(None)
            klass = _WNDCLASSEXW()
            klass.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            klass.lpfnWndProc, klass.hInstance = self._proc, instance
            klass.lpszClassName = f"ProjectAnalyzerTray{id(self)}"
            user32.RegisterClassExW(ctypes.byref(klass))
            # A plain top-level window that is never shown (not a message-only one): it can take the foreground for
            # the menu, and it gets Explorer's "TaskbarCreated".
            self.hwnd = user32.CreateWindowExW(0, klass.lpszClassName, "Project Analyzer tray", 0, 0, 0, 0, 0, None,
                                               None, instance, None)
            self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
            if self.icon_path.exists():
                self._icon = user32.LoadImageW(None, str(self.icon_path), IMAGE_ICON, 0, 0,
                                               LR_LOADFROMFILE | LR_DEFAULTSIZE)
            self.added = bool(self.hwnd) and self._add()
        finally:
            self._ready.set()
        if not self.added:
            return
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))

    def _window_proc(self, hwnd, message, wparam, lparam):
        """The hidden window's messages: the icon's clicks, the menu's choice, Explorer restarting, closing."""
        user32, shell32, _ = self._api
        try:
            if message == CALLBACK_MESSAGE:
                event = lparam & 0xFFFF
                if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self.on_open()
                elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._menu()
                return 0
            if message == self._taskbar_created and self._taskbar_created:
                self.added = self._add()   # Explorer restarted: its notification area is new and empty
                return 0
            if message == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if message == WM_DESTROY:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._data(0)))
                self.added = False
                if self._icon:
                    user32.DestroyIcon(self._icon)
                user32.PostQuitMessage(0)
                return 0
        except Exception:  # noqa: BLE001 - a Python error must never reach Windows' message loop
            pass
        return user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def _menu(self) -> None:
        """The right-click menu at the pointer: Open Project Analyzer (in bold, the default), then Close."""
        user32 = self._api[0]
        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, MF_STRING | MF_DEFAULT, OPEN_ID, "Open Project Analyzer")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, CLOSE_ID, "Close")
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        # Windows' own rule for these menus: the window takes the foreground first, or the menu won't go away
        # when the person clicks elsewhere.
        user32.SetForegroundWindow(self.hwnd)
        chosen = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_BOTTOMALIGN | TPM_RETURNCMD, point.x, point.y, 0,
                                       self.hwnd, None)
        user32.DestroyMenu(menu)
        if chosen == OPEN_ID:
            self.on_open()
        elif chosen == CLOSE_ID:
            self.on_close()

    def tell(self, title: str, text: str) -> None:
        """A balloon (a Windows notification) from the icon."""
        if not self.added:
            return
        data = self._data(NIF_INFO)
        data.szInfoTitle, data.szInfo, data.dwInfoFlags = title[:63], text[:255], NIIF_INFO
        self._api[1].Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(data))

    def remove(self, wait: float = 2.0) -> None:
        """Take the icon away and end its thread, waiting up to `wait` seconds so it's gone before the process ends
        (an icon left behind stays until the pointer passes over it). Safe to call more than once."""
        if self.hwnd:
            self._api[0].PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            if getattr(self, "_thread", None) is not None and self._thread is not threading.current_thread():
                self._thread.join(wait)
