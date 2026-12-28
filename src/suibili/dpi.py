"""Thread-local Windows DPI awareness and physical-pixel layout for the TK dialog."""

import ctypes
import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class Display:
    dpi: int
    work: tuple[int, int, int, int]

    def px(self, logical: int) -> int:
        return round(logical * self.dpi / 96)

    def qr_limit(self) -> int:
        left, top, right, bottom = self.work
        # Leave room for the two text rows, their padding and the native window frame.
        return min(self.px(480), right - left - self.px(56), bottom - top - self.px(174))

    def position(
        self, origin: tuple[int, int], size: tuple[int, int], *, center: bool = False
    ) -> tuple[int, int]:
        left, top, right, bottom = self.work
        x, y = origin
        width, height = size
        if center:
            x, y = left + (right - left - width) // 2, top + (bottom - top - height) // 2
        return max(left, min(x, right - width)), max(top, min(y, bottom - height))


class DpiContext:
    """Enter before creating any Tk HWND. Do not change the process or other threads."""

    def __init__(self):
        self._user = None
        self._previous = None
        if sys.platform != "win32":
            return
        user = ctypes.WinDLL("user32")
        if not hasattr(user, "SetThreadDpiAwarenessContext"):
            return  # Pre-Windows 10 1607: keep using Tk's coordinate space.
        user.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user.GetDpiForWindow.argtypes = [ctypes.c_void_p]
        user.GetDpiForWindow.restype = ctypes.c_uint
        self._user = user
        # Per-monitor v2 since 1703, otherwise per-monitor v1.
        self._previous = user.SetThreadDpiAwarenessContext(-4) or user.SetThreadDpiAwarenessContext(
            -3
        )

    def close(self) -> None:
        if self._previous is not None:
            self._user.SetThreadDpiAwarenessContext(self._previous)
            self._previous = None

    @staticmethod
    def _hwnd(root) -> int:
        import win32con
        import win32gui

        return win32gui.GetAncestor(root.winfo_id(), win32con.GA_ROOT)

    def display(self, root) -> Display:
        if self._user is None:
            return Display(96, (0, 0, root.winfo_screenwidth(), root.winfo_screenheight()))
        import win32api
        import win32con

        hwnd = self._hwnd(root)
        monitor = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
        return Display(
            self._user.GetDpiForWindow(hwnd) or 96, win32api.GetMonitorInfo(monitor)["Work"]
        )

    def place(self, root, display: Display, *, center: bool) -> None:
        """Move the whole native frame, including title bar, even on negative monitors."""
        if self._user is None:
            x, y = display.position(
                (0, 0), (root.winfo_reqwidth(), root.winfo_reqheight()), center=True
            )
            root.geometry(f"+{x}+{y}")
            return
        import win32con
        import win32gui

        hwnd = self._hwnd(root)
        x, y, right, bottom = win32gui.GetWindowRect(hwnd)
        pos = display.position((x, y), (right - x, bottom - y), center=center)
        if pos != (x, y):
            flags = win32con.SWP_NOACTIVATE | win32con.SWP_NOZORDER | win32con.SWP_NOSIZE
            win32gui.SetWindowPos(hwnd, 0, *pos, 0, 0, flags)
