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
from waitress import profile
import webview

from platform_support import (
    initialize_native_platform,
    embed_gtk_webview,
    resize_x11_window,
)

from app_support import (
    APP_TITLE,
    YOUTUBE_PROFILE_DIR,
    YOUTUBE_SESSION_FILE,
    debug_log,
)

from streaming import youtube_video_id

from youtube_seek import YOUTUBE_SEEK_JS

from playback_controls import (
    FeedActions,
    credit_text,
    toolbar_css,
    toolbar_tools,
    transport_html,
    transport_css,
)

from youtube_live import (
    YOUTUBE_LIVE_JS,
    LiveStatusMonitor,
)

from webp_capture import (
    ENABLED,
    FrameHistory,
    capture_service,
)


webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False


def _set_youtube_signed_in(signed_in: bool):

    try:

        with open(
            YOUTUBE_SESSION_FILE,
            "w",
            encoding="utf-8",
        ) as file:

            json.dump(
                {"signed_in": signed_in},
                file,
            )

    except OSError as exc:

        debug_log(
            f"YOUTUBE_SESSION_WRITE_FAILED error={exc!r}"
        )


def youtube_signed_in() -> bool:

    try:

        with open(
            YOUTUBE_SESSION_FILE,
            "r",
            encoding="utf-8",
        ) as file:

            data = json.load(file)

            return bool(
                data.get("signed_in", False)
            )

    except (OSError, ValueError, TypeError):

        return False


def _youtube_page(
    feeds,
    slot_count,
    playback_title,
    origin="",
    custom_controls=True,
    cells_only=False,
):

    if slot_count <= 1:

        columns, rows = 1, 1

    elif slot_count <= 3:

        columns, rows = slot_count, 1

    elif slot_count == 4:

        columns, rows = 2, 2

    else:

        columns, rows = 3, (slot_count + 2) // 3


    feed_by_slot = {
        feed["slot_index"]: (feed["slot_index"], feed)
        for feed in feeds
    }

    cells = []

    for slot_index in range(slot_count):

        indexed_feed = feed_by_slot.get(slot_index)

        if indexed_feed is None:

            label = html.escape(
                f"{playback_title}: {slot_index + 1}"
            )

            cells.append(
                '<div class="cell empty">'
                f'<div class="placeholder-panel">{label}</div>'
                '</div>'
            )

            continue

        index, feed = indexed_feed

        safe_id = html.escape(
            feed["video_id"],
            quote=True,
        )

        safe_origin = html.escape(
            origin,
            quote=True,
        )

        buttons = "".join(
            f'<button type="button" data-action="{key}" '
            f'title="{html.escape(tooltip, quote=True)}" '
            f'aria-label="{html.escape(tooltip, quote=True)}"'

            + (
                ' disabled'
                if key in ("play", "sound")
                or (key in ("quick", "webp") and not ENABLED)
                else ""
            )

            + f'>{label}</button>'

            for key, label, tooltip
            in toolbar_tools(custom_controls)
        )

        cells.append(

            f'<div class="cell" '
            f'data-feed="{index}" '
            f'data-video-id="{safe_id}">'

            f'<div class="feed-view">'

            f'<iframe id="player-{index}" '
            f'src="https://www.youtube.com/embed/{safe_id}'

            f'?autoplay=1'
            f'&amp;mute=1'
            f'&amp;playsinline=1'
            f'&amp;rel=0'
            f'&amp;controls={0 if custom_controls else 1}'
            f'&amp;enablejsapi=1'
            f'&amp;origin={safe_origin}" '

            'allow="autoplay; encrypted-media; '
            'picture-in-picture; fullscreen" '
            'allowfullscreen></iframe>'

            f'<aside class="feed-toolbar">{buttons}</aside>'

            '</div>'

            f'{transport_html(custom_controls)}'

            '</div>'
        )


    if cells_only:
        return cells, columns, rows

    return f"""<!doctype html>

<html>

<head>

<meta name="referrer" content="origin">

<style>

html, body {{
    width: 100%;
    height: 100%;
    margin: 0;
    background: #000;
    overflow: hidden;
}}

body {{
    display: flex;
}}

.video-grid {{
    display: grid;
    flex: 1 1 auto;
    min-width: 0;
    gap: 2px;

    grid-template-columns:
        repeat({columns}, minmax(0, 1fr));

    grid-template-rows:
        repeat({rows}, minmax(0, 1fr));
}}

.cell {{
    display: flex;
    flex: 1 1 0;
    min-width: 0;
    min-height: 0;
    overflow: hidden;
}}

.cell.empty {{
    box-sizing: border-box;
    display: block;
    padding: 2px;
    background: #080808;
}}

.placeholder-panel {{
    box-sizing: border-box;
    width: 100%;
    height: 100%;
    border-radius: 4px;
    background: #121212;
    color: #555555;
    display: flex;
    align-items: center;
    justify-content: center;
    font: 700 20px "Segoe UI", sans-serif;
    text-align: center;
    overflow: hidden;
    white-space: nowrap;
    user-select: none;
}}

iframe {{
    flex: 1 1 auto;
    width: 0;
    min-width: 0;
    height: 100%;
    border: 0;
    display: block;
    background: #000;
}}

{toolbar_css()}

{transport_css()}

</style>

</head>

<body>

<div class="video-grid">
    {''.join(cells)}
</div>

<script>

const cells = [
    ...document.querySelectorAll('.cell[data-feed]')
];

const cellsByIndex = new Map(
    cells.map(
        cell => [Number(cell.dataset.feed), cell]
    )
);

const players = new Map();

const defaults = {{
    link: 'Link',
    quick: 'Quick',
    webp: 'WebP',
    refresh: 'Refresh'
}};

const feedbackTimers = new Map();


function button(index, action) {{

    return cellsByIndex.get(index)?.querySelector(
        '[data-action="' + action + '"]'
    );
}}


{YOUTUBE_LIVE_JS}

{YOUTUBE_SEEK_JS}


function updateButtons(index) {{

    const cell = cellsByIndex.get(index);
    const entry = players.get(index);

    const full = button(index, 'fullscreen');

    if (full) {{

        full.textContent =
            document.fullscreenElement === cell
                ? 'Grid'
                : 'Full';
    }}

    if (!entry?.ready)
        return;

    updateSeek(index);
    updateLiveStatus(index);

    try {{

        const p = entry.player;

        const playing =
            p.getPlayerState() === 1;

        const volume =
            Math.round(p.getVolume());

        const muted =
            p.isMuted() || volume === 0;

        button(index, 'play').textContent =
            playing ? 'Pause' : 'Play';

        if (performance.now() < entry.volumeChangingUntil)
            return;

        if (volume > 0)
            entry.volume = volume;

        button(index, 'sound').textContent =
            muted ? 'Unmute' : 'Mute';

        const slider = cell.querySelector(
            'input[data-action="volume"]'
        );

        if (slider) {{

            slider.value =
                muted ? 0 : volume;

            cell.querySelector(
                '.volume-value'
            ).textContent =
                slider.value + '%';
        }}

    }} catch (_) {{}}
}}


function applyVolume(index, value) {{

    const entry = players.get(index);

    if (!entry?.ready)
        return;

    value = Math.max(
        0,
        Math.min(100, Math.round(value))
    );

    entry.volumeChangingUntil =
        performance.now() + 350;

    if (value > 0) {{

        entry.volume = value;

        entry.player.setVolume(value);

        entry.player.unMute();

    }} else {{

        entry.player.mute();
    }}

    const cell = cellsByIndex.get(index);

    const slider = cell.querySelector(
        'input[data-action="volume"]'
    );

    if (slider) {{

        slider.value = value;

        cell.querySelector(
            '.volume-value'
        ).textContent =
            value + '%';
    }}

    button(index, 'sound').textContent =
        value ? 'Mute' : 'Unmute';
}}


function startPlayer(cell) {{

        const i = Number(cell.dataset.feed);
        if (players.has(i)) return;

        try {{

            const entry = {{
                ready: false,
                player: null,
                volume: 80,
                volumeChangingUntil: 0
            }};

            players.set(i, entry);

            entry.player = new YT.Player(

                'player-' + i,

                {{
                    events: {{

                        onReady: () => {{

                            if (players.get(i) !== entry) return;
                            entry.ready = true;

                            button(
                                i,
                                'play'
                            ).disabled = false;

                            button(
                                i,
                                'sound'
                            ).disabled = false;

                            const slider =
                                cell.querySelector(
                                    'input[data-action="volume"]'
                                );

                            if (slider) {{

                                entry.player.setVolume(80);

                                slider.disabled = false;
                            }}

                            updateButtons(i);
                        }},

                        onStateChange: () => {{
                            if (players.get(i) === entry) updateButtons(i);
                        }}
                    }}
                }}
            );

        }} catch (_) {{ players.delete(i); }}
}}

window.onYouTubeIframeAPIReady = function() {{
    for (const cell of cells) startPlayer(cell);
}};

const apiScript =
    document.createElement('script');

apiScript.src =
    'https://www.youtube.com/iframe_api';

document.head.appendChild(apiScript);


function bindControls(cell) {{

    const index = Number(cell.dataset.feed);

    const slider = cell.querySelector(
        'input[data-action="volume"]'
    );

    if (slider) {{

        slider.addEventListener(
            'input',
            () => {{

                try {{

                    applyVolume(
                        index,
                        Number(slider.value)
                    );

                }} catch (_) {{}}
            }}
        );

        slider.addEventListener(
            'pointerup',
            () => slider.blur()
        );
    }}

        cell.querySelectorAll('button[data-action]').forEach(

        btn => btn.addEventListener(
            'click',
            async () => {{

                const action =
                    btn.dataset.action;

                const entry =
                    players.get(index);


                if (action === 'live' || action === 'refresh') {{

                    try {{

                        refreshFeed(index);

                        if (action === 'refresh') {{

                            setFeedback(
                                index,
                                'refresh',
                                'Wait',
                                2000
                            );
                        }}

                    }} catch (_) {{

                        if (action === 'refresh') {{

                            setFeedback(
                                index,
                                'refresh',
                                'Error',
                                2000
                            );
                        }}
                    }}

                }} else if (
                    action === 'fullscreen'
                ) {{

                    try {{

                        if (document.fullscreenElement) {{

                            await document.exitFullscreen();

                        }} else {{

                            await cell.requestFullscreen();
                        }}

                    }} catch (_) {{}}

                    updateButtons(index);

                }} else if (
                    action === 'play' ||
                    action === 'sound'
                ) {{

                    if (!entry?.ready)
                        return;

                    try {{

                        const player = entry.player;

                        if (action === 'play') {{

                            if (
                                player.getPlayerState() === 1
                            ) {{

                                player.pauseVideo();

                            }} else {{

                                player.playVideo();
                            }}

                        }} else {{

                            const current =
                                player.getVolume();

                            const muted =
                                player.isMuted() ||
                                current === 0;

                            applyVolume(
                                index,
                                muted
                                    ? (entry.volume || 80)
                                    : 0
                            );
                        }}

                        setTimeout(
                            () => updateButtons(index),
                            400
                        );

                    }} catch (_) {{}}

                }} else {{

                    try {{

                        await window.pywebview.api.command(
                            index,
                            action,
                            layoutRevision
                        );

                    }} catch (_) {{

                        setFeedback(
                            index,
                            action,
                            'Error',
                            2000
                        );
                    }}
                }}

                btn.blur();

            }}
        )
    );
}}


for (const cell of cells) bindControls(cell);

function refreshFeed(index) {{

    const cell = cellsByIndex.get(index);
    const entry = players.get(index);

    const id = cell?.dataset.videoId;

    if (!cell || !id)
        return;

    // Reset live monitoring.
    liveSamples.delete(index);

    // Reset any pending seek operation.
    const seek = seekStates.get(index);

    if (seek) {{

        seek.pending = null;
        seek.dragging = false;
        seek.dirty = false;

        cell.classList.remove('is-scrubbing');
    }}

    // Allow the player to settle before WebP capture resumes.
    quietUntil.set(
        index,
        performance.now() + YT_UI_SETTLE_MS
    );

    if (entry?.ready && entry.player) {{

        const p = entry.player;

        const volume = p.getVolume();

        const muted =
            p.isMuted() || volume === 0;

        // Reload this individual feed.
        p.loadVideoById(id);

        // Restore audio settings.
        p.setVolume(volume);

        if (muted) {{

            p.mute();

        }} else {{

            p.unMute();
        }}

        updateButtons(index);

    }} else {{

        // Fallback if the YouTube API is not ready.
        const iframe = cell.querySelector('iframe');

        if (!iframe)
            throw new Error('Feed unavailable');

        iframe.src = iframe.src;
    }}
}}

function setFeedback(index, action, label, delay) {{

    const el = button(index, action);

    if (!el)
        return;

    const id = index + ':' + action;

    clearTimeout(
        feedbackTimers.get(id)
    );

    el.textContent = label;

    if (delay) {{

        feedbackTimers.set(

            id,

            setTimeout(
                () => {{

                    el.textContent =
                        defaults[action] ||
                        el.textContent;

                    feedbackTimers.delete(id);

                }},
                delay
            )
        );
    }}
}}


const YT_UI_SETTLE_MS = 5000;

const quietUntil = new Map(

    cells.map(
        cell => [

            Number(cell.dataset.feed),

            performance.now() + YT_UI_SETTLE_MS
        ]
    )
);


function isFullscreen() {{

    return Boolean(

        document.fullscreenElement ||

        document.webkitFullscreenElement
    );
}}


function bindQuiet(cell) {{

    const i = Number(cell.dataset.feed);
    quietUntil.set(i, performance.now() + YT_UI_SETTLE_MS);

    const delay = () => quietUntil.set(
        i,
        performance.now() + YT_UI_SETTLE_MS
    );

    cell.addEventListener(
        'pointerenter',
        delay
    );

    cell.addEventListener(
        'pointerleave',
        delay
    );
}}


for (const cell of cells) bindQuiet(cell);

let layoutRevision = 0;

function applyConfiguration(config) {{
    if (!config || config.revision <= layoutRevision)
        return;

    const grid = document.querySelector('.video-grid');

    grid.style.gridTemplateColumns =
        'repeat(' + config.columns + ', minmax(0, 1fr))';

    grid.style.gridTemplateRows =
        'repeat(' + config.rows + ', minmax(0, 1fr))';

    function removePlayer(cell) {{
        if (!cell || cell.dataset.feed === undefined)
            return;

        const i = Number(cell.dataset.feed);
        const entry = players.get(i);

        players.delete(i);
        cellsByIndex.delete(i);
        seekStates.delete(i);
        liveSamples.delete(i);
        quietUntil.delete(i);

        for (const [key, timer] of feedbackTimers) {{
            if (key.startsWith(i + ':')) {{
                clearTimeout(timer);
                feedbackTimers.delete(key);
            }}
        }}

        try {{
            entry?.player?.destroy();
        }} catch (_) {{}}
    }}

    for (let i = 0; i < config.cells.length; i++) {{
        const current = grid.children[i];
        const template = document.createElement('template');

        template.innerHTML = config.cells[i];

        const next = template.content.firstElementChild;

        if (current && current.dataset.videoId === next.dataset.videoId) {{
            if (current.dataset.feed === undefined)
                current.querySelector('.placeholder-panel').textContent =
                    next.querySelector('.placeholder-panel').textContent;

            continue;
        }}

        removePlayer(current);

        if (current)
            current.replaceWith(next);
        else
            grid.appendChild(next);

        if (next.dataset.feed !== undefined) {{
            const index = Number(next.dataset.feed);

            cellsByIndex.set(index, next);

            bindSeek(next);
            bindControls(next);
            bindQuiet(next);

            if (window.YT?.Player)
                startPlayer(next);
        }}
    }}

    while (grid.children.length > config.cells.length) {{
        const cell = grid.lastElementChild;

        removePlayer(cell);
        cell.remove();
    }}

    cells.splice(
        0,
        cells.length,
        ...grid.querySelectorAll('.cell[data-feed]')
    );

    layoutRevision = config.revision;
}}

function captureLayout() {{

    const now = performance.now();

    if (
        isFullscreen() ||
        document.visibilityState === 'hidden' ||
        !innerWidth ||
        !innerHeight
    ) {{

        for (const cell of cells) {{

            quietUntil.set(

                Number(cell.dataset.feed),

                now + YT_UI_SETTLE_MS
            );
        }}

        return [];
    }}

    const result = [];

    for (const cell of cells) {{

        const i = Number(cell.dataset.feed);

        const entry = players.get(i);

        let playing = false;

        try {{

            playing =
                entry?.ready &&
                entry.player.getPlayerState() === 1;

        }} catch (_) {{}}

        if (
            !playing ||
            cell.matches(':hover, .is-scrubbing') ||
            cell.querySelector(
                '.feed-toolbar button:focus-visible, ' +
                '.transport-controls :focus-visible'
            )
        ) {{

            quietUntil.set(
                i,
                now + YT_UI_SETTLE_MS
            );

            continue;
        }}

        if (
            now < (quietUntil.get(i) || 0)
        ) {{
            continue;
        }}

        const r = cell.querySelector(
            'iframe'
        ).getBoundingClientRect();

        if (r.width < 32 || r.height < 32)
            continue;

        result.push([

            i,

            Math.max(
                0,
                r.left / innerWidth
            ),

            Math.max(
                0,
                r.top / innerHeight
            ),

            Math.min(
                1,
                r.right / innerWidth
            ),

            Math.min(
                1,
                r.bottom / innerHeight
            )
        ]);
    }}

    return result;
}}


let bridgeStarted = false;
let bridgeBusy = false;
let bridgeTimer = null;
let nextControlUpdate = 0;


async function pollBridge() {{

    if (bridgeBusy)
        return;

    bridgeBusy = true;

    clearTimeout(bridgeTimer);

    try {{

        const response =
            await window.pywebview.api.poll(
                captureLayout(),
                isFullscreen(),
                layoutRevision
            );

        applyConfiguration(response.config);
        for (const item of response.feedback || []) {{

            setFeedback(...item);
        }}

        const now = performance.now();

        if (now >= nextControlUpdate) {{

            nextControlUpdate = now + 1000;

            for (const cell of cells) {{

                updateButtons(
                    Number(cell.dataset.feed)
                );
            }}
        }}

    }} catch (_) {{

    }} finally {{

        bridgeBusy = false;

        bridgeTimer = setTimeout(
            pollBridge,
            180
        );
    }}
}}


document.addEventListener(

    'fullscreenchange',

    () => {{

        if (bridgeStarted)
            pollBridge();
    }}
);


function startBridge() {{

    if (!bridgeStarted) {{

        bridgeStarted = true;

        pollBridge();
    }}
}}


window.addEventListener(
    'pywebviewready',
    startBridge
);

if (window.pywebview?.api)
    startBridge();

</script>

</body>

</html>""".encode("utf-8")



class _BrowserBridge:
    def __init__(
        self, requests, feedback, slot_count,
        updates, origin, custom_controls, monitor
    ):
        self._requests = requests
        self._feedback = feedback
        self._count = slot_count
        self._updates = updates
        self._origin = origin
        self._custom_controls = custom_controls
        self._monitor = monitor

        self._config = None
        self._revision = 0
        self._lock = threading.Lock()

    def command(self, index, action, revision=0):
        if (
            type(index) is int
            and 0 <= index < self._count
            and revision == self._revision
            and action in ("link", "quick", "webp")
        ):
            self._requests.put_nowait((
                "command", index, action, revision
            ))

            return True

        return False

    def poll(self, layout, fullscreen=False, revision=0):
        with self._lock:
            latest = None

            if self._updates is not None:
                while True:
                    try:
                        latest = self._updates.get_nowait()
                    except queue.Empty:
                        break

            if latest is not None:
                self._revision, feeds, self._count, title = latest

                self._monitor.set_feeds(
                    feeds if self._custom_controls else []
                )

                cells, columns, rows = _youtube_page(
                    feeds,
                    self._count,
                    title,
                    self._origin,
                    self._custom_controls,
                    cells_only=True
                )

                self._config = {
                    "revision": self._revision,
                    "cells": cells,
                    "columns": columns,
                    "rows": rows
                }

            if isinstance(layout, list) and revision == self._revision:
                try:
                    self._requests.put_nowait((
                        "layout",
                        layout[:self._count],
                        bool(fullscreen),
                        revision
                    ))

                except queue.Full:
                    pass

            feedback = []

            while len(feedback) < 50:
                try:
                    feedback.append(
                        self._feedback.get_nowait()
                    )

                except queue.Empty:
                    break

            return {
                "feedback": (
                    feedback
                    if revision == self._revision
                    else []
                ),
                "config": (
                    self._config
                    if revision != self._revision
                    else None
                )
            }


def run_youtube_webview(
    feeds,
    slot_count,
    title,
    playback_title=None,
    requests=None,
    feedback=None,
    profile=None,
    custom_controls=True,
    updates=None,
    native_parent=None,
):

    """Run an isolated WebView for each playback output."""

    initialize_native_platform()

    monitor = LiveStatusMonitor(
        feeds if custom_controls else []
    )


    class WrapperHandler(
        http.server.BaseHTTPRequestHandler
    ):

        def do_GET(self):

            if self.path.split("?", 1)[0] == "/live-status":

                body = json.dumps(
                    monitor.snapshot()
                ).encode("utf-8")

                self.send_response(200)

                self.send_header(
                    "Content-Type",
                    "application/json",
                )

                self.send_header(
                    "Content-Length",
                    str(len(body)),
                )

                self.send_header(
                    "Cache-Control",
                    "no-store",
                )

                self.end_headers()

                self.wfile.write(body)

                return

            self.send_response(200)

            self.send_header(
                "Content-Type",
                "text/html; charset=utf-8",
            )

            self.send_header(
                "Content-Length",
                str(len(page)),
            )

            self.end_headers()

            self.wfile.write(page)

        def log_message(self, _format, *_args):

            return


    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0),
        WrapperHandler,
    )

    origin = (
        f"http://127.0.0.1:"
        f"{server.server_address[1]}"
    )

    page = _youtube_page(
        feeds,
        slot_count,
        playback_title or title,
        origin,
        custom_controls,
    )

    threading.Thread(
        target=server.serve_forever,
        daemon=True,
    ).start()

    try:

        bridge = (
            _BrowserBridge(
                requests,
                feedback,
                slot_count, updates, origin, custom_controls, monitor,
            )
            if requests is not None
            else None
        )

        window = webview.create_window(
            title,
            origin + "/",
            width=960,
            height=600,
            hidden=native_parent is None,
            frameless=native_parent is not None,
            js_api=bridge,
        )

        if native_parent is not None:

            def prepare_native_window():
                try:
                    xid = embed_gtk_webview(
                        window,
                        native_parent,
                    )

                    requests.put(
                        ("native_window", xid)
                    )

                except Exception as exc:
                    requests.put(
                        ("native_error", str(exc))
                    )

            window.events.before_show += prepare_native_window

        import platform
        def get_webview_backend():

            system = platform.system()

            if system == "Windows":
                return "edgechromium"

            if system == "Linux":
                return "gtk"

            raise RuntimeError(
                f"Unsupported operating system: {system}"
        )

        webview.start(
            gui=get_webview_backend(),
            private_mode=False,
            storage_path=profile or YOUTUBE_PROFILE_DIR,
        )

    finally:

        monitor.close()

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
                            document.querySelector(
                                'ytd-topbar-menu-button-renderer#avatar-btn'
                            );

                        const accountButton =
                            document.querySelector(
                                'button[aria-label*="Account"]'
                            ) ||
                            document.querySelector(
                                'button[aria-label*="account"]'
                            );

                        const signIn =
                            document.querySelector(
                                'a[href*="accounts.google.com/ServiceLogin"]'
                            ) ||
                            document.querySelector(
                                'a[href*="accounts.google.com/AccountChooser"]'
                            );

                        const signedIn =
                            (!!avatar || !!accountButton) &&
                            !signIn;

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

                    debug_log(
                        "YOUTUBE_SIGNIN_DETECTED"
                    )

                    return

                if attempt < 20:

                    window.evaluate_js(
                        "setTimeout(() => {}, 100)"
                    )

                    threading.Timer(

                        0.75,

                        lambda: check_login(attempt + 1)

                    ).start()

                    return

                debug_log(
                    "YOUTUBE_SIGNIN_NOT_CONFIRMED"
                )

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

                debug_log(
                    f"YOUTUBE_SIGNOUT_FAILED error={exc!r}"
                )

        webview.start(

            clear_session,

            gui="edgechromium",

            private_mode=False,

            storage_path=YOUTUBE_PROFILE_DIR,
        )

        return


class YouTubeBrowser(ctk.CTkFrame):

    """Embedded browser surface containing all YouTube feeds."""

    def __init__(
        self,
        master,
        feed_slots,
        slot_count,
        title,
        custom_controls=True,
    ):

        super().__init__(
            master,
            fg_color="#080808",
            corner_radius=6,
        )

        self.feeds = self._feed_map(feed_slots)
        if not self.feeds:

            raise ValueError(
                "No supported YouTube URLs were provided."
            )

        self._closed = False

        self._hwnd = None
        self._attach_id = None
        self._poll_id = None

        self._layout = {}
        self._layout_at = 0.0

        self._requests = multiprocessing.Queue(
            maxsize=100
        )

        self._feedback = multiprocessing.Queue(
            maxsize=100
        )

        self._histories = {}
        self._actions = {}
        self._slot_count = slot_count
        self._playback_title = title
        self._revision = 0
        self._updates = multiprocessing.Queue()

        for index, feed in self.feeds.items():
            self._add_actions(index, feed)

        self._profile = tempfile.TemporaryDirectory(

            prefix="downlink-youtube-",

            ignore_cleanup_errors=True,
        )

        debug_log(
            f"YOUTUBE_PROFILE_CREATED path={self._profile.name}"
        )

        self.process = None

        self.browser_title = (
            f"{APP_TITLE} YouTube {uuid.uuid4().hex}"
        )

        self.video_frame = tk.Frame(
            self,
            bg="black",
        )

        self.video_frame.pack(

            fill="both",

            expand=True,

            padx=2,

            pady=2,
        )

        debug_log(
            f"[{title}] YOUTUBE_BROWSER_START "
            f"count={len(self.feeds)}"
        )

        native_parent = (
            int(self.video_frame.winfo_id())
            if platform.system() == "Linux"
            else None
        )

        self.process = multiprocessing.Process(
            target=run_youtube_webview,
            args=(
                list(self.feeds.values()),
                slot_count,
                self.browser_title,
                title,
                self._requests,
                self._feedback,
                self._profile.name,
                custom_controls,
                self._updates,
                native_parent,
            ),
            daemon=True,
        )

        self.process.start()

        if platform.system() == "Windows":

            self._attach_id = self.after(

                100,

                self._attach,
            )

        self._poll_id = self.after(

            120,

            self._poll_browser,
        )



    @staticmethod
    def _feed_map(feed_slots):
        return {
            index: {
                "slot_index": index,
                "video_id": youtube_video_id(feed["url"]),
                "source_url": feed["url"],
                "name": feed.get("name", "Source"),
                "credit_url": feed.get("credit_url")
            }

            for index, feed in feed_slots
            if youtube_video_id(feed.get("url", ""))
        }

    def _add_actions(self, index, feed):
        history = FrameHistory()

        self._histories[index] = history

        self._actions[index] = FeedActions(
            self,
            feed["name"],
            feed["source_url"],
            history,
            lambda key, label, delay: self._send_feedback(
                index, key, label, delay
            ),
            feed["credit_url"]
        )

    def update_feeds(self, feed_slots, slot_count, title):
        updated = self._feed_map(feed_slots)

        if (
            updated == self.feeds
            and slot_count == self._slot_count
            and title == self._playback_title
        ):
            return

        for i, old in self.feeds.items():
            new = updated.get(i)

            if new is None or new["video_id"] != old["video_id"]:
                self._actions.pop(i).close()
                capture_service.remove(self._histories.pop(i))

            else:
                self._actions[i].title = new["name"]

                self._actions[i].credit = credit_text(
                    new["name"],
                    new["source_url"],
                    new["credit_url"]
                )

        for i, feed in updated.items():
            if i not in self._actions:
                self._add_actions(i, feed)

        self.feeds = updated
        self._slot_count = slot_count
        self._playback_title = title

        self._revision += 1
        self._layout = {}
        self._layout_at = 0.0

        for history in self._histories.values():
            capture_service.suspend(history)

        self._updates.put((
            self._revision,
            list(updated.values()),
            slot_count,
            title
        ))

    def _send_feedback(
        self,
        index,
        key,
        label,
        delay,
    ):

        if not self._closed:

            try:

                self._feedback.put_nowait(

                    (
                        index,
                        key,
                        label,
                        delay,
                    )
                )

            except queue.Full:

                pass


    def _set_parent_fullscreen(self, active):

        window = self.winfo_toplevel()

        setter = getattr(

            window,

            "set_youtube_fullscreen",

            None,
        )

        if setter is not None:

            setter(self, active)


    def _poll_browser(self):

        self._poll_id = None

        if self._closed:
            return

        try:

            for _ in range(100):

                try:

                    message = self._requests.get_nowait()

                except queue.Empty:

                    break

                if message[0] == "native_window":

                    self._hwnd = int(message[1])

                    self._resize(self._hwnd)

                    self.video_frame.bind(
                        "<Configure>",
                        lambda _event: self._resize(self._hwnd),
                        add="+",
                    )

                    debug_log(
                        f"YOUTUBE_BROWSER_ATTACHED xid={self._hwnd}"
                    )

                elif message[0] == "native_error":

                    self._show_native_error(message[1])

                elif message[0] == "layout" and message[3] == self._revision:

                    fullscreen = (
                        bool(message[2])
                        if len(message) > 2
                        else False
                    )

                    self._set_parent_fullscreen(
                        fullscreen
                    )

                    layout = {}

                    for entry in message[1]:

                        if (
                            not isinstance(entry, (list, tuple))
                            or len(entry) != 5
                        ):

                            continue

                        index, *coords = entry

                        if (
                            type(index) is not int
                            or index not in self.feeds
                        ):

                            continue

                        try:

                            l, t, r, b = map(
                                float,
                                coords,
                            )

                            if (
                                0 <= l < r <= 1
                                and 0 <= t < b <= 1
                            ):

                                layout[index] = (
                                    l, t, r, b
                                )

                        except (ValueError, TypeError):

                            continue

                    self._layout = layout

                    self._layout_at = (
                        time.monotonic()
                    )

                elif message[0] == "command":

                    _, index, action, revision = message

                    if revision == self._revision and index in self._actions:

                        handler = {

                            "link": "link",

                            "quick": "quick",

                            "webp": "webp",

                        }.get(action)

                        if handler:

                            getattr(
                                self._actions[index],
                                handler,
                            )()

            if not self.process.is_alive():

                self._set_parent_fullscreen(False)

            visible = (
                ENABLED
                and self._hwnd
                and self.process.is_alive()
                and self.video_frame.winfo_ismapped()
                and time.monotonic() - self._layout_at < 0.8
            )

            for index, history in self._histories.items():

                if visible and index in self._layout:

                    capture_service.submit(

                        history,

                        self._hwnd,

                        self._layout[index],

                        avoid_cursor=True,
                    )

                else:

                    capture_service.suspend(
                        history
                    )

        except (OSError, EOFError, tk.TclError):

            pass

        finally:

            if (
                not self._closed
                and self.winfo_exists()
            ):

                self._poll_id = self.after(

                    120,

                    self._poll_browser,
                )


    def _show_native_error(self, message):

        debug_log(
            f"YOUTUBE_NATIVE_ERROR {message}"
        )

        if self.process.is_alive():
            self.process.terminate()

        self._hwnd = None

        tk.Label(
            self.video_frame,
            text=f"YouTube browser error: {message}",
            bg="black",
            fg="white",
            wraplength=450,
        ).pack(
            fill="both",
            expand=True,
        )

    def _attach(self, attempts=0):

        self._attach_id = None

        if (
            self._closed
            or not self.winfo_exists()
            or not self.process.is_alive()
        ):

            return

        from ctypes import wintypes

        u = ctypes.windll.user32

        u.FindWindowW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
        ]

        u.FindWindowW.restype = wintypes.HWND

        u.GetWindowLongW.argtypes = [
            wintypes.HWND,
            ctypes.c_int,
        ]

        u.GetWindowLongW.restype = ctypes.c_long

        u.SetWindowLongW.argtypes = [
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_long,
        ]

        u.SetWindowLongW.restype = ctypes.c_long

        u.SetParent.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
        ]

        u.SetParent.restype = wintypes.HWND

        u.ShowWindow.argtypes = [
            wintypes.HWND,
            ctypes.c_int,
        ]

        u.ShowWindow.restype = wintypes.BOOL

        hwnd = u.FindWindowW(

            None,

            self.browser_title,
        )

        if hwnd:

            style = u.GetWindowLongW(
                hwnd,
                -16,
            )

            chrome = (

                0x80000000
                | 0x00C00000
                | 0x00040000
                | 0x00080000
                | 0x00020000
                | 0x00010000
                | 0x00000080
            )

            u.SetWindowLongW(

                hwnd,

                -16,

                (style | 0x40000000) & ~chrome,
            )

            u.SetParent(

                hwnd,

                self.video_frame.winfo_id(),
            )

            u.ShowWindow(
                hwnd,
                5,
            )

            self._hwnd = hwnd

            self._resize(hwnd)

            self.video_frame.bind(

                "<Configure>",

                lambda _event: self._resize(hwnd),

                add="+",
            )

            debug_log(
                f"YOUTUBE_BROWSER_ATTACHED hwnd={hwnd}"
            )

            return

        if attempts < 40:

            self._attach_id = self.after(

                250,

                lambda: self._attach(
                    attempts + 1
                ),
            )


    def _resize(self, hwnd):

        if platform.system() == "Linux":

            if self._closed or not hwnd:
                return

            success = resize_x11_window(
                hwnd,
                self.video_frame.winfo_id(),
                self.video_frame.winfo_width(),
                self.video_frame.winfo_height(),
            )

            if not success:
                if self.process.is_alive():
                    self._show_native_error(
                        "Could not resize embedded X11 window."
                    )

            self._layout_at = 0.0

            return

        if (
            not self._closed
            and self.winfo_exists()
        ):

            from ctypes import wintypes

            fn = ctypes.windll.user32.SetWindowPos

            fn.argtypes = [

                wintypes.HWND,

                wintypes.HWND,

                ctypes.c_int,

                ctypes.c_int,

                ctypes.c_int,

                ctypes.c_int,

                wintypes.UINT,
            ]

            fn.restype = wintypes.BOOL

            fn(

                hwnd,

                None,

                0,

                0,

                max(
                    1,
                    self.video_frame.winfo_width(),
                ),

                max(
                    1,
                    self.video_frame.winfo_height(),
                ),

                0x0010 | 0x0040 | 0x0020,
            )

            self._layout_at = 0.0


    def stop(self):

        self.destroy()


    def destroy(self):

        if self._closed:
            return

        self._closed = True

        debug_log(
            "YOUTUBE_BROWSER_STOP"
        )

        for name in ("_attach_id", "_poll_id"):

            callback = getattr(
                self,
                name,
                None,
            )

            if callback is not None:

                try:

                    self.after_cancel(callback)

                except tk.TclError:

                    pass

        for index, actions in self._actions.items():
            history = self._histories[index]

            actions.close()

            capture_service.remove(
                history
            )

        if (
            self.process
            and self.process.is_alive()
        ):

            self.process.terminate()

            self.process.join(timeout=1)

        for channel in (

            self._requests,

            self._feedback,
            self._updates,

        ):

            channel.cancel_join_thread()

            channel.close()

        self._profile.cleanup()

        super().destroy()