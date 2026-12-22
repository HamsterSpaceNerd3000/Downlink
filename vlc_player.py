"""Downlink's native playback pane, VLC lifecycle, recovery and WebP capture.

No VLC imports or instance configuration are needed in Main.py.
"""
from __future__ import annotations

import platform
import queue
import threading
import time
import tkinter as tk
from urllib.parse import urlsplit

import customtkinter as ctk
import vlc

from app_support import debug_log
from streaming import resolve_stream
from stream_relay import StreamRelay, is_replay_url, needs_relay
from playback_controls import (
    TOOLS,
    FeedActions,
    build_toolbar,
    build_transport_bar,
)
from webp_capture import FrameHistory, capture_service


VLC_ARGS = (
    "--no-xlib",
    "--avcodec-hw=none",
    "--vout=direct3d11",
    "--network-caching=2500",
    "--live-caching=2500",
    "--no-video-title-show",
    "--no-osd",
    "--no-snapshot-preview",
)
_VLC_INSTANCE = None


def get_vlc_instance():
    """One shared, lazily initialized instance; each pane owns its media player."""
    global _VLC_INSTANCE
    if _VLC_INSTANCE is None:
        options = [arg for arg in VLC_ARGS if not arg.startswith("--vout=") or platform.system() == "Windows"]
        _VLC_INSTANCE = vlc.Instance(options)
        if not _VLC_INSTANCE:
            _VLC_INSTANCE = None
            raise RuntimeError("Failed to initialize libVLC.")
    return _VLC_INSTANCE


def release_vlc_instance():
    """Optional application shutdown hook. Call only AFTER all panes stop."""
    global _VLC_INSTANCE
    if _VLC_INSTANCE is not None:
        _VLC_INSTANCE.release()
        _VLC_INSTANCE = None


class StreamPane(ctk.CTkFrame):
    """A native VLC feed, with optional FFmpeg relay and hover-only controls.

    Compatible with PlayerWindow.add_stream's original constructor signature.
    All VLC and Tk operations occur on the UI thread; URL resolution is queued.
    """
    STALL_SECONDS = 25
    POLL_MS = 125

    def __init__(self, master, stream_url: str, title: str, headers=None, original_url: str = "", instance=None, box_number=None, credit_url=None, custom_controls=True):
        super().__init__(master, fg_color="#080808", corner_radius=0)
        self.box_number = box_number
        self.stream_title = title
        self.original_url = original_url or stream_url
        self.headers = dict(headers or {})
        self.current_stream_url = stream_url
        self.player = None
        self.instance = instance
        self._relay = None
        self._stopped = False
        self._paused = False
        self._ended = False
        self._recorded = False
        self._muted = True
        self._audio_volume = 80
        self.custom_controls = bool(custom_controls)
        self._volume_id = None
        self._audio_retry_until = 0.0
        self._last_audio_status = None
        self._dragging = False
        self._hovering = False
        self._seek_visible = False
        self._resolving = False
        self._retry_at = None
        self._attempts = 0
        self._results = queue.Queue()
        self._last_state = None
        self._last_position = None
        self._last_progress_at = time.monotonic()
        self._buffering_since = None
        self._next_watch = 0.0
        self._poll_id = None
        self._embed_id = None
        self._history = FrameHistory()
        self._feedback_jobs = {}
        self._actions = FeedActions(self, title, self.original_url, self._history, self._feedback, credit_url)

        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.video_frame = tk.Frame(self, bg="#000000", bd=0, highlightthickness=0)
        self.video_frame.grid(row=0, column=0, sticky="nsew", padx=2, pady=2)
        self.status_label = ctk.CTkLabel(self, text="Preparing playback…", fg_color="#121212", text_color="#a9aeb5", wraplength=230)
        self.status_label.grid(row=0, column=0, sticky="nsew", padx=2, pady=2)

        self.hover_toolbar, self._buttons = build_toolbar(
            self,
            {
                "link": self._actions.link,
                "play": self.toggle_play,
                "sound": self.toggle_mute,
                "quick": self._actions.quick,
                "webp": self._actions.webp,
                "refresh": self.refresh_stream,
            },
            custom_controls=self.custom_controls,
        )

        self.transport_bar = None
        self.volume_slider = None

        if self.custom_controls:
            (
                self.transport_bar,
                self.transport_buttons,
                self.volume_slider,
                self.volume_label,
            ) = build_transport_bar(
                self,
                {
                    "play": self.toggle_play,
                    "sound": self.toggle_mute,
                    "fullscreen": self.toggle_fullscreen,
                },
                self.set_volume,
            )

            self.play_pause_btn = self.transport_buttons["play"]
            self.mute_btn = self.transport_buttons["sound"]

        else:
            self.play_pause_btn = self._buttons["play"]
            self.mute_btn = self._buttons["sound"]

        self.time_slider = ctk.CTkSlider(self, from_=0, to=1000, height=14)
        self.time_slider.bind("<ButtonPress-1>", self._begin_seek)
        self.time_slider.bind("<ButtonRelease-1>", self._finish_seek)

        # Wait until this pane has an actual native window handle.
        self._embed_id = self.after(100, self._start)
        self._poll_id = self.after(self.POLL_MS, self._poll)

    def _show_status(self, text):
        self.status_label.configure(text=text)
        self.status_label.grid()
        self.video_frame.grid_remove()

    def refresh_stream(self):

        if self._stopped or self._resolving:
            return

        # Cancel any scheduled automatic reconnect.
        self._attempts = 0
        self._retry_at = None
        self._dragging = False

        if self.player is None:

            if self._embed_id is None:
                self._start()

            return

        self._feedback(
            "refresh",
            "Wait",
            2000,
        )

        try:

            # Stop the existing stream and its FFmpeg relay.
            self._close_relay()

            self.player.stop()

        except Exception as exc:

            debug_log(
                f"[{self.stream_title}] VLC_REFRESH_STOP_FAILED "
                f"type={type(exc).__name__}"
            )

        # Resolve the original URL and restart playback.
        self._request_reconnect()

    def _apply_audio_state(self):
        if self.player is None or self._stopped:
            return

        player = self.player

        try:
            if player.get_state() not in (
                vlc.State.Playing,
                vlc.State.Paused
            ):
                return

            descriptions = (
                player.audio_get_track_description() or []
            )

            track_ids = [
                track_id
                for track_id, _ in descriptions
                if track_id >= 0
            ]

            selected = player.audio_get_track()

            # Select an audio track if audio was disabled.
            if not self._muted and selected < 0 and track_ids:
                player.audio_set_track(track_ids[0])

            if self._muted:
                player.audio_set_mute(True)

                # Fallback if the audio output ignores mute.
                if (
                    player.audio_get_mute() != 1
                    and player.audio_get_track() >= 0
                ):
                    player.audio_set_volume(0)

            else:
                player.audio_set_mute(False)
                player.audio_set_volume(self._audio_volume)
                player.audio_set_mute(False)

            selected = player.audio_get_track()
            muted = player.audio_get_mute()
            volume = player.audio_get_volume()

            status = (
                self._muted,
                tuple(track_ids),
                selected,
                muted,
                volume
            )

            if status != self._last_audio_status:
                self._last_audio_status = status

                message = (
                    f"[{self.stream_title}] VLC_AUDIO "
                    f"requested_muted={self._muted} "
                    f"tracks={track_ids} "
                    f"selected={selected} "
                    f"muted={muted} "
                    f"volume={volume}"
                )

                print(message)
                debug_log(message)

            confirmed = selected >= 0 and (
                (muted == 1 or volume == 0)
                if self._muted
                else (muted == 0 and volume > 0)
            )

            if confirmed:
                self._audio_retry_until = 0.0

        except Exception as exc:
            status = ("error", type(exc).__name__)

            if status != self._last_audio_status:
                self._last_audio_status = status

                print(
                    f"[{self.stream_title}] "
                    f"VLC_AUDIO_ERROR {exc!r}"
                )

    def _show_video(self):
        self.status_label.grid_remove()
        self.video_frame.grid()
        self.video_frame.update_idletasks()

    def _start(self):
        self._embed_id = None
        if self._stopped:
            return
        try:
            self.instance = self.instance or get_vlc_instance()
            self.player = self.instance.media_player_new()
            if not self.player:
                raise RuntimeError("Could not create VLC media player.")
            self._show_video()
            handle = self.video_frame.winfo_id()
            if platform.system() == "Windows":
                self.player.set_hwnd(handle)
            elif platform.system() == "Darwin":
                self.player.set_nsobject(handle)
            else:
                self.player.set_xwindow(handle)
            self._set_media(self.current_stream_url, self.headers)
            self._play()
        except Exception as exc:
            self._close_relay()
            self._ended = True
            self.play_pause_btn.configure(text="Play")
            self._show_status(str(exc))
            debug_log(f"[{self.stream_title}] VLC_START_FAILED type={type(exc).__name__}")

    def _close_relay(self):
        relay, self._relay = self._relay, None
        if relay is not None:
            relay.close()
    
    def _set_media(self, stream_url, headers):
        self._close_relay()  # disconnect HTTP first, so VLC isn't waiting for relay data
        self.player.stop()
        self.current_stream_url = stream_url
        self.headers = dict(headers or {})
        playback_url = stream_url
        relay_headers = self.headers
        if needs_relay(self.original_url, stream_url):
            self._relay = StreamRelay(stream_url, relay_headers)
            playback_url = self._relay.url
            relay_headers = {}  # upstream auth belongs to FFmpeg, not localhost VLC
        self._recorded = is_replay_url(stream_url) or urlsplit(stream_url).path.lower().endswith((".mp4", ".mov", ".mkv", ".webm", ".avi"))
        media = self.instance.media_new(playback_url)
        if not media:
            raise RuntimeError("Could not create VLC media.")
        try:
            cache_ms = (
                6000
                if self._relay is not None and not self._relay.replay
                else 2500
            )

            media.add_option(f":network-caching={cache_ms}")
            media.add_option(f":live-caching={cache_ms}")
            media.add_option(":no-video-title-show")
            media.add_option(":avcodec-hw=none")
            if stream_url.lower().startswith("rtsp://"):
                media.add_option(":rtsp-tcp")
            normalized = {str(k).lower(): str(v) for k, v in relay_headers.items()}
            for key, option in (("user-agent", "http-user-agent"), ("referer", "http-referrer"), ("cookie", "http-cookie")):
                value = normalized.get(key)
                if value and "\n" not in value and "\r" not in value:
                    media.add_option(f":{option}={value}")
            self.player.set_media(media)
        finally:
            # set_media retains its own reference; release only the one we created.
            media.release()
        debug_log(f"[{self.stream_title}] VLC_MEDIA relay={self._relay is not None} replay={self._recorded} host={urlsplit(stream_url).hostname}")

    def _reset_watch(self):
        self._last_state = None
        self._last_position = None
        self._last_progress_at = time.monotonic()
        self._buffering_since = None

    def _play(self):
        self._show_video()

        self._ended = False
        self._paused = False

        self._reset_watch()

        self._last_audio_status = None
        self._audio_retry_until = time.monotonic() + 10.0

        self.player.audio_set_mute(self._muted)

        if self.player.play() == -1:
            raise RuntimeError("VLC could not start playback.")

        self.play_pause_btn.configure(text="Pause")

        self._update_audio_controls()

    def toggle_play(self):
        if self._stopped or self._resolving:
            return
        if self.player is None:
            self._start()
            return
        if self._ended or self.player.get_state() in (vlc.State.Ended, vlc.State.Error, vlc.State.Stopped, vlc.State.NothingSpecial):
            # Resolve again: an X replay URL may have expired since the first play.
            self._attempts = 0
            self._retry_at = None
            self._request_reconnect()
        elif self._paused:
            self._paused = False
            self._reset_watch()
            self.player.set_pause(0)
            self.play_pause_btn.configure(text="Pause")
        elif self.player.can_pause():
            self._paused = True
            self.player.set_pause(1)
            self.play_pause_btn.configure(text="Play")
        else:
            self._close_relay()
            self.player.stop()
            self._ended = True
            self.play_pause_btn.configure(text="Play")
            self._show_status("Stopped. Hover and select Play to restart.")

    def toggle_mute(self):
        self._muted = not self._muted

        self._update_audio_controls()

        self._audio_retry_until = time.monotonic() + 10.0
        self._apply_audio_state()


    def _update_audio_controls(self):
        self.mute_btn.configure(
            text="Unmute" if self._muted else "Mute"
        )

        if self.volume_slider is not None:
            value = 0 if self._muted else self._audio_volume

            self.volume_slider.set(value)
            self.volume_label.configure(text=f"{value}%")


    def set_volume(self, value):
        value = max(0, min(100, round(float(value))))

        self._muted = value == 0

        if value > 0:
            self._audio_volume = value

        self._update_audio_controls()

        self._audio_retry_until = time.monotonic() + 10.0

        if self._volume_id is None:
            self._volume_id = self.after(
                60,
                self._flush_volume,
            )


    def _flush_volume(self):
        self._volume_id = None
        self._apply_audio_state()


    def toggle_fullscreen(self):
        window = self.winfo_toplevel()

        active = (
            getattr(window, "_fullscreen_browser", None) is self
        )

        window.set_pane_fullscreen(self, not active)

        self.transport_buttons["fullscreen"].configure(
            text="Full" if active else "Grid"
        )

    def _begin_seek(self, _event):
        self._dragging = True

    def _finish_seek(self, _event):
        self._dragging = False
        if self._can_seek():
            self.player.set_time(int(self.time_slider.get() / 1000 * self.player.get_length()))
            self._reset_watch()

    def _can_seek(self):
        return bool(self.player is not None and self._relay is None and self.player.is_seekable() and self.player.get_length() > 0)

    def _update_hover(self):
        x, y = self.winfo_pointerxy()

        hovering = bool(
            self.winfo_ismapped()
            and self.winfo_rootx()
            <= x
            < self.winfo_rootx() + self.winfo_width()
            and self.winfo_rooty()
            <= y
            < self.winfo_rooty() + self.winfo_height()
        )

        if hovering != self._hovering:
            self._hovering = hovering

            if hovering:
                self.hover_toolbar.grid(
                    row=0,
                    column=1,
                    sticky="ns",
                    padx=(0, 2),
                    pady=2,
                )

                if self.transport_bar is not None:
                    self.transport_bar.grid(
                        row=1,
                        column=0,
                        columnspan=2,
                        sticky="ew",
                        padx=2,
                        pady=(0, 2),
                    )

            else:
                self.hover_toolbar.grid_remove()

                if self.transport_bar is not None:
                    self.transport_bar.grid_remove()

        if self.transport_bar is not None:
            active = (
                getattr(
                    self.winfo_toplevel(),
                    "_fullscreen_browser",
                    None,
                ) is self
            )

            self.transport_buttons["fullscreen"].configure(
                text="Grid" if active else "Full"
            )

        seek_visible = hovering and self._can_seek()

        if seek_visible != self._seek_visible:
            self._seek_visible = seek_visible

            if seek_visible:
                self.time_slider.grid(
                    row=2 if self.custom_controls else 1,
                    column=0,
                    sticky="ew",
                    padx=8,
                    pady=(0, 4),
                )
            else:
                self.time_slider.grid_remove()

        if seek_visible and not self._dragging:
            self.time_slider.set(
                max(
                    0,
                    min(
                        1000,
                        self.player.get_time()
                        / self.player.get_length()
                        * 1000,
                    ),
                )
            )

    def _poll(self):
        self._poll_id = None
        if self._stopped:
            return
        try:
            now = time.monotonic()
            self._handle_results(now)
            if self._retry_at is not None and now >= self._retry_at:
                self._retry_at = None
                self._request_reconnect()
            self._update_hover()
            if self.player is not None and not self._paused and not self._ended and not self._resolving and self._retry_at is None:
                if now >= self._next_watch:
                    self._next_watch = now + 0.5
                    self._watch(now)
            if (self.player is not None and not self._paused and not self._ended
                    and not self._resolving and self._retry_at is None
                    and self.video_frame.winfo_ismapped()
                    and self.player.get_state() == vlc.State.Playing and self.player.has_vout()):
                capture_service.submit(self._history, self.video_frame.winfo_id())
            else:
                capture_service.suspend(self._history)
        except Exception as exc:
            debug_log(f"[{self.stream_title}] VLC_POLL_FAILED type={type(exc).__name__}")
        finally:
            if not self._stopped and self.winfo_exists():
                self._poll_id = self.after(self.POLL_MS, self._poll)

    def _watch(self, now):
        state = self.player.get_state()
        position = self.player.get_time()
        if state != self._last_state:
            debug_log(f"[{self.stream_title}] VLC_STATE={state}")
            self._last_state = state
            if state == vlc.State.Playing:
                self._audio_retry_until = now + 10.0

                self.play_pause_btn.configure(
                    text="Pause" if self.player.can_pause() else "Stop"
                )
        if state == vlc.State.Ended:
            if self._recorded and (self._relay is None or self._relay.completed):
                self._ended = True
                self.play_pause_btn.configure(text="Replay")
                self._show_status("Playback ended. Hover and select Replay.")
                self._close_relay()
                return
            self._schedule_reconnect("ENDED")
            return
        if state == vlc.State.Error:
            self._schedule_reconnect("ERROR")
            return
        if state in (vlc.State.Opening, vlc.State.Buffering, vlc.State.NothingSpecial, vlc.State.Stopped):
            if self._buffering_since is None:
                self._buffering_since = now
            elif now - self._buffering_since > self.STALL_SECONDS:
                self._schedule_reconnect("BUFFER_TIMEOUT")
            return
        self._buffering_since = None
        if state == vlc.State.Playing:
            if now < self._audio_retry_until:
                self._apply_audio_state()

            if self._last_position is None or position != self._last_position:
                self._last_progress_at = now
                if self._last_position is not None and position > self._last_position:
                    self._attempts = 0
            elif position >= 0 and not self.current_stream_url.lower().startswith("rtsp://") and now - self._last_progress_at > self.STALL_SECONDS:
                self._schedule_reconnect("POSITION_TIMEOUT")
            self._last_position = position

    def _schedule_reconnect(self, reason):
        if self._stopped or self._resolving or self._retry_at is not None:
            return
        self._attempts += 1
        delay = min(30, 2 ** min(self._attempts, 5))
        self._retry_at = time.monotonic() + delay
        self._close_relay()
        self.player.stop()
        self._show_status(f"Reconnecting in {delay}s…")
        debug_log(f"[{self.stream_title}] VLC_RECONNECT reason={reason} attempt={self._attempts}")

    def _request_reconnect(self):
        if self._stopped or self._resolving:
            return
        self._resolving = True
        self._ended = False
        self._paused = False
        self._show_status("Reconnecting…")
        source = self.original_url
        results = self._results

        def resolve():
            try:
                url, _, headers = resolve_stream(source)
                results.put((url, headers, None))
            except Exception as exc:
                results.put((None, None, type(exc).__name__))

        threading.Thread(target=resolve, daemon=True).start()

    def _handle_results(self, _now):
        try:
            url, headers, error = self._results.get_nowait()
        except queue.Empty:
            return
        self._resolving = False
        if error is not None:
            self._schedule_reconnect(error)
            return
        try:
            self._set_media(url, headers)
            self._play()
        except Exception as exc:
            self._schedule_reconnect(type(exc).__name__)

    def _feedback(self, key, text, milliseconds):
        if self._stopped:
            return
        button = self._buttons[key]
        previous = self._feedback_jobs.pop(key, None)
        if previous:
            self.after_cancel(previous)
        button.configure(text=text)
        if milliseconds:
            original = next(label for tool, label, _ in TOOLS if tool == key)
            def reset():
                self._feedback_jobs.pop(key, None)
                if not self._stopped:
                    button.configure(text=original)
            self._feedback_jobs[key] = self.after(milliseconds, reset)

    def stop(self):
        self.destroy()

    def destroy(self):
        """Idempotent: closing, refreshing or destroying the Hub cleans up the feed."""
        if self._stopped:
            return
        self._stopped = True
        self._actions.close()
        capture_service.remove(self._history)
        for callback in self._feedback_jobs.values():
            try:
                self.after_cancel(callback)
            except tk.TclError:
                pass
        self._feedback_jobs.clear()
        for name in ("_embed_id", "_poll_id", "_volume_id"):
            callback = getattr(self, name, None)
            if callback is not None:
                try:
                    self.after_cancel(callback)
                except tk.TclError:
                    pass
                setattr(self, name, None)
        try:
            self._close_relay()
        finally:
            try:
                if self.player is not None:
                    self.player.stop()
                    self.player.release()
                    self.player = None
            finally:
                super().destroy()
