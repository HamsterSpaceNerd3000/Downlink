"""Save and restore Downlink playback window placement."""

import ctypes
from ctypes import wintypes
import platform
import tkinter as tk


SW_SHOWNORMAL = 1
SW_SHOWMINIMIZED = 2
SW_SHOWMAXIMIZED = 3


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.UINT),
        ("flags", wintypes.UINT),
        ("showCmd", wintypes.UINT),
        ("ptMinPosition", wintypes.POINT),
        ("ptMaxPosition", wintypes.POINT),
        ("rcNormalPosition", wintypes.RECT),
    ]


def _window_api(window):
    user32 = ctypes.WinDLL(
        "user32",
        use_last_error=True
    )

    user32.GetAncestor.argtypes = [
        wintypes.HWND,
        wintypes.UINT
    ]

    user32.GetAncestor.restype = wintypes.HWND

    user32.GetWindowPlacement.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(WINDOWPLACEMENT),
    ]

    user32.GetWindowPlacement.restype = wintypes.BOOL

    user32.SetWindowPlacement.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(WINDOWPLACEMENT),
    ]

    user32.SetWindowPlacement.restype = wintypes.BOOL

    # Retrieve the actual Windows top-level window.
    hwnd = user32.GetAncestor(
        window.winfo_id(),
        2
    )

    if not hwnd:
        raise ctypes.WinError(ctypes.get_last_error())

    return user32, hwnd


def capture_window_placement(window):
    if platform.system() != "Windows":
        return None

    try:
        api, hwnd = _window_api(window)

        placement = WINDOWPLACEMENT()
        placement.length = ctypes.sizeof(WINDOWPLACEMENT)

        if not api.GetWindowPlacement(
            hwnd,
            ctypes.byref(placement)
        ):
            return None

        rect = placement.rcNormalPosition

        if (
            rect.right <= rect.left
            or rect.bottom <= rect.top
        ):
            return None

        maximized = (
            placement.showCmd == SW_SHOWMAXIMIZED
        )

        # Reopen minimized windows in their last visible state.
        if placement.showCmd == SW_SHOWMINIMIZED:
            maximized = (
                getattr(
                    window,
                    "_last_visible_state",
                    "normal"
                ) == "zoomed"
            )

        return {
            "normal_rect": [
                rect.left,
                rect.top,
                rect.right,
                rect.bottom
            ],
            "max_position": [
                placement.ptMaxPosition.x,
                placement.ptMaxPosition.y
            ],
            "maximized": maximized
        }

    except (OSError, AttributeError, tk.TclError):
        return None


def restore_window_placement(window, saved):
    if (
        platform.system() != "Windows"
        or not isinstance(saved, dict)
    ):
        return False

    try:
        rect = saved["normal_rect"]

        max_position = saved.get(
            "max_position",
            [-1, -1]
        )

        if (
            not isinstance(rect, (list, tuple))
            or len(rect) != 4
            or not isinstance(max_position, (list, tuple))
            or len(max_position) != 2
            or not all(
                type(v) is int
                and -(2**31) <= v < 2**31
                for v in (*rect, *max_position)
            )
        ):
            return False

        left, top, right, bottom = rect

        if right <= left or bottom <= top:
            return False

        maximized = saved.get("maximized") is True

        window.update_idletasks()

        api, hwnd = _window_api(window)

        placement = WINDOWPLACEMENT()
        placement.length = ctypes.sizeof(WINDOWPLACEMENT)
        placement.flags = 0

        placement.showCmd = (
            SW_SHOWMAXIMIZED
            if maximized
            else SW_SHOWNORMAL
        )

        placement.ptMinPosition = wintypes.POINT(-1, -1)

        placement.ptMaxPosition = wintypes.POINT(
            *max_position
        )

        placement.rcNormalPosition = wintypes.RECT(
            *rect
        )

        result = bool(
            api.SetWindowPlacement(
                hwnd,
                ctypes.byref(placement)
            )
        )

        if result:
            window._last_visible_state = (
                "zoomed" if maximized else "normal"
            )

        return result

    except (
        KeyError,
        TypeError,
        ValueError,
        OverflowError,
        OSError,
        AttributeError,
        tk.TclError
    ):
        return False