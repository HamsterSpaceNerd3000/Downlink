"""Shared toolbar design, credit formatting and WebP actions for every feed."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import threading
import tkinter as tk
from tkinter import messagebox
import time

import customtkinter as ctk

from app_support import debug_log
from webp_capture import (
    ENABLED,
    ExportOptions,
    clip_seconds,
    save_webp,
)


TOOLBAR_WIDTH = 64
TOOLBAR_BG = "#1b1e23"

BUTTON_BG = "#252a31"
BUTTON_HOVER = "#343b45"
BUTTON_BORDER = "#4a525e"

BUTTON_WIDTH = 54
BUTTON_HEIGHT = 28
BUTTON_GAP = 3
BUTTON_FONT = 12


TOOLS = (
    ("link", "Link", "Copy formatted source credit"),
    ("play", "Play", "Play or pause"),
    ("sound", "Unmute", "Mute or unmute"),
    ("quick", "Quick", "Save the previous 30 seconds as WebP"),
    ("webp", "WebP", "Choose WebP export options"),
    ("refresh", "Refresh", "Refresh this feed")
)


_EXPORTS = ThreadPoolExecutor(
    max_workers=1,
    thread_name_prefix="Downlink WebP",
)

_EXPORT_SLOTS = threading.BoundedSemaphore(4)


def credit_text(title, source_url, credit_url=None):

    name = (
        str(title or "Source")
        .replace("\\", "\\\\")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )

    url = (
        str(credit_url or source_url)
        .replace("<", "%3C")
        .replace(">", "%3E")
        .replace("\r", "")
        .replace("\n", "")
    )

    return f"[ Credit: [{name}](<{url}>) ]"


def toolbar_tools(custom_controls=False):

    return tuple(
        tool for tool in TOOLS
        if not custom_controls
        or tool[0] not in ("play", "sound")
    )


def build_toolbar(
    master,
    commands,
    custom_controls=False,
):

    tools = toolbar_tools(custom_controls)

    toolbar = ctk.CTkFrame(
        master,
        fg_color=TOOLBAR_BG,
        corner_radius=0,
        width=TOOLBAR_WIDTH,
    )

    toolbar.grid_propagate(False)
    toolbar.grid_columnconfigure(0, weight=1)

    buttons = {}

    for row, (key, label, _) in enumerate(tools):

        btn = ctk.CTkButton(
            toolbar,
            text=label,
            width=BUTTON_WIDTH,
            height=BUTTON_HEIGHT,
            corner_radius=4,
            fg_color=BUTTON_BG,
            hover_color=BUTTON_HOVER,
            border_width=1,
            border_color=BUTTON_BORDER,
            text_color="#fff",
            font=ctk.CTkFont(size=BUTTON_FONT),
            command=commands[key],
            state=(
                "disabled"
                if key in ("quick", "webp") and not ENABLED
                else "normal"
            ),
        )

        btn.grid(
            row=row,
            column=0,
            padx=5,
            pady=(BUTTON_GAP, 0),
            sticky="ew",
        )

        buttons[key] = btn

    last_height = None

    def resize(event):

        nonlocal last_height

        height = max(
            16,
            min(
                BUTTON_HEIGHT,
                (
                    event.height
                    - BUTTON_GAP * len(tools)
                ) // len(tools),
            ),
        )

        if height == last_height:
            return

        last_height = height

        for btn in buttons.values():
            btn.configure(height=height)

    toolbar.bind(
        "<Configure>",
        resize,
        add="+",
    )

    return toolbar, buttons


def toolbar_css():

    return f"""

    .feed-toolbar {{
        box-sizing: border-box;
        width: 0;
        flex: 0 0 0;
        overflow: hidden;
        display: flex;
        align-items: center;
        flex-direction: column;
        gap: {BUTTON_GAP}px;
        padding: 0;
        background: {TOOLBAR_BG};
        opacity: 0;
    }}

    .cell:hover .feed-toolbar,
    .cell:has(.feed-toolbar button:focus-visible)
        .feed-toolbar {{

        width: {TOOLBAR_WIDTH}px;
        flex-basis: {TOOLBAR_WIDTH}px;
        padding: {BUTTON_GAP}px 5px 0;
        opacity: 1;
    }}

    .feed-toolbar button {{
        box-sizing: border-box;
        width: 100%;
        min-height: 16px;
        max-height: {BUTTON_HEIGHT}px;
        flex: 0 1 {BUTTON_HEIGHT}px;
        padding: 0;
        border: 1px solid {BUTTON_BORDER};
        border-radius: 4px;
        background: {BUTTON_BG};
        color: #fff;
        font: {BUTTON_FONT}px sans-serif;
        cursor: pointer;
    }}

    .feed-toolbar button:hover {{
        background: {BUTTON_HOVER};
    }}

    .feed-toolbar button:disabled {{
        color: #7a8088;
        cursor: default;
    }}

    .feed-toolbar button:focus-visible {{
        outline: 1px solid #339af0;
        outline-offset: -2px;
    }}

    """


def build_transport_bar(
    master,
    commands,
    volume_command,
):

    bar = ctk.CTkFrame(
        master,
        fg_color=TOOLBAR_BG,
        corner_radius=0,
    )

    bar.grid_columnconfigure(2, weight=1)

    buttons = {}

    for column, key, label, width in (
        (0, "play", "Play", 50),
        (1, "sound", "Unmute", 60),
        (4, "fullscreen", "Full", 45),
    ):

        button = ctk.CTkButton(
            bar,
            text=label,
            width=width,
            height=BUTTON_HEIGHT,
            corner_radius=4,
            fg_color=BUTTON_BG,
            hover_color=BUTTON_HOVER,
            border_width=1,
            border_color=BUTTON_BORDER,
            font=ctk.CTkFont(size=BUTTON_FONT),
            command=commands[key],
        )

        button.grid(
            row=0,
            column=column,
            padx=3,
            pady=4,
        )

        buttons[key] = button

    slider = ctk.CTkSlider(
        bar,
        from_=0,
        to=100,
        number_of_steps=100,
        width=60,
        height=14,
        fg_color="#424953",
        progress_color="#2f8cff",
        button_color="#2f8cff",
        command=volume_command,
    )

    slider.grid(
        row=0,
        column=2,
        sticky="ew",
        padx=5,
    )

    slider.set(0)

    label = ctk.CTkLabel(
        bar,
        text="0%",
        width=39,
        font=ctk.CTkFont(size=BUTTON_FONT),
    )

    label.grid(
        row=0,
        column=3,
        padx=(0, 3),
    )

    return bar, buttons, slider, label


def transport_html(custom_controls):

    if not custom_controls:
        return ""

    return """

    <div class="transport-controls">

        <div class="seek-row">

            <button type="button"
                    data-seek-offset="-10"
                    aria-label="Back 10 seconds"
                    disabled>
                −10s
            </button>

            <span class="seek-current">
                0:00
            </span>

            <input type="range"
                   data-action="seek"
                   aria-label="Playback position"
                   min="0"
                   max="1"
                   step="1"
                   value="0"
                   disabled>

            <span class="seek-end">
                0:00
            </span>

            <button type="button"
                    data-seek-offset="10"
                    aria-label="Forward 10 seconds"
                    disabled>
                +10s
            </button>

        </div>

        <span class="live-state"
              data-state="unknown"
              title="Estimated distance from the YouTube live edge">
            CHECKING
        </span>

        <button type="button"
                data-action="live"
                disabled>
            Go live
        </button>

        <button type="button"
                data-action="play"
                disabled>
            Play
        </button>

        <button type="button"
                data-action="sound"
                disabled>
            Unmute
        </button>

        <input type="range"
               data-action="volume"
               aria-label="Volume"
               min="0"
               max="100"
               step="1"
               value="0"
               disabled>

        <span class="volume-value">
            0%
        </span>

        <button type="button"
                data-action="fullscreen">
            Full
        </button>

    </div>

    """


def transport_css():

    return f"""

    .cell {{
        flex-direction: column;
    }}

    .feed-view {{
        display: flex;
        flex: 1 1 auto;
        min-width: 0;
        min-height: 0;
    }}

    .transport-controls {{
        display: none;
        box-sizing: border-box;
        align-items: center;
        flex: 0 0 auto;
        flex-wrap: wrap;
        min-height: 36px;
        min-width: 0;
        gap: 5px;
        padding: 4px 5px;
        background: {TOOLBAR_BG};
    }}

    .cell:hover .transport-controls,
    .cell.is-scrubbing .transport-controls,
    .cell:has(.transport-controls :focus-visible)
        .transport-controls {{
        display: flex;
    }}

    .transport-controls button {{
        border: 1px solid {BUTTON_BORDER};
        border-radius: 4px;
        background: {BUTTON_BG};
        color: white;
        cursor: pointer;
        font: {BUTTON_FONT}px "Segoe UI", sans-serif;
        height: {BUTTON_HEIGHT}px;
        padding: 0 7px;
        flex: 0 0 auto;
    }}

    .transport-controls button:hover {{
        background: {BUTTON_HOVER};
    }}

    .transport-controls button:disabled {{
        opacity: .5;
        cursor: default;
    }}

    .transport-controls input {{
        flex: 1 1 60px;
        min-width: 0;
        width: 60px;
        accent-color: #2f8cff;
        margin: 0;
    }}

    .volume-value {{
        flex: 0 0 38px;
        color: #fff;
        text-align: right;
        font: {BUTTON_FONT}px "Segoe UI", sans-serif;
    }}

    .cell:fullscreen {{
        width: 100%;
        height: 100%;
        background: #000;
    }}

    .live-state {{
        font: 700 11px "Segoe UI", sans-serif;
        color: #a9aeb5;
        white-space: nowrap;
    }}

    .live-state[data-state="live"] {{
        color: #44d98c;
    }}

    .live-state[data-state="waiting"] {{
        color: #ffc45c;
    }}

    .live-state[data-state="offline"] {{
        color: #ff7777;
    }}
        .seek-row {{
        flex: 0 0 100%;
        display: flex;
        align-items: center;
        gap: 4px;
        min-width: 0;
    }}

    .seek-row input[data-action="seek"] {{
        flex: 1 1 40px;
        min-width: 20px;
        width: 40px;
        accent-color: #2f8cff;
        cursor: pointer;
    }}

    .seek-current,
    .seek-end {{
        color: #c0c5cc;
        white-space: nowrap;
        font: 11px "Segoe UI", sans-serif;
        font-variant-numeric: tabular-nums;
    }}

    .seek-row button {{
        height: 22px;
        padding: 0 4px;
        font-size: 11px;
    }}

    """


class WebpOptionsDialog(ctk.CTkToplevel):

    """Shared WebP export configuration dialog."""

    def __init__(
        self,
        master,
        snapshot,
        on_create,
        on_close,
    ):

        super().__init__(master)

        self.title("Downlink — Create WebP")
        self.geometry("340x385")
        self.resizable(False, False)
        self.transient(master.winfo_toplevel())

        self.protocol(
            "WM_DELETE_WINDOW",
            self._close,
        )

        self._on_close = on_close
        self._on_create = on_create
        self._snapshot = snapshot
        self._done = False

        self.columnconfigure(0, weight=1)

        seconds = clip_seconds(snapshot)

        age = max(
            0,
            time.monotonic() - snapshot[-1].timestamp,
        )

        ctk.CTkLabel(
            self,
            text="Create WebP",
            font=ctk.CTkFont(
                size=18,
                weight="bold",
            ),
        ).grid(
            row=0,
            column=0,
            sticky="w",
            padx=20,
            pady=(16, 4),
        )

        ctk.CTkLabel(
            self,
            text=(
                f"{seconds:.1f}s of history available"
                + (f" · {age:.0f}s old" if age > 2 else "")
            ),
            text_color="#a9aeb5",
        ).grid(
            row=1,
            column=0,
            sticky="w",
            padx=20,
            pady=(0, 12),
        )

        self.seconds = self._field(
            2,
            "Duration (up to available history)",
            ["5", "10", "15", "30", "60"],
            "30",
        )

        self.speed = self._field(
            4,
            "Playback speed",
            ["1×", "2×"],
            "1×",
        )

        self.width = self._field(
            6,
            "Maximum width",
            ["480", "640", "960"],
            "640",
        )

        self.quality = self._field(
            8,
            "Quality",
            ["Compact", "Balanced", "High"],
            "Balanced",
        )

        ctk.CTkButton(
            self,
            text="Create WebP",
            command=self._create,
        ).grid(
            row=10,
            column=0,
            sticky="ew",
            padx=20,
            pady=(14, 10),
        )

    def _field(
        self,
        row,
        label,
        values,
        default,
    ):

        ctk.CTkLabel(
            self,
            text=label,
            font=ctk.CTkFont(size=12),
        ).grid(
            row=row,
            column=0,
            sticky="w",
            padx=20,
        )

        variable = tk.StringVar(
            master=self,
            value=default,
        )

        ctk.CTkOptionMenu(
            self,
            values=values,
            variable=variable,
        ).grid(
            row=row + 1,
            column=0,
            sticky="ew",
            padx=20,
            pady=(0, 5),
        )

        return variable

    def _create(self):

        options = ExportOptions(
            int(self.seconds.get()),
            2.0 if self.speed.get() == "2×" else 1.0,
            int(self.width.get()),
            {
                "Compact": 65,
                "Balanced": 80,
                "High": 90,
            }[self.quality.get()],
        )

        self._close()

        self._on_create(
            self._snapshot,
            options,
        )

    def _close(self):

        if not self._done:

            self._done = True

            self._on_close()

            self.destroy()


class FeedActions:

    """Shared playback actions for all supported providers."""

    def __init__(
        self,
        owner,
        title,
        source_url,
        history,
        feedback,
        credit_url=None,
    ):

        self.owner = owner
        self.title = title

        self.credit = credit_text(
            title,
            source_url,
            credit_url,
        )

        self.history = history
        self.feedback = feedback

        self._future = None
        self._dialog = None
        self._after_id = None
        self._closed = False

    def link(self):

        try:

            self.owner.clipboard_clear()

            self.owner.clipboard_append(
                self.credit
            )

            self.owner.update_idletasks()

            self.feedback(
                "link",
                "Copied",
                1600,
            )

        except tk.TclError:

            self.feedback(
                "link",
                "Error",
                1600,
            )

    def quick(self):

        self._export(
            self.history.snapshot(),
            ExportOptions(),
            "quick",
        )

    def webp(self):

        if self._closed:
            return

        if not ENABLED:

            self._error(
                "WebP capture is disabled or unavailable "
                "on this platform."
            )

            return

        if (
            self._dialog is not None
            and self._dialog.winfo_exists()
        ):

            self._dialog.lift()

            return

        snapshot = self.history.snapshot()

        if len(snapshot) < 2:

            self._error(
                "Not enough captured video yet. "
                "Keep the feed visible for a few seconds."
            )

            return

        self._dialog = WebpOptionsDialog(
            self.owner,
            snapshot,
            lambda frames, options: self._export(
                frames,
                options,
                "webp",
            ),
            self._dialog_closed,
        )

        self._dialog.lift()

    def _dialog_closed(self):

        self._dialog = None

    def _error(self, message):

        if not self._closed:

            messagebox.showinfo(
                "Downlink — WebP",
                message,
                parent=self.owner.winfo_toplevel(),
            )

    def _export(
        self,
        snapshot,
        options,
        action,
    ):

        if self._closed:
            return

        if not ENABLED:

            self._error(
                "WebP capture is disabled or unavailable "
                "on this platform."
            )

            return

        if len(snapshot) < 2:

            self._error(
                "Not enough captured video yet. "
                "Keep the feed visible for a few seconds."
            )

            return

        if self._future is not None:

            self._error(
                "This feed already has an export in progress."
            )

            return

        if not _EXPORT_SLOTS.acquire(blocking=False):

            self._error(
                "Several clips are being exported. "
                "Try again in a moment."
            )

            return

        self.feedback(action, "Saving", 0)

        try:

            self._future = _EXPORTS.submit(
                save_webp,
                snapshot,
                options,
                self.title,
            )

        except Exception:

            _EXPORT_SLOTS.release()

            self.feedback(
                action,
                "Error",
                2000,
            )

            self._error(
                "Could not start the WebP exporter."
            )

            return

        self._future.add_done_callback(
            lambda _future: _EXPORT_SLOTS.release()
        )

        self._watch(action)

    def _watch(self, action):

        self._after_id = None

        if self._closed:
            return

        if not self._future.done():

            self._after_id = self.owner.after(
                150,
                lambda: self._watch(action),
            )

            return

        future, self._future = self._future, None

        try:

            path, seconds = future.result()

            debug_log(
                f"WEBP_SAVED file={path} "
                f"duration={seconds:.2f}s"
            )

            self.feedback(
                action,
                "Saved",
                2500,
            )

            if action == "webp":

                messagebox.showinfo(
                    "Downlink — WebP",
                    f"Saved {seconds:.1f}s of video to:\n{path}",
                    parent=self.owner.winfo_toplevel(),
                )

        except Exception as exc:

            debug_log(
                f"WEBP_EXPORT_FAILED "
                f"type={type(exc).__name__}"
            )

            self.feedback(
                action,
                "Error",
                2500,
            )

            self._error(str(exc))

    def close(self):

        self._closed = True

        if self._after_id is not None:

            try:

                self.owner.after_cancel(
                    self._after_id
                )

            except tk.TclError:

                pass

            self._after_id = None

        if (
            self._dialog is not None
            and self._dialog.winfo_exists()
        ):

            self._dialog._close()