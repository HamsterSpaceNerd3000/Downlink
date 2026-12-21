"""Shared YouTube browser surface for a playback window."""

import ctypes
import html
import http.server
import json
import multiprocessing
import platform
import threading
import time
import uuid
import queue
import tempfile

import tkinter as tk
import customtkinter as ctk
import webview

from app_support import (
    APP_TITLE,
    YOUTUBE_PROFILE_DIR,
    YOUTUBE_SESSION_FILE,
    debug_log,
)
from streaming import youtube_video_id
from playback_controls import TOOLS, FeedActions, toolbar_css
from webp_capture import ENABLED, FrameHistory, capture_service

webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False

def _set_youtube_signed_in(signed_in: bool):
    try:
        with open(YOUTUBE_SESSION_FILE, "w", encoding="utf-8") as file:
            json.dump({"signed_in": signed_in}, file)
    except OSError as exc:
        debug_log(f"YOUTUBE_SESSION_WRITE_FAILED error={exc!r}")


def youtube_signed_in() -> bool:
    try:
        with open(YOUTUBE_SESSION_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)
        return bool(data.get("signed_in", False))
    except (OSError, ValueError, TypeError):
        return False

def _youtube_page(feeds, slot_count, playback_title, origin=""):
    if slot_count <= 1:
        columns, rows = 1, 1
    elif slot_count <= 3:
        columns, rows = slot_count, 1
    elif slot_count == 4:
        columns, rows = 2, 2
    else:
        columns, rows = 3, (slot_count + 2) // 3
    feed_by_slot = {feed["slot_index"]: (index, feed) for index, feed in enumerate(feeds)}
    cells = []
    for slot_index in range(slot_count):
        indexed_feed = feed_by_slot.get(slot_index)
        if indexed_feed is None:
            label = html.escape(f"{playback_title}: {slot_index + 1}")
            cells.append(f'<div class="cell empty"><div class="placeholder-panel">{label}</div></div>')
            continue
        index, feed = indexed_feed
        safe_id = html.escape(feed["video_id"], quote=True)
        safe_origin = html.escape(origin, quote=True)
        buttons = "".join(
            f'<button type="button" data-action="{key}" '
            f'title="{html.escape(tooltip, quote=True)}" '
            f'aria-label="{html.escape(tooltip, quote=True)}"'
            + (' disabled' if key in ("play", "sound") or (key in ("quick", "webp") and not ENABLED) else "")
            + f'>{label}</button>'
            for key, label, tooltip in TOOLS
        )
        cells.append(
            f'<div class="cell" data-feed="{index}">'
            f'<iframe id="player-{index}" '
            f'src="https://www.youtube.com/embed/{safe_id}'
            f'?autoplay=1'
            f'&amp;mute=1'
            f'&amp;playsinline=1'
            f'&amp;rel=0'
            f'&amp;controls=0'
            f'&amp;enablejsapi=1'
            f'&amp;origin={safe_origin}" '
            'allow="autoplay; encrypted-media; picture-in-picture; fullscreen" '
            'allowfullscreen></iframe>'
            f'<aside class="feed-toolbar">{buttons}</aside>'
            '</div>'
        )
    # Every user-originating string is HTML-escaped above; JS needs only the count.
    return f"""<!doctype html>
<html><head><meta name="referrer" content="origin"><style>
html, body {{ width:100%; height:100%; margin:0; background:#000; overflow:hidden; }}
body {{ display:flex; }}
.video-grid {{ display:grid; flex:1 1 auto; min-width:0; gap:2px; grid-template-columns:repeat({columns}, minmax(0, 1fr)); grid-template-rows:repeat({rows}, minmax(0, 1fr)); }}
.cell {{ display:flex; flex:1 1 0; min-width:0; min-height:0; overflow:hidden; }}
.cell.empty {{ box-sizing:border-box; display:block; padding:2px; background:#080808; }}
.placeholder-panel {{ box-sizing:border-box; width:100%; height:100%; border-radius:4px; background:#121212; color:#555555; display:flex; align-items:center; justify-content:center; font:700 20px "Segoe UI", sans-serif; text-align:center; overflow:hidden; white-space:nowrap; user-select:none; }}
iframe {{ flex:1 1 auto; width:0; min-width:0; height:100%; border:0; display:block; background:#000; }}
{toolbar_css()}
</style></head><body><div class="video-grid">{''.join(cells)}</div><script>
const cells = [...document.querySelectorAll('.cell[data-feed]')];
const cellsByIndex = new Map(cells.map(cell => [Number(cell.dataset.feed), cell]));
const players = new Map();
const defaults = {{link:'Link', quick:'Quick', webp:'WebP'}};
const feedbackTimers = new Map();
function button(index, action) {{
    return cellsByIndex.get(index)?.querySelector('[data-action="' + action + '"]');
}}
function updateButtons(index) {{
    const entry = players.get(index);
    if (!entry?.ready) return;
    try {{
        button(index, 'play').textContent = entry.player.getPlayerState() === 1 ? 'Pause' : 'Play';
        button(index, 'sound').textContent = entry.player.isMuted() ? 'Sound' : 'Mute';
    }} catch (_) {{}}
}}
window.onYouTubeIframeAPIReady = function() {{
    for (const cell of cells) {{
        const i = Number(cell.dataset.feed);
        try {{
            const entry = {{ready: false, player: null}};
            players.set(i, entry);
            entry.player = new YT.Player('player-' + i, {{events: {{
                onReady: () => {{
                    entry.ready = true;
                    button(i, 'play').disabled = false;
                    button(i, 'sound').disabled = false;
                    updateButtons(i);
                }},
                onStateChange: () => updateButtons(i)
            }}}});
        }} catch (_) {{}}
    }}
}};
const apiScript = document.createElement('script');
apiScript.src = 'https://www.youtube.com/iframe_api';
document.head.appendChild(apiScript);
for (const cell of cells) {{
    const index = Number(cell.dataset.feed);
    cell.querySelectorAll('button').forEach(btn => btn.addEventListener('click', async () => {{
        const action = btn.dataset.action;
        const entry = players.get(index);
        if (action === 'play' || action === 'sound') {{
            if (!entry?.ready) return;
            try {{
                const player = entry.player;
                if (action === 'play') {{
                    if (player.getPlayerState() === 1) player.pauseVideo();
                    else player.playVideo();
                }} else {{
                    if (player.isMuted()) player.unMute(); else player.mute();
                }}
                setTimeout(() => updateButtons(index), 120);
            }} catch (_) {{}}
        }} else {{
            try {{
                await window.pywebview.api.command(index, action);
            }} catch (_) {{
                setFeedback(index, action, 'Error', 2000);
            }}
        }}
        btn.blur();
    }}));
}}
function setFeedback(index, action, label, delay) {{
    const el = button(index, action);
    if (!el) return;
    const id = index + ':' + action;
    clearTimeout(feedbackTimers.get(id));
    el.textContent = label;
    if (delay) feedbackTimers.set(id, setTimeout(() => {{
        el.textContent = defaults[action] || el.textContent;
        feedbackTimers.delete(id);
    }}, delay));
}}
const quietUntil = new Map(
    cells.map(cell => [
        Number(cell.dataset.feed),
        performance.now() + 2200
    ])
);

function captureLayout() {{
    if (
        document.fullscreenElement ||
        document.webkitFullscreenElement ||
        document.visibilityState === 'hidden' ||
        !innerWidth ||
        !innerHeight
    ) return [];

    const result = [];
    const now = performance.now();

    for (const cell of cells) {{
        const i = Number(cell.dataset.feed);
        const entry = players.get(i);

        let playing = false;

        try {{
            playing = (
                entry?.ready &&
                entry.player.getPlayerState() === 1
            );
        }} catch (_) {{}}

        if (
            !playing ||
            cell.matches(':hover') ||
            cell.querySelector(
                '.feed-toolbar button:focus-visible'
            )
        ) {{
            quietUntil.set(i, now + 2200);
            continue;
        }}

        if (now < (quietUntil.get(i) || 0)) {{
            continue;
        }}

        const r = cell
            .querySelector('iframe')
            .getBoundingClientRect();

        if (r.width < 32 || r.height < 32) {{
            continue;
        }}

        result.push([
            i,
            Math.max(0, r.left / innerWidth),
            Math.max(0, r.top / innerHeight),
            Math.min(1, r.right / innerWidth),
            Math.min(1, r.bottom / innerHeight)
        ]);
    }}

    return result;
}}
let bridgeStarted = false;
async function pollBridge() {{
    try {{
        const feedback = await window.pywebview.api.poll(captureLayout());
        for (const item of feedback || []) setFeedback(...item);
        for (const cell of cells) updateButtons(Number(cell.dataset.feed));
    }} catch (_) {{}}
    setTimeout(pollBridge, 180);
}}
function startBridge() {{ if (!bridgeStarted) {{bridgeStarted = true; pollBridge();}} }}
window.addEventListener('pywebviewready', startBridge);
if (window.pywebview?.api) startBridge();
</script></body></html>""".encode("utf-8")


class _BrowserBridge:
    """The child process reports geometry and requests; the Tk parent owns capture."""
    def __init__(self, requests, feedback, feed_count):
        self._requests = requests
        self._feedback = feedback
        self._count = feed_count

    def command(self, index, action):
        if type(index) is int and 0 <= index < self._count and action in ("link", "quick", "webp"):
            self._requests.put_nowait(("command", index, action))
            return True
        return False

    def poll(self, layout):
        if isinstance(layout, list):
            try:
                self._requests.put_nowait(("layout", layout[:self._count]))
            except queue.Full:
                pass
        feedback = []
        while len(feedback) < 50:
            try:
                feedback.append(self._feedback.get_nowait())
            except queue.Empty:
                break
        return feedback


def run_youtube_webview(feeds, slot_count, title, playback_title=None,
                        requests=None, feedback=None, profile=None):
    """Run one isolated WebView containing all YouTube iframes for an output."""
    class WrapperHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, _format, *_args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), WrapperHandler)
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    page = _youtube_page(feeds, slot_count, playback_title or title, origin)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        bridge = _BrowserBridge(requests, feedback, len(feeds)) if requests is not None else None
        webview.create_window(title, origin + "/", width=960, height=600, hidden=True, js_api=bridge)
        webview.start(gui="edgechromium", private_mode=False, storage_path=profile or YOUTUBE_PROFILE_DIR)
    finally:
        server.shutdown()
        server.server_close()


def run_youtube_account(action):
    """Manage the persistent YouTube browser session."""
    title = f"{APP_TITLE} YouTube Account"

    if action == "signin":
        window = webview.create_window(
            title,
            "https://www.youtube.com/",
            width=520,
            height=700,
            hidden=False,
        )

        def check_login(attempt=0):
            try:
                result = window.evaluate_js(r"""
                    (() => {
                        const avatar =
                            document.querySelector('#avatar-btn') ||
                            document.querySelector('ytd-topbar-menu-button-renderer#avatar-btn');

                        const accountButton =
                            document.querySelector('button[aria-label*="Account"]') ||
                            document.querySelector('button[aria-label*="account"]');

                        const signIn =
                            document.querySelector('a[href*="accounts.google.com/ServiceLogin"]') ||
                            document.querySelector('ytd-button-renderer a[href*="ServiceLogin"]');

                        const signedIn =
                            (!!avatar || !!accountButton) && !signIn;

                        return {
                            signed_in: signedIn,
                            url: window.location.href,
                            title: document.title
                        };
                    })()
                """)

                signed_in = (
                    isinstance(result, dict)
                    and result.get("signed_in") is True
                )

                debug_log(
                    f"YOUTUBE_LOGIN_CHECK attempt={attempt} "
                    f"signed_in={signed_in} "
                    f"url={result.get('url') if isinstance(result, dict) else 'unknown'}"
                )

                if signed_in:
                    _set_youtube_signed_in(True)
                    debug_log("YOUTUBE_SIGNIN_DETECTED")
                    return

                # Give YouTube more time to finish rendering/login redirects.
                if attempt < 20:
                    window.evaluate_js(
                        "setTimeout(() => {}, 100)"
                    )
                    threading.Timer(
                        0.75,
                        lambda: check_login(attempt + 1)
                    ).start()
                    return

                # Do not overwrite an already-known signed-in session
                # just because the final DOM check was inconclusive.
                debug_log("YOUTUBE_SIGNIN_NOT_CONFIRMED")

            except Exception as exc:
                debug_log(
                    f"YOUTUBE_SIGNIN_CHECK_FAILED "
                    f"attempt={attempt} error={exc!r}"
                )

                if attempt < 20:
                    threading.Timer(
                        0.75,
                        lambda: check_login(attempt + 1)
                    ).start()

        def on_loaded(_window=None):
            threading.Timer(
                2.0,
                lambda: check_login(0)
            ).start()

        def on_closed():
            # The page may have just finished a Google → YouTube redirect.
            # Give the browser a moment before the final check.
            threading.Timer(
                0.5,
                lambda: check_login(0)
            ).start()

        window.events.loaded += on_loaded
        window.events.closed += on_closed

        webview.start(
            gui="edgechromium",
            private_mode=False,
            storage_path=YOUTUBE_PROFILE_DIR,
        )
        return

    if action == "signout":
        _set_youtube_signed_in(False)

        window = webview.create_window(
            title,
            "https://www.youtube.com/",
            width=520,
            height=700,
            hidden=True,
        )

        def clear_session():
            try:
                window.clear_cookies()
                _set_youtube_signed_in(False)
                window.destroy()
            except Exception as exc:
                debug_log(f"YOUTUBE_SIGNOUT_FAILED error={exc!r}")

        webview.start(
            clear_session,
            gui="edgechromium",
            private_mode=False,
            storage_path=YOUTUBE_PROFILE_DIR,
        )
        return


class YouTubeBrowser(ctk.CTkFrame):
    """One embedded browser surface containing a playback's YouTube feeds."""

    def __init__(self, master, feed_slots, slot_count, title):
        super().__init__(master, fg_color="#080808", corner_radius=6)
        self.feeds = [
            {
                "slot_index": slot_index,
                "video_id": youtube_video_id(feed["url"]),
                "source_url": feed["url"],
                "name": feed.get("name", "Source"),
                "credit_url": feed.get("credit_url"),
            }
            for slot_index, feed in feed_slots
            if youtube_video_id(feed.get("url", ""))
        ]
        if not self.feeds:
            raise ValueError("No supported YouTube URLs were provided.")

        self._closed = False
        self._hwnd = None
        self._attach_id = None
        self._poll_id = None
        self._layout = {}
        self._layout_at = 0.0
        self._requests = multiprocessing.Queue(maxsize=100)
        self._feedback = multiprocessing.Queue(maxsize=100)
        self._histories = [FrameHistory() for _ in self.feeds]
        self._actions = [
            FeedActions(self, feed["name"], feed["source_url"], self._histories[i],
                        lambda key, label, delay, i=i: self._send_feedback(i, key, label, delay),
                        feed["credit_url"])
            for i, feed in enumerate(self.feeds)
        ]
        self._profile = tempfile.TemporaryDirectory(prefix="downlink-youtube-", ignore_cleanup_errors=True)
        debug_log(f"YOUTUBE_PROFILE_CREATED path={self._profile.name}")
        self.process = None
        self.browser_title = f"{APP_TITLE} YouTube {uuid.uuid4().hex}"
        self.video_frame = tk.Frame(self, bg="black")
        self.video_frame.pack(fill="both", expand=True, padx=2, pady=2)
        debug_log(f"[{title}] YOUTUBE_BROWSER_START count={len(self.feeds)}")
        self.process = multiprocessing.Process(
            target=run_youtube_webview,
            args=(self.feeds, slot_count, self.browser_title, title,
                  self._requests, self._feedback, self._profile.name),
            daemon=True,
        )
        self.process.start()
        if platform.system() == "Windows":
            self._attach_id = self.after(100, self._attach)
        self._poll_id = self.after(120, self._poll_browser)

    def _send_feedback(self, index, key, label, delay):
        if not self._closed:
            try:
                self._feedback.put_nowait((index, key, label, delay))
            except queue.Full:
                pass

    def _poll_browser(self):
        self._poll_id = None
        if self._closed:
            return
        try:
            # Drain requests in order so a click and its associated snapshot agree.
            for _ in range(100):
                try:
                    message = self._requests.get_nowait()
                except queue.Empty:
                    break
                if message[0] == "layout":
                    layout = {}
                    for entry in message[1]:
                        if not isinstance(entry, (list, tuple)) or len(entry) != 5:
                            continue
                        index, *coords = entry
                        if type(index) is not int or not 0 <= index < len(self.feeds):
                            continue
                        try:
                            l, t, r, b = map(float, coords)
                            if 0 <= l < r <= 1 and 0 <= t < b <= 1:
                                layout[index] = (l, t, r, b)
                        except (ValueError, TypeError):
                            continue
                    self._layout = layout
                    self._layout_at = time.monotonic()
                elif message[0] == "command":
                    _, index, action = message
                    if 0 <= index < len(self._actions):
                        handler = {"link": "link", "quick": "quick", "webp": "webp"}.get(action)
                        if handler:
                            getattr(self._actions[index], handler)()
            visible = (self._hwnd and self.process.is_alive() and self.video_frame.winfo_ismapped()
                       and time.monotonic() - self._layout_at < 0.8)
            for index, history in enumerate(self._histories):
                if visible and index in self._layout:
                    capture_service.submit(
                        history,
                        self._hwnd,
                        self._layout[index],
                        avoid_cursor=True
                    )
                else:
                    capture_service.suspend(history)
        except (OSError, EOFError, tk.TclError):
            pass
        finally:
            if not self._closed and self.winfo_exists():
                self._poll_id = self.after(120, self._poll_browser)

    def _attach(self, attempts=0):
        self._attach_id = None
        if self._closed or not self.winfo_exists() or not self.process.is_alive():
            return
        from ctypes import wintypes
        u = ctypes.windll.user32
        u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u.FindWindowW.restype = wintypes.HWND
        u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        u.GetWindowLongW.restype = ctypes.c_long
        u.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        u.SetWindowLongW.restype = ctypes.c_long
        u.SetParent.argtypes = [wintypes.HWND, wintypes.HWND]
        u.SetParent.restype = wintypes.HWND
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.ShowWindow.restype = wintypes.BOOL
        hwnd = u.FindWindowW(None, self.browser_title)
        if hwnd:
            style = u.GetWindowLongW(hwnd, -16)
            chrome = 0x80000000 | 0x00C00000 | 0x00080000 | 0x00040000 | 0x00020000 | 0x00010000 | 0x00000080
            u.SetWindowLongW(hwnd, -16, (style | 0x40000000) & ~chrome)
            u.SetParent(hwnd, self.video_frame.winfo_id())
            u.ShowWindow(hwnd, 5)
            self._hwnd = hwnd
            self._resize(hwnd)
            self.video_frame.bind("<Configure>", lambda _event: self._resize(hwnd), add="+")
            debug_log(f"YOUTUBE_BROWSER_ATTACHED hwnd={hwnd}")
            return
        if attempts < 40:
            self._attach_id = self.after(250, lambda: self._attach(attempts + 1))

    def _resize(self, hwnd):
        if not self._closed and self.winfo_exists():
            from ctypes import wintypes
            fn = ctypes.windll.user32.SetWindowPos
            fn.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                           ctypes.c_int, ctypes.c_int, wintypes.UINT]
            fn.restype = wintypes.BOOL
            fn(hwnd, None, 0, 0, max(1, self.video_frame.winfo_width()),
               max(1, self.video_frame.winfo_height()), 0x0010 | 0x0040 | 0x0020)
            # Do not reuse a stale browser layout after resizing.
            self._layout_at = 0.0

    def stop(self):
        self.destroy()

    def destroy(self):
        if self._closed:
            return
        self._closed = True
        debug_log("YOUTUBE_BROWSER_STOP")
        for name in ("_attach_id", "_poll_id"):
            callback = getattr(self, name, None)
            if callback is not None:
                try:
                    self.after_cancel(callback)
                except tk.TclError:
                    pass
        for actions, history in zip(self._actions, self._histories):
            actions.close()
            capture_service.remove(history)
        if self.process and self.process.is_alive():
            self.process.terminate()
            self.process.join(timeout=1)
        for channel in (self._requests, self._feedback):
            channel.cancel_join_thread()
            channel.close()
        self._profile.cleanup()
        super().destroy()
