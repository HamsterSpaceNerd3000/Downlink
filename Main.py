"""Downlink: a hub for saved feeds and multi-stream VLC windows."""
import ctypes
import json
import math
import multiprocessing
import platform
import queue
import threading
import time
from io import BytesIO
from urllib.request import urlopen

from platform_support import (
    initialize_native_platform,
    set_window_icon,
)

initialize_native_platform()

import tkinter as tk
from tkinter import filedialog, messagebox

from updater import UpdateManager

from window_placement import capture_window_placement, restore_window_placement

import customtkinter as ctk

from vlc_player import StreamPane, release_vlc_instance
from playback_controls import credit_text

from app_support import (
    APP_TITLE,
    FEEDS_FILE,
    ICON_FILE,
    debug_log,
)
from streaming import is_youtube_url, redact_url, resolve_stream, youtube_video_id
from youtube_player import YouTubeBrowser, run_youtube_account, youtube_signed_in
from playback_settings import (
    load_playback_settings,
    save_playback_settings,
)

from startup import (
    startup_supported,
    startup_enabled,
    set_startup_enabled,
    save_playback_session,
    schedule_playback_restore,
)

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

_original_focus_set = tk.Misc.focus_set


def _safe_focus_set(self):
    try:
        if self.winfo_exists():
            _original_focus_set(self)

    except tk.TclError as exc:
        if "bad window path name" not in str(exc):
            raise


tk.Misc.focus_set = _safe_focus_set
tk.Misc.focus = _safe_focus_set

class PlayerWindow(ctk.CTkToplevel):
    """A resizable window containing any number of stream/placeholder panes."""

    def __init__(self, master, title=f"{APP_TITLE} Window"):
        super().__init__(master)
        self.title(title)
        set_window_icon(self, ICON_FILE)
        self.geometry("380x280")
        self.minsize(380, 280)
        self.panes = []
        self._open_generation = 0
        self._identify_popup = None
        self._identify_after_id = None
        self._last_visible_state = "normal"

        self.bind(
            "<Configure>",
            self._remember_visible_state,
            add="+"
        )

        self._layout_size_count = 1
        self.grid_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.grid_frame.pack(fill="both", expand=True, padx=0, pady=0)
        self.bind("<FocusIn>", lambda _event: master.set_active_window(self))
        self.bind("<Unmap>", self._on_identifier_unmap, add="+")
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._fullscreen_browser = None
        self.custom_controls = (
            master.playback_settings["custom_controls"]
        )

    def set_youtube_fullscreen(self, browser, active):
        self.set_pane_fullscreen(browser, active)


    def set_pane_fullscreen(self, pane, active):
        if pane not in self.panes or not pane.winfo_exists():
            return

        if active:
            if self._fullscreen_browser is pane:
                return

            self._fullscreen_browser = pane

        else:
            if self._fullscreen_browser is not pane:
                return

            self._fullscreen_browser = None

        self._configure_layout(resize=False)

    def _remember_visible_state(self, event):
        if event.widget is not self:
            return

        state = self.state()

        if state in ("normal", "zoomed"):
            self._last_visible_state = state


    def _save_window_placement(self):
        playback = getattr(self, "playback", None)

        # Don't save placement for a deleted playback.
        if not any(
            item is playback
            for item in self.master.playbacks
        ):
            return

        placement = capture_window_placement(self)

        if placement is None:
            return

        playback["window_placement"] = placement

        try:
            self.master.save_data()

        except OSError as exc:
            debug_log(
                f"WINDOW_PLACEMENT_SAVE_FAILED "
                f"type={type(exc).__name__}"
            )

    def add_stream(
        self,
        stream_url,
        title,
        headers=None,
        original_url="",
        slot_index=None,
        credit_url=None,
    ):
        box_number = (
            slot_index + 1
            if slot_index is not None
            else None
        )

        pane = StreamPane(
            self.grid_frame,
            stream_url,
            title,
            headers=headers,
            original_url=original_url,
            box_number=box_number,
            credit_url=credit_url,
            custom_controls=self.custom_controls,
        )

        self.panes.append(pane)
        self._configure_layout()

    def add_placeholder(self, box_number):
        pane = PlaceholderPane(self.grid_frame, self.title(), box_number)
        self.panes.append(pane)
        self._configure_layout()

    def add_youtube_feeds(self, feed_slots, slot_count, generation=None):
        if generation is not None and getattr(self, "_open_generation", None) != generation:
            return
        yt_pane = YouTubeBrowser(
            self.grid_frame,
            feed_slots,
            slot_count,
            self.title(),
            custom_controls=self.custom_controls,
        )
        self.panes.append(yt_pane)
        self._configure_layout()

    def set_layout_size_count(self, feed_count):
        self._layout_size_count = max(1, feed_count)

    def show_feed_identifier(self, text, x, y):
        self.hide_feed_identifier()

        if not self.winfo_ismapped():
            return

        popup = tk.Toplevel(self)
        self._identify_popup = popup

        popup.withdraw()
        popup.overrideredirect(True)
        popup.transient(self)
        popup.title("Downlink Feed Identifier")
        popup.configure(bg="#15171a")

        try:
            popup.attributes("-toolwindow", True)
        except tk.TclError:
            pass

        tk.Label(
            popup,
            text=text,
            font=("Segoe UI", 14, "bold"),
            fg="#ffffff",
            bg="#15171a",
            padx=16,
            pady=8,
        ).pack()

        popup.geometry(f"{x:+d}{y:+d}")
        popup.deiconify()
        popup.lift()

        self._identify_after_id = self.after(
            1500,
            self.hide_feed_identifier
        )

    def _on_identifier_unmap(self, event):
        if event.widget is self:
            self.hide_feed_identifier()

    def hide_feed_identifier(self):
        if self._identify_after_id is not None:
            try:
                self.after_cancel(self._identify_after_id)
            except tk.TclError:
                pass

            self._identify_after_id = None

        popup = self._identify_popup
        self._identify_popup = None

        if popup is not None:
            try:
                popup.destroy()
            except tk.TclError:
                pass


    def _configure_layout(self, *, resize=False):
        def show(pane, position):
            if (
                getattr(pane, "_slot_position", None) != position
                or not pane.place_info()
            ):
                pane.place(
                    relx=position[0],
                    rely=position[1],
                    relwidth=position[2],
                    relheight=position[3]
                )

                pane._slot_position = position
                return True

            return False

        def hide(pane):
            if pane.place_info():
                pane.place_forget()

            pane._slot_position = None

        full = self._fullscreen_browser

        if full in self.panes and full.winfo_exists():
            for pane in self.panes:
                if pane is not full:
                    hide(pane)

            if show(full, (0, 0, 1, 1)):
                full.lift()

            return

        self._fullscreen_browser = None

        columns, rows = self._grid_dimensions(
            self._layout_size_count
        )

        browser = next(
            (
                p for p in self.panes
                if isinstance(p, YouTubeBrowser)
            ),
            None
        )

        browser_changed = False

        if browser is not None:
            browser_changed = show(browser, (0, 0, 1, 1))

            if browser_changed:
                browser.lift()

        for pane in self.panes:
            if pane is browser:
                continue

            if (
                browser is not None
                and isinstance(pane, PlaceholderPane)
                and not getattr(pane, "_slot_status", False)
            ):
                hide(pane)
                continue

            index = pane.box_number - 1
            row, column = divmod(index, columns)

            changed = show(
                pane,
                (
                    column / columns,
                    row / rows,
                    1 / columns,
                    1 / rows
                )
            )

            if changed or browser_changed:
                pane.lift()

        if resize:
            self.resize_for_count(self._layout_size_count)

    def _grid_dimensions(self, pane_count):
        if pane_count <= 1:
            return 1, 1
        if pane_count <= 3:
            return pane_count, 1
        if pane_count == 4:
            return 2, 2
        columns = 3
        return columns, math.ceil(pane_count / columns)

    def resize_for_count(self, pane_count):
        columns, rows = self._grid_dimensions(pane_count)
        window_width = columns * 360
        window_height = rows * 260
        self.geometry(f"{window_width}x{window_height}")

    def _on_close(self):
        if getattr(self, "_slot_poll_id", None) is not None:
            self.after_cancel(self._slot_poll_id)
            self._slot_poll_id = None
        self._open_generation += 1
        self.hide_feed_identifier()
        self._fullscreen_browser = None
        self._save_window_placement()

        popup = getattr(self, "loading_popup", None)

        if popup is not None and popup.winfo_exists():
            popup.close()

        for pane in list(self.panes):
            if not pane.winfo_exists():
                continue

            if hasattr(pane, "stop"):
                pane.stop()
            else:
                pane.destroy()

        self.panes.clear()

        playback_id = getattr(self, "playback_id", None)

        if self.master.windows.get(playback_id) is self:
            self.master.windows.pop(playback_id, None)

        if self.master.active_window is self:
            self.master.active_window = None

        save_playback_session(self.master)

        self.destroy()

class FeedSidebarTile(ctk.CTkFrame):
    """Compact saved-feed card used by the Hub sidebar."""

    def __init__(self, master, feed, app):
        super().__init__(master, fg_color="#24272d", corner_radius=5, height=96)
        self.feed = feed
        self.app = app
        self.pack_propagate(False)

        self.thumbnail = ctk.CTkLabel(
            self, text="", width=72, height=78, fg_color="#15171a", corner_radius=3
        )
        self.thumbnail.pack(side="left", padx=(5, 7), pady=5)

        info = ctk.CTkFrame(self, fg_color="transparent")
        info.pack(side="left", fill="both", expand=True, pady=7)
        ctk.CTkLabel(
            info,
            text=feed.get("name", "Unnamed feed"),
            anchor="w",
            justify="left",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).pack(fill="x", padx=(0, 3), pady=(3, 0))
        ctk.CTkLabel(
            info,
            text="Drag to an output",
            anchor="w",
            text_color="#7f8792",
            font=ctk.CTkFont(size=11),
        ).pack(fill="x", padx=(0, 3), pady=(2, 0))

        self._menu_button = ctk.CTkButton(
            self, text="...", width=24, height=26, fg_color="transparent",
            hover_color="#343942", command=self.show_menu
        )
        self._menu_button.place(relx=1.0, x=-4, y=4, anchor="ne")

        self._bind_drag_events(self)

    def _bind_drag_events(self, widget):
        widget.bind("<ButtonPress-1>", self._press, add="+")
        widget.bind("<B1-Motion>", self._motion, add="+")
        widget.bind("<ButtonRelease-1>", self._release, add="+")
        widget.bind("<Button-3>", self.show_menu, add="+")
        for child in widget.winfo_children():
            if child is not getattr(self, "_menu_button", None):
                self._bind_drag_events(child)

    def _press(self, event):
        self.app.begin_feed_drag(self.feed, event.x_root, event.y_root)

    def _motion(self, event):
        self.app.update_feed_drag(event.x_root, event.y_root)

    def _release(self, event):
        self.app.end_feed_drag(event.x_root, event.y_root)

    def show_menu(self, event=None):
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="Add to output...", command=lambda: self.app.quick_add_feed(self.feed))
        menu.add_command(label="Edit feed", command=lambda: self.app.edit_feed(self.feed))
        menu.add_command(label="Delete feed", command=lambda: self.app.delete_feed(self))
        try:
            x_root = event.x_root if event is not None else self.winfo_pointerx()
            y_root = event.y_root if event is not None else self.winfo_pointery()
            menu.tk_popup(x_root, y_root)
        finally:
            menu.grab_release()
        return "break"


class LoadingPopup(tk.Toplevel):
    """Dark modal popup showing progress while a playback is loading."""

    def __init__(self, master, total_streams: int, target_window=None):
        super().__init__(master)

        self.target_window = target_window
        self.configure(bg="#202329")
        self.overrideredirect(True)
        self.attributes("-topmost", False)
        self.transient(master)

        self.total = max(1, total_streams)
        self.completed = 0
        self._poll_id = None
        self._closing = False
        self._done_queue = queue.Queue()

        self.protocol("WM_DELETE_WINDOW", lambda: None)

        outer = ctk.CTkFrame(self, fg_color="#202329", corner_radius=12, border_width=1, border_color="#343a42")
        outer.pack(fill="both", expand=True, padx=0, pady=0)

        header = ctk.CTkFrame(outer, fg_color="#1b1d22", corner_radius=12)
        header.pack(fill="x", padx=0, pady=0)

        ctk.CTkLabel(
            header,
            text="Loading Playback...",
            text_color="#e7ebf1",
            font=ctk.CTkFont(size=13, weight="bold"),
            anchor="w"
        ).pack(side="left", padx=(12, 0), pady=(8, 7), fill="x", expand=True)

        close_button = ctk.CTkButton(
            header,
            text="X",
            width=24,
            height=22,
            corner_radius=10,
            fg_color="#cc4d4d",
            hover_color="#e56060",
            text_color="#ffffff",
            border_width=0,
            command=self.close,
        )
        close_button.pack(side="right", padx=(0, 10), pady=(8, 7))

        content = ctk.CTkFrame(outer, fg_color="#202329")
        content.pack(fill="both", expand=True, padx=0, pady=0)

        ctk.CTkLabel(
            content,
            text="This should take just a moment!",
            text_color="#ffffff",
            font=ctk.CTkFont(size=15, weight="bold")
        ).pack(anchor="w", padx=20, pady=(16, 5))

        self.status_label = ctk.CTkLabel(
            content,
            text="Preparing playback...",
            text_color="#7f8792"
        )
        self.status_label.pack(anchor="w", padx=20, pady=(0, 8))

        self.progress_bar = ctk.CTkProgressBar(
            content,
            width=300,
            height=14,
            fg_color="#30343b",
            progress_color="#2f8cff"
        )
        self.progress_bar.set(0)
        self.progress_bar.pack(padx=20, pady=(0, 15))

        self.update_idletasks()

        parent_x = master.winfo_rootx()
        parent_y = master.winfo_rooty()
        parent_w = master.winfo_width()
        parent_h = master.winfo_height()

        popup_w = 340
        popup_h = 130

        x = parent_x + max(0, (parent_w - popup_w) // 2)
        y = parent_y + max(0, (parent_h - popup_h) // 2)
        self.geometry(f"{popup_w}x{popup_h}+{x}+{y}")
        self.deiconify()
        self.update_idletasks()
        self.update()
        self.lift()

        self._poll_id = self.after(50, self._poll_updates)

    def mark_done(self):
        if self._closing or not self.winfo_exists():
            return
        try:
            self._done_queue.put_nowait(1)
        except Exception:
            pass

    def _poll_updates(self):
        if self._closing or not self.winfo_exists():
            return

        while True:
            try:
                self._done_queue.get_nowait()
            except queue.Empty:
                break
            self.completed = min(self.completed + 1, self.total)

        self.status_label.configure(text="Preparing playback...")
        self.progress_bar.set(self.completed / self.total)

        if self.completed >= self.total:
            self._closing = True
            if self.target_window is not None and self.target_window.winfo_exists():
                self.after(0, lambda: self.master.show_playback_window(self.target_window))
            self.after(200, self.close)
            return

        self._poll_id = self.after(50, self._poll_updates)

    def close(self):
        if self._closing is False:
            self._closing = True

        try:
            if self._poll_id is not None:
                self.after_cancel(self._poll_id)
                self._poll_id = None
        except (tk.TclError, AttributeError):
            pass

        try:
            if self.winfo_exists():
                self.withdraw()
        except tk.TclError:
            pass

        try:
            self.after(120, self._final_destroy)
        except tk.TclError:
            pass

    def _final_destroy(self):
        try:
            if self.winfo_exists():
                self.destroy()
        except tk.TclError:
            pass


class PlaceholderPane(ctk.CTkFrame):
    """Placeholder pane for grid slots without an assigned feed."""

    def __init__(self, master, window_title: str, box_number: int):
        super().__init__(master, fg_color="#080808", corner_radius=6)
        self.box_number = box_number

        container = ctk.CTkFrame(self, fg_color="#121212", corner_radius=4)
        container.pack(fill="both", expand=True, padx=2, pady=2)

        self.label = ctk.CTkLabel(
            container,
            text=f"{window_title}: {box_number}",
            text_color="#555555",
            font=ctk.CTkFont(size=20, weight="bold")
        )
        self.label.pack(expand=True)

    def stop(self):
        self.destroy()

class OutputTile(ctk.CTkFrame):
    """Output card showing a thumbnail grid of the feeds assigned to it."""

    def __init__(self, master, playback, app):
        super().__init__(master, fg_color="#25282e", corner_radius=7)
        self.playback = playback
        self.app = app
        self.playback["feeds"] = list(self.playback.get("feeds", []))
        if not self.playback["feeds"]:
            self.playback["feeds"] = [None]
        self.preview = ctk.CTkFrame(self, fg_color="#17191d", corner_radius=2)
        self.preview.pack(fill="x", padx=10, pady=(10, 0))
        self._highlighted = False
        self._highlighted_slot = None
        self._slot_cells = {}

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=12, pady=(8, 3))
        ctk.CTkButton(
            header, text="Open", width=42, height=25, fg_color="transparent",
            hover_color="#343942", command=self.open_output
        ).pack(side="left")
        ctk.CTkLabel(
            header, text=playback.get("name", "Output"), anchor="w",
            font=ctk.CTkFont(size=16, weight="bold")
        ).pack(side="left", padx=3)
        ctk.CTkButton(
            header, text="...", width=27, height=25, fg_color="transparent",
            hover_color="#343942", command=self.show_menu
        ).pack(side="right")

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=12, pady=(2, 10))
        ctk.CTkLabel(footer, text="Feeds:", anchor="w").pack(side="left")
        ctk.CTkButton(
            footer, text="-", width=28, height=25,
            fg_color="#30343b", hover_color="#3b4049",
            command=self.remove_last_feed
        ).pack(side="left", padx=(5, 3))
        self.count_var = tk.StringVar(value=str(len(self.playback["feeds"])))
        self.count_entry = ctk.CTkEntry(
            footer,
            width=36,
            height=25,
            textvariable=self.count_var,
            justify="center",
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        self.count_entry.pack(side="left")
        self.count_entry.bind("<Return>", self._apply_feed_count)
        self.count_entry.bind("<FocusOut>", self._apply_feed_count)
        ctk.CTkButton(
            footer, text="+", width=28, height=25,
            fg_color="#30343b", hover_color="#3b4049",
            command=self.add_next_feed
        ).pack(side="left", padx=(3, 10))
        ctk.CTkLabel(
            footer, text="Drag feeds here", text_color="#6f7782",
            anchor="w"
        ).pack(side="left", fill="x", expand=True)
        ctk.CTkButton(
            footer, text="Edit", width=55, height=25, fg_color="transparent",
            hover_color="#343942", command=lambda: self.app.edit_playback(self.playback)
        ).pack(side="right")
        self.app.output_tiles.append(self)
        self.render()

    def contains_root_point(self, x, y):
        if not self.winfo_exists():
            return False
        left = self.winfo_rootx()
        top = self.winfo_rooty()
        return left <= x <= left + self.winfo_width() and top <= y <= top + self.winfo_height()

    def slot_at_point(self, x, y):
        for index, cell in self._slot_cells.items():
            if not cell.winfo_exists():
                continue
            left = cell.winfo_rootx()
            top = cell.winfo_rooty()
            if left <= x <= left + cell.winfo_width() and top <= y <= top + cell.winfo_height():
                return index
        return None

    def set_slot_highlight(self, index):
        # Redraw only the cells whose highlight actually changes, not every
        # preview cell on every mouse-motion event.
        if index == self._highlighted_slot:
            return
        previous = self._highlighted_slot
        self._highlighted_slot = index
        for slot in (previous, index):
            cell = self._slot_cells.get(slot)
            if cell is not None and cell.winfo_exists():
                cell.configure(
                    border_width=2 if slot == index else 0,
                    border_color="#2f8cff",
                )

    def set_drop_highlight(self, enabled):
        if enabled == self._highlighted:
            return
        self._highlighted = enabled
        self.configure(
            border_width=2 if enabled else 0,
            border_color="#2f8cff" if enabled else self.cget("fg_color")
        )

    def render(self):
        for child in self.preview.winfo_children():
            child.destroy()

        feed_names = self.playback.setdefault("feeds", [None])
        self.count_var.set(str(len(feed_names)))
        self._highlighted_slot = None
        self._slot_cells = {}

        playback_name = self.playback.get("name", "Output")
        columns = 3

        for index, feed_name in enumerate(feed_names):
            cell = ctk.CTkFrame(self.preview, fg_color="#0f1012", corner_radius=1)
            cell.grid(row=index // columns, column=index % columns, sticky="nsew", padx=1, pady=1)
            self._slot_cells[index] = cell

            feed = next((f for f in self.app.feeds if f.get("name") == feed_name), None) if feed_name else None

            if not feed:
                placeholder_box = ctk.CTkFrame(cell, fg_color="#191b1f", corner_radius=2)
                placeholder_box.pack(fill="both", expand=True)
                ctk.CTkLabel(
                    placeholder_box,
                    text=f"{playback_name}: {index + 1}",
                    text_color="#666d78",
                    font=ctk.CTkFont(size=11, weight="bold")
                ).pack(fill="both", expand=True, padx=4, pady=12)
                continue

            label = ctk.CTkLabel(cell, text="", height=82, fg_color="#191b1f")
            label.pack(fill="both", expand=True)
            ctk.CTkLabel(
                cell, text=feed.get("name", "Feed"), anchor="w",
                font=ctk.CTkFont(size=9, weight="bold")
            ).pack(fill="x", padx=4, pady=(2, 3))
            self.app.load_thumbnail(label, feed, (150, 82))
            self._bind_slot_drag(cell, feed, index)

        rows = max(1, (len(feed_names) + columns - 1) // columns)
        for column in range(columns):
            self.preview.grid_columnconfigure(column, weight=1, uniform="preview")
        for row in range(rows):
            self.preview.grid_rowconfigure(row, weight=1, uniform="preview")

    def _bind_slot_drag(self, widget, feed, index):
        widget.bind(
            "<ButtonPress-1>",
            lambda event: self.app.begin_feed_drag(
                feed, event.x_root, event.y_root,
                source=(self.playback, index),
            ),
            add="+",
        )
        widget.bind(
            "<B1-Motion>",
            lambda event: self.app.update_feed_drag(event.x_root, event.y_root),
            add="+",
        )
        widget.bind(
            "<ButtonRelease-1>",
            lambda event: self.app.end_feed_drag(event.x_root, event.y_root),
            add="+",
        )
        widget.bind(
            "<Button-3>",
            lambda event: self._show_feed_menu(feed, event),
            add="+",
        )
        for child in widget.winfo_children():
            self._bind_slot_drag(child, feed, index)

    def _show_feed_menu(self, feed, event):
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="Edit feed", command=lambda: self.app.edit_feed(feed))
        menu.add_command(label="Delete feed", command=lambda: self.app.delete_feed(feed))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def add_next_feed(self):
        assigned = self.playback.setdefault("feeds", [None])
        assigned.append(None)
        self.app.save_data()
        self.app.render_playbacks()
        self.app.refresh_open_playback(self.playback)

    def _apply_feed_count(self, _event=None):
        try:
            count = max(1, int(self.count_var.get()))
        except ValueError:
            self.count_var.set(str(len(self.playback.get("feeds", [None]))))
            return

        assigned = self.playback.setdefault("feeds", [None])
        if count > len(assigned):
            assigned.extend([None] * (count - len(assigned)))
        elif count < len(assigned):
            del assigned[count:]
        else:
            return

        self.app.save_data()
        self.app.render_feeds()
        self.app.render_playbacks()
        self.app.refresh_open_playback(self.playback)

    def remove_last_feed(self):
        assigned = self.playback.setdefault("feeds", [None])
        if len(assigned) > 1:
            assigned.pop()
            self.app.save_data()
            self.app.render_playbacks()
            self.app.refresh_open_playback(self.playback)

    def open_output(self):
        self.app.open_playback(self.playback)

    def show_menu(self):
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="Open output", command=self.open_output)
        menu.add_command(label="Rename", command=lambda: self.app.rename_playback(self.playback))
        menu.add_command(label="Export feeds...", command=lambda: self.app.export_playback_feeds(self.playback))
        menu.add_command(label="Clear feeds", command=lambda: self.app.clear_output(self.playback))
        menu.add_separator()
        menu.add_command(label="Delete output", command=lambda: self.app.delete_playback(self.playback))
        try:
            menu.tk_popup(self.winfo_pointerx(), self.winfo_pointery())
        finally:
            menu.grab_release()

class MainWindow(ctk.CTk):
    """Downlink Hub redesigned around a feed sidebar and output dashboard."""

    def __init__(self):
        super().__init__()
        self.title(f"{APP_TITLE}")
        self.youtube_signed_in = youtube_signed_in()
        set_window_icon(self, ICON_FILE)
        self.geometry("1180x760")
        self.minsize(900, 600)

        self.feeds, self.playbacks = self._load_data()
        self.windows = {}
        self.active_window = None
        self._thumbnail_refs = []
        self._thumbnail_cache = {}

        self.output_tiles = []
        self._drag_feed = None
        self._drag_source = None
        self._drag_feed_start = None
        self._drag_active = False
        self._drag_watch_id = None
        self._drag_release_seen_at = None
        self._drag_finishing = False
        self._drag_preview = None
        self._drag_preview_after = None
        self._drag_preview_position = None
        self._build_ui()
        self.render_feeds()
        self.render_playbacks()

        self.updater = UpdateManager(
            self,
            self._on_app_close,
        )

        self.after(
            1500,
            self.updater.check,
        )

        self.playback_settings = load_playback_settings()
        self._settings_window = None

        self.protocol(
            "WM_DELETE_WINDOW",
            self._on_app_close
        )
        # Fallback for releases that reach the Hub rather than the source tile.
        self.bind("<ButtonRelease-1>", self._on_hub_drag_release, add="+")
        self.bind("<Escape>", self._on_drag_escape, add="+")
        self.bind("<Unmap>", self._on_hub_unmap, add="+")

        schedule_playback_restore(self)

    def toggle_youtube_account(self):
        if self.youtube_signed_in:
            self.sign_out_youtube()
        else:
            self.sign_in_youtube()

    def _show_drag_preview(self, x, y):
        self._drag_preview_position = (x, y)

        if self._drag_preview_after is None:
            self._drag_preview_after = self.after(
                16,
                self._draw_drag_preview
            )

    def _draw_drag_preview(self):
        from PIL import Image, ImageTk, ImageOps

        self._drag_preview_after = None

        if (
            self._drag_feed is None
            or not self._drag_active
            or self._drag_preview_position is None
        ):
            return

        x, y = self._drag_preview_position

        px = x - self.winfo_rootx()
        py = y - self.winfo_rooty()

        width = self.winfo_width()
        height = self.winfo_height()

        if not (0 <= px < width and 0 <= py < height):
            if self._drag_preview is not None:
                self._drag_preview.place_forget()
                self.update_idletasks()
            return

        preview = self._drag_preview

        if preview is None:
            preview = tk.Label(
                self,
                text=self._drag_feed.get("name") or "Feed",
                compound="top",
                bg="#24272d",
                fg="#ffffff",
                font=("Segoe UI", 10, "bold"),
                wraplength=164,
                justify="center",
                padx=6,
                pady=6,
                bd=0,
                highlightthickness=2,
                highlightbackground="#2f8cff",
                takefocus=False,
            )

            preview.image_ref = None
            preview.source_image = None

            self._drag_preview = preview

        thumbnail_url = self._drag_feed.get("thumbnail")

        if not thumbnail_url:
            url = self._drag_feed.get("url", "")

            if is_youtube_url(url):
                video_id = youtube_video_id(url)
                thumbnail_url = (
                    f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg"
                )

        cached = self._thumbnail_cache.get(thumbnail_url)

        # Only recreate the image when its source changes.
        if (
            preview.image_ref is None
            or preview.source_image is not cached
        ):
            if cached is not None:
                image = ImageOps.pad(
                    cached,
                    (164, 92),
                    method=Image.Resampling.LANCZOS,
                    color="#15171a"
                )

            else:
                image = Image.new(
                    "RGB",
                    (164, 92),
                    "#15171a"
                )

            preview.image_ref = ImageTk.PhotoImage(
                image,
                master=preview
            )

            preview.source_image = cached
            preview.configure(image=preview.image_ref)

        gap = 16

        left = px + gap + preview.winfo_reqwidth() > width
        above = py + gap + preview.winfo_reqheight() > height

        anchor = (
            "sw" if above and not left else
            "se" if above and left else
            "ne" if left else
            "nw"
        )

        was_placed = bool(preview.place_info())

        preview.place(
            x=px - gap if left else px + gap,
            y=py - gap if above else py + gap,
            anchor=anchor,
        )

        if not was_placed:
            preview.lift()

        # Force pending geometry and background painting to finish.
        self.update_idletasks()

    def _hide_drag_preview(self):
        if self._drag_preview_after is not None:
            try:
                self.after_cancel(self._drag_preview_after)
            except tk.TclError:
                pass

            self._drag_preview_after = None

        self._drag_preview_position = None

        preview = self._drag_preview
        self._drag_preview = None

        if preview is not None:
            try:
                preview.destroy()
                self.update_idletasks()
            except tk.TclError:
                pass

    def sign_in_youtube(self):
        self.youtube_account_button.configure(
            text="Signing in...",
            state="disabled",
        )
        self.status.configure(
            text="Sign in to YouTube in the window that opened."
        )

        self._youtube_account_process = multiprocessing.Process(
            target=run_youtube_account,
            args=("signin",),
            daemon=True,
        )
        self._youtube_account_process.start()
        self._poll_youtube_account("signin")

    def sign_out_youtube(self):
        self.youtube_signed_in = False
        self.youtube_account_button.configure(
            text="Signing out...",
            state="disabled",
        )
        self.status.configure(text="Signing out of YouTube...")

        self._youtube_account_process = multiprocessing.Process(
            target=run_youtube_account,
            args=("signout",),
            daemon=True,
        )
        self._youtube_account_process.start()
        self._poll_youtube_account("signout")

    def _poll_youtube_account(self, action):
        signed_in = youtube_signed_in()
        process = getattr(self, "_youtube_account_process", None)

        if action == "signin" and signed_in:
            self.youtube_signed_in = True
            self.youtube_account_button.configure(
                text="Sign out",
                state="normal",
            )
            self.status.configure(text="YouTube account signed in.")
            return

        if action == "signout" and not signed_in:
            self.youtube_signed_in = False
            self.youtube_account_button.configure(
                text="Sign in",
                state="normal",
            )
            self.status.configure(text="YouTube account signed out.")
            return

        if process is not None and process.is_alive():
            self.after(500, lambda: self._poll_youtube_account(action))
            return

        # The browser process closed without reaching the expected state.
        # Re-read the state one last time, then restore the appropriate button.
        self.youtube_signed_in = youtube_signed_in()
        self.youtube_account_button.configure(
            text="Sign out" if self.youtube_signed_in else "Sign in",
            state="normal",
        )

        if action == "signin":
            self.status.configure(
                text="YouTube sign-in was not detected."
                if not self.youtube_signed_in
                else "YouTube account signed in."
            )
        else:
            self.status.configure(
                text="YouTube account signed out."
                if not self.youtube_signed_in
                else "YouTube sign-out was not completed."
            )

    def _refresh_youtube_button(self):
        """Refresh the header button from the persistent session state."""
        self.youtube_signed_in = youtube_signed_in()
        self.youtube_account_button.configure(
            text="Sign out" if self.youtube_signed_in else "Sign in",
            state="normal",
        )

    def _build_ui(self):
        self.configure(fg_color="#202329")

        top = ctk.CTkFrame(self, fg_color="#202329", height=42, corner_radius=0)
        top.pack(fill="x")
        top.pack_propagate(False)
        ctk.CTkLabel(
            top, text=APP_TITLE, anchor="w",
            font=ctk.CTkFont(size=16, weight="bold")
        ).pack(side="left", padx=16)
        self.add_playback_button = ctk.CTkButton(
            top, text="+ Playback", width=105, height=28,
            command=self.show_add_playback_menu
        )
        self.add_playback_button.pack(side="right", padx=8, pady=7)
        self.youtube_account_button = ctk.CTkButton(
            top,
            text="Sign out" if self.youtube_signed_in else "Sign in",
            width=75,
            height=28,
            fg_color="#2f8cff",
            hover_color="#1f6fc9",
            command=self.toggle_youtube_account,
        )
        self.youtube_account_button.pack(
            side="right",
            padx=(0, 4),
            pady=7,
        )
        ctk.CTkButton(
            top, text="+ Feed", width=80, height=28,
            command=self.add_feed
        ).pack(side="right", pady=7)

        ctk.CTkButton(
            top,
            text="Settings",
            width=85,
            height=28,
            command=self.open_settings,
        ).pack(
            side="right",
            padx=4,
            pady=7,
        )

        # A stationary label in the header replaces the moving drag ghost.
        # Reserve the space permanently so dragging never shifts the UI.
        self._drag_indicator = ctk.CTkLabel(
            top, text="", anchor="w", height=28,
            text_color="#80b8ff",
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self._drag_indicator.pack(side="left", fill="x", expand=True, padx=(0, 8))

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True)

        sidebar = ctk.CTkFrame(body, width=275, fg_color="#191b20", corner_radius=0)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)

        ctk.CTkLabel(
            sidebar, text="Feeds", anchor="w",
            font=ctk.CTkFont(size=27, weight="bold")
        ).pack(fill="x", padx=20, pady=(18, 12))

        self.add_feed_card = ctk.CTkButton(
            sidebar, text="+", width=220, height=78,
            fg_color="#292d34", hover_color="#333840",
            border_width=1, border_color="#69717d",
            font=ctk.CTkFont(size=28), command=self.add_feed
        )
        self.add_feed_card.pack(fill="x", padx=20, pady=(0, 10))

        self.feed_area = ctk.CTkScrollableFrame(sidebar, fg_color="transparent")
        self.feed_area.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        separator = ctk.CTkFrame(body, width=2, fg_color="#586b90", corner_radius=0)
        separator.pack(side="left", fill="y")

        main = ctk.CTkFrame(body, fg_color="#202329", corner_radius=0)
        main.pack(side="left", fill="both", expand=True)

        ctk.CTkLabel(
            main, text="Outputs", anchor="w",
            font=ctk.CTkFont(size=31, weight="bold")
        ).pack(fill="x", padx=32, pady=(20, 12))

        self.output_area = ctk.CTkScrollableFrame(main, fg_color="transparent")
        self.output_area.pack(fill="both", expand=True, padx=22, pady=(0, 10))

        self.status = ctk.CTkLabel(main, text="", text_color="#7f8792")
        self.status.pack(fill="x", padx=30, pady=(0, 8))

    def _load_data(self):
        try:
            with open(FEEDS_FILE, "r", encoding="utf-8") as file:
                data = json.load(file)
            if isinstance(data, list):
                return data, []
            return data.get("feeds", []), data.get("playbacks", [])
        except (OSError, ValueError, TypeError):
            return [], []

    def save_data(self):
        with open(FEEDS_FILE, "w", encoding="utf-8") as file:
            json.dump({"feeds": self.feeds, "playbacks": self.playbacks}, file, indent=2)
        save_playback_session(self)

    def open_settings(self):
        existing = self._settings_window

        if existing is not None and existing.winfo_exists():
            existing.lift()
            return

        window = ctk.CTkToplevel(self)

        self._settings_window = window

        window.title("Downlink Settings")
        window.geometry("420x245")
        window.resizable(False, False)
        window.transient(self)

        value = tk.BooleanVar(
            master=window,
            value=self.playback_settings["custom_controls"],
        )

        ctk.CTkLabel(
            window,
            text="Playback",
            font=ctk.CTkFont(size=19, weight="bold"),
        ).pack(
            anchor="w",
            padx=20,
            pady=(18, 12),
        )

        ctk.CTkSwitch(
            window,
            text="Use Downlink playback controls",
            variable=value,
        ).pack(
            anchor="w",
            padx=20,
        )

        ctk.CTkLabel(
            window,
            text="Applies when opening or reopening a playback.",
            text_color="#a9aeb5",
            wraplength=380,
            justify="left",
        ).pack(
            anchor="w",
            padx=20,
            pady=(8, 12),
        )

        startup_available = startup_supported()

        try:
            start_enabled = startup_enabled()

        except OSError:
            start_enabled = False
            startup_available = False


        startup_value = tk.BooleanVar(
            master=window,
            value=start_enabled,
        )

        restore_value = tk.BooleanVar(
            master=window,
            value=self.playback_settings.get(
                "restore_playbacks",
                False,
            ),
        )


        ctk.CTkLabel(
            window,
            text="Startup",
            font=ctk.CTkFont(
                size=19,
                weight="bold",
            ),
        ).pack(
            anchor="w",
            padx=20,
            pady=(12, 10),
        )


        ctk.CTkSwitch(
            window,
            text="Launch Downlink on Windows startup",
            variable=startup_value,
            state=(
                "normal"
                if startup_available
                else "disabled"
            ),
        ).pack(
            anchor="w",
            padx=20,
            pady=(0, 8),
        )


        ctk.CTkSwitch(
            window,
            text="Restore previous playback windows",
            variable=restore_value,
        ).pack(
            anchor="w",
            padx=20,
        )


        ctk.CTkLabel(
            window,
            text=(
                "Startup is available in the packaged Windows "
                "executable. Previous playbacks are restored "
                "when Downlink opens."
            ),
            text_color="#a9aeb5",
            wraplength=380,
            justify="left",
        ).pack(
            anchor="w",
            padx=20,
            pady=(8, 12),
        )

        def save():
            settings = {
                **self.playback_settings,
                "custom_controls": bool(value.get()),
                "restore_playbacks": bool(restore_value.get()),
            }

            try:
                if startup_available:
                    set_startup_enabled(
                        bool(startup_value.get())
                    )
                save_playback_settings(settings)


            except OSError as exc:
                messagebox.showerror(
                    "Settings",
                    str(exc),
                    parent=window,
                )
                return

            self.playback_settings = settings

            save_playback_session(self)

            self.status.configure(
                text="Playback settings saved."
            )

            window.destroy()

            self._settings_window = None

        ctk.CTkButton(
            window,
            text="Check for updates",
            command=lambda: self.updater.check(
                manual=True
            ),

        ).pack(
            anchor="w",
            padx=20,
            pady=(4, 8),
        )

        ctk.CTkButton(
            window,
            text="Save",
            command=save,
        ).pack(
            anchor="e",
            padx=20,
            pady=(0, 10),
        )

    def render_feeds(self):
        # An asynchronous thumbnail update can destroy the widget that owns
        # the mouse press. Cancel before replacing it unless committing a drop.
        if self._drag_feed is not None and not self._drag_finishing:
            self._cancel_feed_drag()
        for child in self.feed_area.winfo_children():
            child.destroy()

        assigned_names = {
            name
            for playback in self.playbacks
            for name in playback.get("feeds", [])
            if name
        }
        groups = {}
        for feed in self.feeds:
            if feed.get("name") in assigned_names:
                continue
            group = feed.get("group") or "Feeds"
            groups.setdefault(group, []).append(feed)

        for group_name, feeds in groups.items():
            ctk.CTkLabel(
                self.feed_area, text=group_name, anchor="w",
                font=ctk.CTkFont(size=16, weight="bold")
            ).pack(fill="x", padx=5, pady=(8, 4))
            for feed in feeds:
                tile = FeedSidebarTile(self.feed_area, feed, self)
                tile.pack(fill="x", padx=2, pady=4)
                self.load_thumbnail(tile.thumbnail, feed, (72, 78))

    def render_playbacks(self):
        if self._drag_feed is not None and not self._drag_finishing:
            self._cancel_feed_drag()
        for child in self.output_area.winfo_children():
            child.destroy()

        self.output_tiles = []

        if not self.playbacks:
            empty = ctk.CTkLabel(
                self.output_area,
                text="No outputs yet\nCreate one with + Playback, then drag feeds here.",
                text_color="#777f8b", font=ctk.CTkFont(size=15)
            )
            empty.pack(expand=True, pady=120)
            return

        for playback in self.playbacks:
            OutputTile(self.output_area, playback, self).pack(fill="x", padx=8, pady=9)

    def load_thumbnail(self, widget, feed, size):
        source_url = feed.get("url", "")
        thumbnail_url = feed.get("thumbnail")

        if not thumbnail_url and is_youtube_url(source_url):
            video_id = youtube_video_id(source_url)

            thumbnail_url = (
                f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg"
            )

        if not thumbnail_url:
            widget.configure(
                text="LIVE",
                text_color="#666d78"
            )
            return

        cached_image = self._thumbnail_cache.get(thumbnail_url)

        if cached_image is not None:
            self.set_thumbnail(widget, cached_image, size)
            return

        def fetch():
            try:
                from PIL import Image

                loaded_url = thumbnail_url

                candidates = dict.fromkeys((
                    thumbnail_url,
                    thumbnail_url.replace(
                        "/maxresdefault.jpg",
                        "/hqdefault.jpg"
                    ),
                ))

                for candidate_url in candidates:
                    try:
                        with urlopen(
                            candidate_url,
                            timeout=8
                        ) as response:
                            data = response.read()

                        image = Image.open(
                            BytesIO(data)
                        ).convert("RGB")

                        loaded_url = candidate_url
                        break

                    except Exception:
                        continue

                else:
                    raise OSError("Thumbnail unavailable")

                # Cache the larger image instead of permanently
                # shrinking it to the sidebar thumbnail size.
                image.thumbnail((480, 270))

                def apply():
                    self._thumbnail_cache[thumbnail_url] = image
                    self._thumbnail_cache[loaded_url] = image

                    if (
                        feed.get("url", "") == source_url
                        and not feed.get("thumbnail")
                        and is_youtube_url(source_url)
                    ):
                        feed["thumbnail"] = loaded_url
                        self.save_data()

                    self.set_thumbnail(
                        widget,
                        image,
                        size
                    )

                self.after(0, apply)

            except Exception:
                def fallback():
                    try:
                        if widget.winfo_exists():
                            widget.configure(
                                text="LIVE",
                                text_color="#666d78"
                            )
                    except tk.TclError:
                        pass

                try:
                    self.after(0, fallback)
                except (tk.TclError, RuntimeError):
                    pass

        threading.Thread(
            target=fetch,
            daemon=True
        ).start()

    def set_thumbnail(self, widget, image, size=None):
        try:
            if not widget.winfo_exists():
                return

            display_image = image.copy()

            if size is not None:
                display_image.thumbnail(size)

            ref = ctk.CTkImage(
                light_image=display_image,
                dark_image=display_image,
                size=display_image.size
            )

            widget.image_ref = ref

            widget.configure(
                image=ref,
                text=""
            )

        except tk.TclError:
            pass

    def add_feed(self):
        ThemedForm(
            self, "Add saved feed",
            [("name", "Name", ""), ("url", "Link", "https://..."),
             ("credit_url", "Credit link", ""), ("group", "Group", "Feeds")],
            self.finish_feed
        )

    def finish_feed(self, values):
        self.feeds.append({
            "name": values["name"],
            "url": values["url"],
            "credit_url": values.get("credit_url", ""),
            "group": values.get("group") or "Feeds",
            "thumbnail": None,
        })
        self.save_data()
        self.render_feeds()

    def edit_feed(self, feed):
        ThemedForm(
            self,
            "Edit saved feed",
            [
                ("name", "Name", feed.get("name", "")),
                ("url", "Link", feed.get("url", "")),
                ("credit_url", "Credit link", feed.get("credit_url") or ""),
                ("group", "Group", feed.get("group", "Feeds")),
            ],
            lambda values: self.finish_edit_feed(feed, values),
        )

    def finish_edit_feed(self, feed, values):
        if feed not in self.feeds:
            return
        old_name = feed.get("name")
        new_name = values["name"]
        feed.update({
            "name": new_name,
            "url": values["url"],
            "credit_url": values.get("credit_url", ""),
            "group": values.get("group") or "Feeds",
        })
        if old_name != new_name:
            for playback in self.playbacks:
                playback["feeds"] = [new_name if name == old_name else name for name in playback.get("feeds", [])]
        self.save_data()
        self.render_feeds()
        self.render_playbacks()
        for playback in self.playbacks:
            self.refresh_open_playback(playback)

    def delete_feed(self, tile_or_feed):
        feed = getattr(tile_or_feed, "feed", tile_or_feed)
        if feed not in self.feeds:
            return
        self.feeds.remove(feed)
        # Remove deleted feed from all outputs too.
        name = feed.get("name")
        for playback in self.playbacks:
            playback["feeds"] = [None if n == name else n for n in playback.get("feeds", [])]
        self.save_data()
        self.render_feeds()
        self.render_playbacks()
        for playback in self.playbacks:
            self.refresh_open_playback(playback)

    def add_playback(self):
        ThemedForm(
            self, "New output",
            [("name", "Name", f"Output {len(self.playbacks) + 1}")],
            self.finish_playback
        )

    def show_add_playback_menu(self):
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="New playback", command=self.add_playback)
        menu.add_command(label="Import playback...", command=self.import_playback)
        try:
            x = self.add_playback_button.winfo_rootx()
            y = self.add_playback_button.winfo_rooty() + self.add_playback_button.winfo_height()
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def import_playback(self):
        input_path = filedialog.askopenfilename(
            parent=self,
            title="Import playback",
            filetypes=[("Downlink playback", "*.dwnlnk")],
        )
        if not input_path:
            return
        if not input_path.lower().endswith(".dwnlnk"):
            messagebox.showerror(
                "Import failed",
                "Only .dwnlnk playback files can be imported.",
                parent=self,
            )
            return
        try:
            with open(input_path, "r", encoding="utf-8") as file:
                import_data = json.load(file)
            if import_data.get("format") != "downlink-playback" or import_data.get("version") != 1:
                raise ValueError("This is not a supported Downlink playback export.")
            imported_playback = import_data["playback"]
            imported_feeds = import_data["feeds"]
            if not isinstance(imported_playback.get("name"), str) or not isinstance(imported_playback.get("feeds"), list):
                raise ValueError("The playback data is incomplete.")
            if not isinstance(imported_feeds, list) or not all(
                isinstance(feed, dict) and isinstance(feed.get("name"), str) and isinstance(feed.get("url"), str)
                for feed in imported_feeds
            ):
                raise ValueError("The feed data is incomplete.")
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            messagebox.showerror("Import failed", str(exc), parent=self)
            return

        existing_feed_names = {feed.get("name") for feed in self.feeds}
        new_feeds = [feed for feed in imported_feeds if feed["name"] not in existing_feed_names]
        self.feeds.extend(new_feeds)
        base_name = imported_playback["name"] or "Imported playback"
        playback_name = base_name
        existing_playback_names = {playback.get("name") for playback in self.playbacks}
        suffix = 2
        while playback_name in existing_playback_names:
            playback_name = f"{base_name} ({suffix})"
            suffix += 1
        self.playbacks.append({"name": playback_name, "feeds": list(imported_playback["feeds"])})
        self.save_data()
        self.render_feeds()
        self.render_playbacks()
        self.status.configure(text=f"Imported {playback_name} with {len(new_feeds)} new feed(s)")

    def finish_playback(self, values):
        self.playbacks.append({"name": values["name"], "feeds": [None]})
        self.save_data()
        self.render_playbacks()

    def export_playback_feeds(self, playback):
        feed_names = playback.get("feeds", [])
        assigned_feeds = [
            feed for feed in self.feeds
            if feed.get("name") in feed_names
        ]
        default_name = playback.get("name", "playback").replace("/", "-").replace("\\", "-")
        output_path = filedialog.asksaveasfilename(
            parent=self,
            title="Export playback feeds",
            initialfile=f"{default_name}",
            defaultextension=".dwnlnk",
            filetypes=[("Downlink playback", "*.dwnlnk")],
        )
        if not output_path:
            return
        export_data = {
            "format": "downlink-playback",
            "version": 1,
            "playback": {
                "name": playback.get("name", "Output"),
                "feeds": list(feed_names),
            },
            "feeds": assigned_feeds,
        }
        try:
            with open(output_path, "w", encoding="utf-8") as file:
                json.dump(export_data, file, indent=2)
        except OSError as exc:
            messagebox.showerror("Export failed", str(exc), parent=self)
            return
        self.status.configure(text=f"Exported {len(assigned_feeds)} feed(s) to {output_path}")

    def rename_playback(self, playback):
        ThemedForm(
            self, "Rename output", [("name", "Name", playback["name"])],
            lambda values: self.finish_rename(playback, values)
        )

    def edit_playback(self, playback):
        ThemedForm(
            self,
            "Edit output",
            [
                ("name", "Name", playback.get("name", "Output")),
                ("feed_count", "Feeds", str(len(playback.get("feeds", [None])))),
            ],
            lambda values: self.finish_edit_playback(playback, values),
        )

    def finish_edit_playback(self, playback, values):
        try:
            feed_count = max(1, int(values["feed_count"]))
        except ValueError:
            messagebox.showerror("Invalid feed count", "Feeds must be a whole number.", parent=self)
            return

        old_name = playback.get("name")
        new_name = values["name"]
        assigned = playback.setdefault("feeds", [None])
        if feed_count > len(assigned):
            assigned.extend([None] * (feed_count - len(assigned)))
        else:
            del assigned[feed_count:]

        playback["name"] = new_name
        window = self.windows.get(id(playback))

        if window is not None and window.winfo_exists():
            window.title(new_name)

            if hasattr(window, "_titlebar"):
                window._titlebar.title_label.configure(text=new_name)

        self.save_data()
        self.render_feeds()
        self.render_playbacks()
        self.refresh_open_playback(playback)


    def finish_rename(self, playback, values):
        playback["name"] = values["name"]
        self.save_data()
        self.render_playbacks()
        self.refresh_open_playback(playback)

    def clear_output(self, playback):
        playback["feeds"] = [None] * max(1, len(playback.get("feeds", [])))
        self.save_data()
        self.render_playbacks()
        self.refresh_open_playback(playback)

    def delete_playback(self, playback):
        if playback not in self.playbacks:
            return
        self.playbacks.remove(playback)
        window = self.windows.pop(id(playback), None)
        if window and window.winfo_exists():
            window._on_close()
        self.save_data()
        self.render_playbacks()

    def begin_feed_drag(self, feed, x, y, source=None):
        if self._drag_finishing:
            return
        self._cancel_feed_drag()
        self._drag_feed = feed
        self._drag_source = source
        self._drag_feed_start = (x, y)
        self._drag_active = False
        # Windows can lose a release when the originating tile is destroyed
        # or the cursor leaves the application. Cancel stale gestures safely.
        if platform.system() == "Windows":
            self._drag_watch_id = self.after(75, self._watch_feed_drag)

    def _watch_feed_drag(self):
        self._drag_watch_id = None
        if self._drag_feed is None or self._drag_finishing:
            return
        if not self.winfo_ismapped():
            self._cancel_feed_drag()
            return
        try:
            # VK_LBUTTON; the high bit reports whether the button is down.
            # Respect Windows' swapped primary mouse button setting.
            user32 = ctypes.windll.user32
            button = 0x02 if user32.GetSystemMetrics(23) else 0x01
            pressed = bool(user32.GetAsyncKeyState(button) & 0x8000)
        except (OSError, AttributeError):
            return
        if pressed:
            self._drag_release_seen_at = None
        elif self._drag_release_seen_at is None:
            # Allow the normal Tk ButtonRelease event time to be delivered.
            self._drag_release_seen_at = time.monotonic()
        elif time.monotonic() - self._drag_release_seen_at >= 0.1:
            # A missed release must NOT move a feed to whatever happens to
            # be underneath the pointer. Safely discard the stale gesture.
            self._cancel_feed_drag()
            return
        self._drag_watch_id = self.after(75, self._watch_feed_drag)

    def _on_hub_drag_release(self, event):
        if self._drag_feed is not None and not self._drag_finishing:
            self.end_feed_drag(event.x_root, event.y_root)

    def _on_drag_escape(self, _event=None):
        if self._drag_feed is not None and not self._drag_finishing:
            self._cancel_feed_drag()
            return "break"

    def _on_hub_unmap(self, event):
        if event.widget is self and not self._drag_finishing:
            self._cancel_feed_drag()

    def update_feed_drag(self, x, y):
        if (
            self._drag_feed is None
            or self._drag_feed_start is None
            or self._drag_finishing
        ):
            return

        sx, sy = self._drag_feed_start

        if not self._drag_active:
            if abs(x - sx) + abs(y - sy) < 10:
                return

            self._drag_active = True

        self._show_drag_preview(x, y)
        self._update_drop_target(x, y)

    def end_feed_drag(self, x, y):
        if self._drag_feed is None or self._drag_finishing:
            return
        self._drag_finishing = True
        try:
            if self._drag_active:
                self._drop_feed_at_point(self._drag_feed, x, y)
        finally:
            # Even if saving, rendering or opening a playback fails, the
            # overlay and drag state cannot remain on screen.
            self._drag_finishing = False
            self._cancel_feed_drag()

    def _cancel_feed_drag(self):
        self._hide_drag_preview()
        watch_id = self._drag_watch_id
        self._drag_watch_id = None
        self._drag_release_seen_at = None
        if watch_id is not None:
            try:
                self.after_cancel(watch_id)
            except tk.TclError:
                pass

        self._drag_feed = None
        self._drag_source = None
        self._drag_feed_start = None
        self._drag_active = False
        try:
            self._drag_indicator.configure(text="")
            self._clear_drop_highlights()
        except tk.TclError:
            # A tile may already have been destroyed during a refresh.
            pass

    def _update_drop_target(self, x, y):
        target = None
        for output in self.output_tiles:
            slot = output.slot_at_point(x, y)
            if slot is not None:
                target = (output, slot)
                break
        for output in self.output_tiles:
            output.set_drop_highlight(False)
            output.set_slot_highlight(target[1] if target and output is target[0] else None)

    def _clear_drop_highlights(self):
        for output in self.output_tiles:
            output.set_drop_highlight(False)
            output.set_slot_highlight(None)

    def _drop_feed_at_point(self, feed, x, y):
        target = next(
            ((output, output.slot_at_point(x, y)) for output in self.output_tiles
             if output.slot_at_point(x, y) is not None),
            None
        )
        if target is None:
            if self._drag_source is not None:
                self._clear_source_slot()
                self.save_data()
                self.status.configure(text=f"Returned {feed.get('name')} to the feed list.")
                self.render_playbacks()
                self.render_feeds()
                self.refresh_open_playback(self._drag_source[0])
            else:
                self.status.configure(text="Drop the feed onto a preset slot.")
            return
        self.drop_feed_at(target[0].playback, target[1])

    def _clear_source_slot(self):
        if self._drag_source is None:
            return
        source_playback, source_index = self._drag_source
        assigned = source_playback.setdefault("feeds", [None])
        if 0 <= source_index < len(assigned):
            assigned[source_index] = None

    def drop_feed_at(self, playback, slot_index=None):
        if self._drag_feed is None or slot_index is None:
            return
        feed = self._drag_feed
        name = feed.get("name")
        assigned = playback.setdefault("feeds", [None])
        if slot_index >= len(assigned):
            return
        if self._drag_source is not None:
            source_playback, source_index = self._drag_source
            if source_playback is playback and source_index == slot_index:
                return
            self._clear_source_slot()
        assigned[slot_index] = name
        self.save_data()
        self.status.configure(text=f"Placed {name} in slot {slot_index + 1} of {playback['name']}.")
        self.render_playbacks()
        self.render_feeds()
        self.refresh_open_playback(playback)
        if self._drag_source is not None and self._drag_source[0] is not playback:
            self.refresh_open_playback(self._drag_source[0])

    def quick_add_feed(self, feed):
        for playback in self.playbacks:
            assigned = playback.setdefault("feeds", [None])
            try:
                slot_index = assigned.index(None)
            except ValueError:
                continue
            assigned[slot_index] = feed.get("name")
            self.save_data()
            self.status.configure(text=f"Placed {feed.get('name')} in slot {slot_index + 1} of {playback['name']}.")
            self.render_playbacks()
            self.render_feeds()
            self.refresh_open_playback(playback)
            return
        self.status.configure(text="Add a preset slot before assigning this feed.")

    def _on_app_close(self):

        save_playback_session(self)
        self._closing_app = True

        self.updater.close()

        self._cancel_feed_drag()

        for window in list(self.windows.values()):

            if window.winfo_exists():

                window._on_close()

        release_vlc_instance()

        self.destroy()


    def open_playback(self, playback):
        key = id(playback)

        window = self.windows.get(key)

        # Existing playback: bring it forward without resetting it.
        if window is not None and window.winfo_exists():
            self.refresh_open_playback(playback)
            self.show_playback_window(window)
            return

        # Create a new playback window.
        window = PlayerWindow(
            self,
            title=playback["name"]
        )

        window.withdraw()

        window.playback = playback

        self.windows[key] = window

        window.playback_id = key
        window.loading_popup = None

        window._slot_specs = []
        window._slot_tokens = {}
        window._slot_results = queue.Queue()
        window._sync_title = None

        self.refresh_open_playback(playback)

        # Default size for playbacks without saved placement.
        window.resize_for_count(
            max(1, len(playback.get("feeds", [])))
        )

        self.show_playback_window(window)

        # Restore the previously saved window placement.
        saved_placement = playback.get("window_placement")

        if saved_placement:
            if not restore_window_placement(
                window,
                saved_placement
            ):
                debug_log("WINDOW_PLACEMENT_RESTORE_FAILED")

        self._poll_slot_results(window)
        save_playback_session(self)

    def _remove_slot_pane(self, window, index):
        for pane in list(window.panes):
            if getattr(pane, "box_number", None) != index + 1:
                continue

            if window._fullscreen_browser is pane:
                window._fullscreen_browser = None

            window.panes.remove(pane)
            pane.stop()

    def _slot_placeholder(self, window, index, message=None):
        pane = PlaceholderPane(
            window.grid_frame,
            window.title(),
            index + 1
        )

        pane._slot_status = message is not None

        if message:
            pane.label.configure(text=message, wraplength=230)

        window.panes.append(pane)
        return pane

    def _resolve_slot(self, results, index, token, url):
        try:
            stream_url, thumbnail, headers = resolve_stream(url)

            results.put((
                index, token, stream_url,
                thumbnail, headers, None
            ))

        except Exception as exc:
            results.put((
                index, token, None,
                None, None, str(exc)
            ))

    def _poll_slot_results(self, window):
        if not window.winfo_exists() or self.windows.get(window.playback_id) is not window:
            return

        try:
            while True:
                try:
                    index, token, stream_url, thumbnail, headers, error = window._slot_results.get_nowait()
                except queue.Empty:
                    break

                if window._slot_tokens.get(index) is not token:
                    continue

                if not 0 <= index < len(window._slot_specs):
                    continue

                spec = window._slot_specs[index]

                if not spec or not spec[1] or is_youtube_url(spec[1]):
                    continue

                name, source_url, credit_url = spec

                self._remove_slot_pane(window, index)

                if error or not stream_url:
                    self._slot_placeholder(
                        window, index,
                        f"{name}\nUnable to play feed"
                    )

                    debug_log(f"[{name}] RESOLVE_FEED failed")

                else:
                    try:
                        window.add_stream(
                            stream_url,
                            name,
                            headers=headers,
                            original_url=source_url,
                            slot_index=index,
                            credit_url=credit_url
                        )

                    except Exception as exc:
                        self._slot_placeholder(
                            window, index,
                            f"{name}\nUnable to start player"
                        )

                        debug_log(
                            f"STREAM_START_FAILED type={type(exc).__name__}"
                        )

                    if thumbnail:
                        feed = next(
                            (
                                f for f in self.feeds
                                if f.get("name") == name
                                and f.get("url") == source_url
                            ),
                            None
                        )

                        if feed is not None and feed.get("thumbnail") != thumbnail:
                            feed["thumbnail"] = thumbnail
                            self.save_data()

                            if self._drag_feed is None:
                                self.render_feeds()
                                self.render_playbacks()

                window._configure_layout(resize=False)

        finally:
            if window.winfo_exists():
                window._slot_poll_id = window.after(
                    100,
                    lambda: self._poll_slot_results(window)
                )

    def _sync_slots(self, playback, window):
        desired = []

        for name in playback.get("feeds", []) or [None]:
            feed = next(
                (
                    f for f in self.feeds
                    if name and f.get("name") == name
                ),
                None
            )

            desired.append(
                (
                    feed.get("name", ""),
                    feed.get("url", ""),
                    feed.get("credit_url") or ""
                )
                if feed and feed.get("url")
                else None
            )

        previous = window._slot_specs
        title = playback.get("name", "Output")

        if desired == previous and title == window._sync_title:
            return

        window._slot_specs = desired
        window._sync_title = title
        window.title(title)
        window.set_layout_size_count(len(desired))

        for i in range(max(len(previous), len(desired))):
            old = previous[i] if i < len(previous) else None
            new = desired[i] if i < len(desired) else None

            if i >= len(desired):
                window._slot_tokens.pop(i, None)
                self._remove_slot_pane(window, i)
                continue

            if i < len(previous) and old == new:
                continue

            # Metadata-only changes preserve native playback.
            if old and new and old[1] == new[1] and not is_youtube_url(new[1]):
                for pane in window.panes:
                    if (
                        getattr(pane, "box_number", None) == i + 1
                        and isinstance(pane, StreamPane)
                    ):
                        pane.stream_title = new[0]
                        pane._actions.title = new[0]
                        pane._actions.credit = credit_text(
                            new[0], new[1], new[2]
                        )

                continue

            self._remove_slot_pane(window, i)

            token = object()
            window._slot_tokens[i] = token

            if new is None:
                self._slot_placeholder(window, i)

            elif not is_youtube_url(new[1]):
                self._slot_placeholder(
                    window, i, f"{new[0]}\nLoading..."
                )

                threading.Thread(
                    target=self._resolve_slot,
                    args=(
                        window._slot_results,
                        i,
                        token,
                        new[1]
                    ),
                    daemon=True
                ).start()

        yt_slots = [
            (
                i,
                {
                    "name": s[0],
                    "url": s[1],
                    "credit_url": s[2]
                }
            )
            for i, s in enumerate(desired)
            if s and is_youtube_url(s[1])
        ]

        browser = next(
            (
                p for p in window.panes
                if isinstance(p, YouTubeBrowser)
            ),
            None
        )

        if yt_slots:
            if browser is None:
                window.add_youtube_feeds(yt_slots, len(desired))

            elif browser.process.is_alive():
                browser.update_feeds(
                    yt_slots,
                    len(desired),
                    title
                )

            else:
                if window._fullscreen_browser is browser:
                    window._fullscreen_browser = None

                window.panes.remove(browser)
                browser.stop()

                window.add_youtube_feeds(
                    yt_slots, len(desired)
                )

        elif browser is not None:
            if window._fullscreen_browser is browser:
                window._fullscreen_browser = None

            window.panes.remove(browser)
            browser.stop()

        for pane in window.panes:
            if (
                isinstance(pane, PlaceholderPane)
                and not getattr(pane, "_slot_status", False)
            ):
                pane.label.configure(
                    text=f"{title}: {pane.box_number}"
                )

        window._configure_layout(resize=False)

    def show_playback_window(self, window):
        if window is None or not window.winfo_exists():
            return

        try:
            window.deiconify()
            window.lift()
        except tk.TclError:
            pass


    def refresh_open_playback(self, playback):
        window = self.windows.get(id(playback))

        if window is not None and window.winfo_exists():
            self._sync_slots(playback, window)

    def set_active_window(self, window):
        if window.winfo_exists():
            self.active_window = window

    def resolve_and_add(self, feed, window, generation, loading_popup=None, slot_index=None):
        try:
            debug_log(f"[{feed['name']}] RESOLVE_FEED starting original={redact_url(feed['url'])}")
            stream_url, thumbnail, headers = resolve_stream(feed["url"])

            if not self._is_current_playback(window, generation):
                return

            if thumbnail and feed.get("thumbnail") != thumbnail:
                feed["thumbnail"] = thumbnail
                self.after(0, self.save_data)
                self.after(0, self.render_feeds)
                self.after(0, self.render_playbacks)

            self.after(0, lambda: self._add_resolved_stream(
                window, generation, stream_url, feed["name"], headers, feed["url"], slot_index, feed.get("credit_url")
            ))
        except Exception as exc:
            debug_log(f"[{feed['name']}] RESOLVE_FEED failed error={exc!r}")

            if not self._is_current_playback(window, generation):
                return

            error_message = str(exc)
            self.after(0, lambda msg=error_message: messagebox.showerror(
                "Couldn't play that link", msg, parent=window
            ))
        finally:
            if loading_popup is not None:
                self.after(0, loading_popup.mark_done)

    def _is_current_playback(self, window, generation):
        return (
            window.winfo_exists()
            and window._open_generation == generation
            and any(current is window for current in self.windows.values())
        )

    def _add_resolved_stream(self, window, generation, stream_url, title, headers, original_url, slot_index=None, credit_url=None):
        if self._is_current_playback(window, generation):
            window.add_stream(stream_url, title, headers=headers, original_url=original_url, slot_index=slot_index, credit_url=credit_url)


class ThemedForm(ctk.CTkToplevel):
    def __init__(self, master, title, fields, on_submit):
        super().__init__(master)
        self.title(title)
        self.geometry(f"460x{max(270, 140 + len(fields) * 42)}")
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()
        self.on_submit = on_submit
        self.entries = {}
        ctk.CTkLabel(
            self, text=title,
            font=ctk.CTkFont(size=20, weight="bold")
        ).pack(anchor="w", padx=24, pady=(20, 12))
        for key, label, value in fields:
            row = ctk.CTkFrame(self, fg_color="transparent")
            row.pack(fill="x", padx=24, pady=5)
            ctk.CTkLabel(row, text=label, width=88, anchor="w").pack(side="left")
            entry = ctk.CTkEntry(row, placeholder_text="Optional — uses Link if blank" if key == "credit_url" else "")
            if value:
                entry.insert(0, value)
            entry.pack(side="left", fill="x", expand=True)
            self.entries[key] = entry
        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.pack(fill="x", padx=24, pady=16)
        ctk.CTkButton(
            actions, text="Cancel", fg_color="transparent", command=self.destroy
        ).pack(side="right", padx=(8, 0))
        ctk.CTkButton(actions, text="Save", command=self.submit).pack(side="right")

    def submit(self):
        values = {key: entry.get().strip() for key, entry in self.entries.items()}
        if all(value for key, value in values.items() if key != "credit_url"):
            self.grab_release()
            self.destroy()
            self.on_submit(values)


if __name__ == "__main__":
    multiprocessing.freeze_support()

    if platform.system() == "Linux":
        multiprocessing.set_start_method("spawn")

    app = MainWindow()
    app.mainloop()