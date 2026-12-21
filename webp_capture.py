"""Provider-independent rolling WebP history of visible Downlink video surfaces.

No VLC snapshot calls, secondary stream decoders, temp frame files, or Tk calls
on the capture/encoding threads. Windows desktop capture is intentionally
restricted to visible, unobstructed Downlink child windows.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import platform
import re
import threading
import time
import uuid

from PIL import Image, ImageGrab, ImageOps

FPS = 15
INTERVAL = 1 / FPS

MAX_SECONDS = 60
MAX_WIDTH = 960
MAX_BYTES = 48 * 1024 * 1024
MAX_GAP = 1.4

ENABLED = (
    platform.system() == "Windows"
    and os.environ.get("DOWNLINK_WEBP_BUFFER", "1") != "0"
)


@dataclass(frozen=True)
class Frame:
    timestamp: float
    jpeg: bytes


@dataclass(frozen=True)
class ExportOptions:
    seconds: int = 30
    speed: float = 1.0
    width: int = 640
    quality: int = 80

    def __post_init__(self):
        if not 1 <= self.seconds <= MAX_SECONDS:
            raise ValueError("Duration must be between 1 and 60 seconds.")
        if self.speed not in (1.0, 2.0):
            raise ValueError("Speed must be 1× or 2×.")
        if self.width not in (480, 640, 960):
            raise ValueError("Width must be 480, 640, or 960 pixels.")
        if self.quality not in (65, 80, 90):
            raise ValueError("Choose a supported quality.")


class FrameHistory:
    def __init__(self):
        self._frames = deque()
        self._bytes = 0
        self._lock = threading.Lock()
        self._closed = False

    def append(self, image, timestamp):
        image.thumbnail(
            (MAX_WIDTH, MAX_WIDTH),
            Image.Resampling.BILINEAR
        )

        with BytesIO() as data:
            rgb = image if image.mode == "RGB" else image.convert("RGB")

            rgb.save(
                data,
                format="JPEG",
                quality=75
            )

            frame = Frame(timestamp, data.getvalue())

        with self._lock:
            if self._closed:
                return

            if self._frames and timestamp <= self._frames[-1].timestamp:
                return

            if (
                self._frames
                and timestamp - self._frames[-1].timestamp > MAX_GAP
            ):
                self._frames.clear()
                self._bytes = 0

            self._frames.append(frame)
            self._bytes += len(frame.jpeg)

            while self._frames and (
                timestamp - self._frames[0].timestamp >= MAX_SECONDS
                or len(self._frames) > FPS * MAX_SECONDS
                or self._bytes > MAX_BYTES
            ):
                self._bytes -= len(
                    self._frames.popleft().jpeg
                )

    def snapshot(self, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            return tuple(f for f in self._frames if now - f.timestamp < MAX_SECONDS)

    def close(self):
        with self._lock:
            self._closed = True
            self._frames.clear()
            self._bytes = 0


def select_frames(snapshot, seconds):
    if len(snapshot) < 2:
        raise RuntimeError("Not enough captured video yet. Leave the feed visible for a few seconds.")
    end = snapshot[-1].timestamp + INTERVAL
    selected = tuple(f for f in snapshot if f.timestamp >= end - seconds - 0.001)
    if len(selected) < 2:
        raise RuntimeError("Not enough captured video for that duration.")
    return selected


def clip_seconds(frames):
    return (frames[-1].timestamp - frames[0].timestamp + INTERVAL) if frames else 0.0


def save_webp(snapshot, options, title, destination=None):
    frames = select_frames(snapshot, options.seconds)
    # All WebP frames need identical dimensions; a resize or hover must not distort them.
    with Image.open(BytesIO(frames[-1].jpeg)) as source:
        width, height = source.size
    scale = min(1.0, options.width / width)
    canvas = (max(1, round(width * scale)), max(1, round(height * scale)))
    images = []
    for frame in frames:
        with Image.open(BytesIO(frame.jpeg)) as source:
            images.append(ImageOps.pad(source.convert("RGB"), canvas, method=Image.Resampling.LANCZOS, color="black"))
    start = frames[0].timestamp

    ticks = [
        round(
            (frame.timestamp - start)
            * 1000 / options.speed
        )
        for frame in frames
    ]

    ticks.append(
        round(
            (frames[-1].timestamp - start + INTERVAL)
            * 1000 / options.speed
        )
    )

    durations = [
        max(1, b - a)
        for a, b in zip(ticks, ticks[1:])
    ]

    durations.append(round(INTERVAL * 1000 / options.speed))
    destination = Path(destination) if destination is not None else Path.home() / "Downloads"
    destination.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^\w-]+", "-", str(title), flags=re.UNICODE).strip("-_")[:55] or "feed"
    path = destination / f"downlink-{name}-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}.webp"
    partial = path.with_suffix(".webp.part")
    try:
        images[0].save(partial, format="WEBP", save_all=True, append_images=images[1:],
                       duration=durations, loop=0, quality=options.quality, method=3)
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
        for image in images:
            image.close()
    return path, clip_seconds(frames)


def _intersects(a, b):
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


@dataclass(frozen=True)
class Surface:
    hwnd: int
    rect: tuple
    submitted: float
    avoid_cursor: bool = False


class WindowsScreen:
    """Win32 checks & capture, called only on the capture worker."""
    def __init__(self):
        u = self.u = ctypes.WinDLL("user32", use_last_error=True)
        self.dwm = ctypes.WinDLL("dwmapi")
        H, R, P = wintypes.HWND, wintypes.RECT, wintypes.POINT
        signatures = {
            "IsWindow": ([H], wintypes.BOOL),
            "IsWindowVisible": ([H], wintypes.BOOL),
            "IsIconic": ([H], wintypes.BOOL),
            "GetAncestor": ([H, wintypes.UINT], H),
            "IsChild": ([H, H], wintypes.BOOL),
            "GetClientRect": ([H, ctypes.POINTER(R)], wintypes.BOOL),
            "GetWindowRect": ([H, ctypes.POINTER(R)], wintypes.BOOL),
            "ClientToScreen": ([H, ctypes.POINTER(P)], wintypes.BOOL),
            "GetCursorPos": (
                [ctypes.POINTER(P)],
                wintypes.BOOL
            ),
            "WindowFromPoint": ([P], H),
            "GetTopWindow": ([H], H),
            "GetWindow": ([H, wintypes.UINT], H),
            "GetSystemMetrics": ([ctypes.c_int], ctypes.c_int),
        }
        for name, (args, result) in signatures.items():
            fn = getattr(u, name)
            fn.argtypes, fn.restype = args, result
        self.dwm.DwmGetWindowAttribute.argtypes = [H, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        self.dwm.DwmGetWindowAttribute.restype = ctypes.c_long
        
        
        try:
            u.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
            u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        except AttributeError:
            pass

        self._mss = None

        try:
            import mss

            factory = getattr(mss, "MSS", None) or mss.mss
            self._mss = factory()

        except Exception:
            pass

    def _rect(self, handle):
        rect = wintypes.RECT()
        if not self.u.GetWindowRect(handle, ctypes.byref(rect)):
            return None
        return rect.left, rect.top, rect.right, rect.bottom

    def grab_region(self, bounds):
        left, top, right, bottom = bounds

        if self._mss is not None:
            try:
                shot = self._mss.grab(bounds)

                image = Image.frombytes(
                    "RGB",
                    shot.size,
                    shot.bgra,
                    "raw",
                    "BGRX"
                )

                return image, (left, top)

            except Exception:
                pass

        image = ImageGrab.grab(
            bbox=bounds,
            all_screens=True,
            include_layered_windows=False
        )

        return image, (left, top)

    def _cloaked(self, handle):
        value = wintypes.DWORD()
        result = self.dwm.DwmGetWindowAttribute(handle, 14, ctypes.byref(value), ctypes.sizeof(value))
        return result == 0 and bool(value.value)

    def visible_rect(self, surface):
        u, hwnd = self.u, surface.hwnd
        if not u.IsWindow(hwnd) or not u.IsWindowVisible(hwnd):
            return None
        root = u.GetAncestor(hwnd, 2)
        if not root or u.IsIconic(root) or self._cloaked(root):
            return None
        client, point = wintypes.RECT(), wintypes.POINT()
        if not u.GetClientRect(hwnd, ctypes.byref(client)) or not u.ClientToScreen(hwnd, ctypes.byref(point)):
            return None
        width, height = client.right, client.bottom
        l, t, r, b = surface.rect
        box = (point.x + round(l * width), point.y + round(t * height),
               point.x + round(r * width), point.y + round(b * height))
        if box[2] - box[0] < 32 or box[3] - box[1] < 32:
            return None

        if surface.avoid_cursor:
            cursor = wintypes.POINT()

            if not u.GetCursorPos(ctypes.byref(cursor)):
                return None

            if (
                box[0] <= cursor.x < box[2]
                and box[1] <= cursor.y < box[3]
            ):
                return None
        # Reject any higher visible top-level window intersecting the region.
        # An owned dialog, menu, or another program should never become a clip.
        above = u.GetTopWindow(None)
        found = False
        for _ in range(1024):
            if not above:
                break
            if above == root:
                found = True
                break
            if u.IsWindowVisible(above) and not u.IsIconic(above) and not self._cloaked(above):
                rect = self._rect(above)
                if rect and _intersects(box, rect):
                    return None
            above = u.GetWindow(above, 2)
        if not found:
            return None
        # Check hit targets throughout the region, including the four corners.
        # This also rejects areas outside the desktop or covered by sibling panes.
        for xf in (0.0, 0.25, 0.5, 0.75, 1.0):
            for yf in (0.0, 0.25, 0.5, 0.75, 1.0):
                x = box[0] + 1 + round((box[2] - box[0] - 3) * xf)
                y = box[1] + 1 + round((box[3] - box[1] - 3) * yf)
                target = u.WindowFromPoint(wintypes.POINT(x, y))
                if not target or (target != hwnd and not u.IsChild(hwnd, target)):
                    return None
        return box

    def grab(self):
        # Pillow captures all monitors in virtual-desktop coordinates.
        origin = (self.u.GetSystemMetrics(76), self.u.GetSystemMetrics(77))
        return ImageGrab.grab(all_screens=True, include_layered_windows=False), origin


class CaptureService:
    """One screen grab per sampling tick, regardless of number of providers."""
    def __init__(self, screen_factory=WindowsScreen, enabled=ENABLED):
        self.enabled = enabled
        self._factory = screen_factory
        self._lock = threading.Lock()
        self._sources = {}
        self._thread = None

    def submit(
        self,
        history,
        hwnd,
        rect=(0, 0, 1, 1),
        *,
        avoid_cursor=False
    ):
        if not self.enabled or not hwnd:
            return

        rect = tuple(float(v) for v in rect)

        if len(rect) != 4 or not (
            0 <= rect[0] < rect[2] <= 1
            and 0 <= rect[1] < rect[3] <= 1
        ):
            return

        with self._lock:
            self._sources[history] = Surface(
                int(hwnd),
                rect,
                time.monotonic(),
                avoid_cursor
            )

            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run,
                    daemon=True,
                    name="Downlink capture"
                )

                self._thread.start()

    def suspend(self, history):
        with self._lock:
            self._sources.pop(history, None)

    def remove(self, history):
        self.suspend(history)
        history.close()

    def _sample(self, screen, now):
        with self._lock:
            sources = [
                (history, surface)
                for history, surface in self._sources.items()
                if now - surface.submitted < 1.0
            ]

        regions = [
            (history, surface, screen.visible_rect(surface))
            for history, surface in sources
        ]

        regions = [
            (history, surface, rect)
            for history, surface, rect in regions
            if rect is not None
        ]

        if not regions:
            return

        bounds = (
            min(r[0] for _, _, r in regions),
            min(r[1] for _, _, r in regions),
            max(r[2] for _, _, r in regions),
            max(r[3] for _, _, r in regions),
        )

        grab_region = getattr(screen, "grab_region", None)

        if grab_region:
            image, (ox, oy) = grab_region(bounds)
        else:
            image, (ox, oy) = screen.grab()

        captured_at = time.monotonic()

        try:
            for history, surface, region in regions:
                with self._lock:
                    current = self._sources.get(history)

                if current is None or (
                    current.hwnd,
                    current.rect
                ) != (
                    surface.hwnd,
                    surface.rect
                ):
                    continue

                if screen.visible_rect(surface) != region:
                    continue

                crop = (
                    region[0] - ox,
                    region[1] - oy,
                    region[2] - ox,
                    region[3] - oy
                )

                if (
                    crop[0] < 0
                    or crop[1] < 0
                    or crop[2] > image.width
                    or crop[3] > image.height
                ):
                    continue

                with image.crop(crop) as frame:
                    history.append(frame, captured_at)

        finally:
            image.close()

    def _run(self):
        try:
            screen = self._factory()
        except Exception:
            return

        while True:
            now = time.monotonic()

            try:
                self._sample(screen, now)
            except Exception:
                pass

            elapsed = time.monotonic() - now

            time.sleep(
                max(0.001, INTERVAL - elapsed)
            )


capture_service = CaptureService()
