"""Native platform support for Downlink."""

import ctypes
import os
import platform

SYSTEM = platform.system()

_x11 = None


def initialize_native_platform():
    global _x11

    if SYSTEM != "Linux":
        return

    if not os.environ.get("DISPLAY"):
        raise RuntimeError(
            "Downlink requires an X11 or XWayland display."
        )

    os.environ["GDK_BACKEND"] = "x11"

    if _x11 is None:
        library = ctypes.CDLL("libX11.so.6")

        library.XInitThreads.argtypes = []
        library.XInitThreads.restype = ctypes.c_int

        if not library.XInitThreads():
            raise RuntimeError(
                "Could not initialize X11 threading."
            )

        _x11 = library


def set_window_icon(window, icon_path):
    import tkinter as tk

    try:
        if SYSTEM == "Windows":
            window.iconbitmap(icon_path)

        else:
            from PIL import Image, ImageTk

            with Image.open(icon_path) as source:
                icon = ImageTk.PhotoImage(
                    source.convert("RGBA"),
                    master=window,
                )

            window.iconphoto(False, icon)
            window._downlink_icon = icon

    except (OSError, tk.TclError):
        pass


def attach_vlc_video(player, frame):
    handle = int(frame.winfo_id())

    if SYSTEM == "Windows":
        player.set_hwnd(handle)

    elif SYSTEM == "Linux":
        player.set_xwindow(handle)

    elif SYSTEM == "Darwin":
        player.set_nsobject(handle)

    else:
        raise RuntimeError(
            f"Unsupported video platform: {SYSTEM}"
        )


def embed_gtk_webview(window, parent_xid):
    import gi

    gi.require_version("GdkX11", "3.0")

    from gi.repository import GdkX11

    native = window.native

    native.set_decorated(False)
    native.set_skip_taskbar_hint(True)
    native.realize()

    child = native.get_window()

    if not isinstance(child, GdkX11.X11Window):
        raise RuntimeError(
            "The GTK browser is not using X11."
        )

    display = child.get_display()

    parent = GdkX11.X11Window.foreign_new_for_display(
        display,
        int(parent_xid),
    )

    if parent is None:
        raise RuntimeError(
            "The playback frame no longer exists."
        )

    child.reparent(parent, 0, 0)
    display.sync()

    window._downlink_x11_parent = parent

    return int(child.get_xid())


def resize_x11_window(
    xid,
    parent_xid,
    width,
    height,
):
    from Xlib import display, error

    connection = None

    try:
        connection = display.Display()

        child = connection.create_resource_object(
            "window",
            int(xid),
        )

        if child.query_tree().parent.id != int(parent_xid):
            return False

        caught = error.CatchError()

        child.configure(
            x=0,
            y=0,
            width=max(1, int(width)),
            height=max(1, int(height)),
            onerror=caught,
        )

        connection.sync()

        return caught.get_error() is None

    except (error.XError, error.DisplayError, OSError):
        return False

    finally:
        if connection is not None:
            connection.close()