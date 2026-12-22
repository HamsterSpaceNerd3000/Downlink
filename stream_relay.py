"""Per-feed HTTP relay for X/Periscope HLS, using FFmpeg stream copy.

The local server owns its port for its entire lifetime. FFmpeg is started only
when the player connects, and is stopped when that connection or relay closes.
"""
from __future__ import annotations

import http.server
import os
import secrets
import shutil
import socket
import subprocess
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from app_support import debug_log


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _under(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def is_replay_url(stream_url: str) -> bool:
    parsed = urlsplit(stream_url)

    stream_types = {
        value.lower()
        for value in parse_qs(parsed.query).get("type", [])
    }

    # Explicit stream type overrides the CDN path.
    if "live" in stream_types:
        return False

    if "replay" in stream_types:
        return True

    path = parsed.path.lower()

    if "dynamic_lowlatency" in path:
        return False

    return "periscope-replays" in path


def needs_relay(original_url: str, stream_url: str) -> bool:
    """Only route X/Periscope HLS through FFmpeg; leave direct MP4/RTSP alone."""
    parsed = urlsplit(stream_url)
    if parsed.scheme.lower() not in {"http", "https"}:
        return False
    if not parsed.path.lower().endswith(".m3u8"):
        return False
    return (
        any(_under(_host(original_url), domain) for domain in ("x.com", "twitter.com", "pscp.tv", "periscope.tv"))
        or _under(_host(stream_url), "pscp.tv")
        or _under(_host(stream_url), "video.twimg.com")
    )


def find_ffmpeg() -> str:
    override = os.environ.get("DOWNLINK_FFMPEG")
    if override:
        executable = shutil.which(override)
        if executable:
            return executable
        raise FileNotFoundError("DOWNLINK_FFMPEG does not point to an FFmpeg executable.")
    root = Path(__file__).resolve().parent
    for candidate in (root / "ffmpeg.exe", root / "extra" / "ffmpeg.exe", root / "bin" / "ffmpeg.exe"):
        if candidate.is_file():
            return str(candidate)
    executable = shutil.which("ffmpeg")
    if executable:
        return executable
    raise FileNotFoundError("FFmpeg is required for X HLS. Install FFmpeg or set DOWNLINK_FFMPEG to ffmpeg.exe.")


def build_command(executable: str, stream_url: str, headers: dict, replay: bool) -> list[str]:
    if urlsplit(stream_url).scheme.lower() not in {"http", "https"}:
        raise ValueError("The HLS relay accepts HTTP(S) sources only.")
    cmd = [executable, "-hide_banner", "-loglevel", "warning", "-nostdin", "-rw_timeout", "15000000"]
    if replay:
        cmd += [
            "-re",
            "-live_start_index", "0"
        ]

    else:
        low_latency = (
            "lowlatency" in urlsplit(stream_url).path.lower()
        )

        cmd += [
            "-live_start_index", "-5" if low_latency else "-3",
            "-reconnect", "1",
            "-reconnect_streamed", "1",
            "-reconnect_on_network_error", "1",
            "-reconnect_on_http_error", "429,500,502,503,504",
            "-reconnect_delay_max", "3",
        ]
    # Forward extraction headers, but let FFmpeg manage connection-specific fields.
    blocked = {"host", "connection", "content-length", "transfer-encoding", "range", "accept-encoding", "proxy-authorization", "keep-alive", "te", "trailer", "upgrade"}
    lines = []
    for key, value in (headers or {}).items():
        key, value = str(key), str(value)
        if key.lower() in blocked or not key or any(c in key for c in "\r\n:") or any(c in value for c in "\r\n"):
            continue
        lines.append(f"{key}: {value}\r\n")
    if lines:
        cmd += ["-headers", "".join(lines)]
    cmd += [
        "-i", stream_url,
        "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
        "-avoid_negative_ts", "make_zero", "-muxdelay", "0", "-muxpreload", "0",
        "-f", "mpegts", "pipe:1",
    ]
    return cmd


def _stop_process(process: subprocess.Popen | None) -> None:
    if process is None:
        return
    try:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=2)
    except (OSError, ProcessLookupError):
        pass


def _disconnect(connection: socket.socket | None) -> None:
    if connection is not None:
        try:
            connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class StreamRelay:
    """Single-consumer relay. A new GET starts a fresh FFmpeg input session."""

    def __init__(self, stream_url: str, headers=None, *, replay=None, executable=None):
        self.replay = is_replay_url(stream_url) if replay is None else bool(replay)
        self._command = build_command(executable or find_ffmpeg(), stream_url, headers or {}, self.replay)
        self._lock = threading.Lock()
        self._closed = False
        self._process = None
        self._connection = None
        self._completed = False
        self._path = f"/{secrets.token_urlsafe(18)}/stream.ts"
        relay = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _headers(self):
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Accept-Ranges", "none")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True

            def do_HEAD(self):
                if self.path != relay._path:
                    self.send_error(404)
                    return
                self._headers()

            def do_GET(self):
                if self.path != relay._path:
                    self.send_error(404)
                    return
                try:
                    process = relay._begin(self.connection)
                except (OSError, RuntimeError):
                    self.send_error(503, "Relay unavailable")
                    return
                sent = False
                complete = False
                try:
                    # Pausing VLC can exert backpressure. Closing the relay shuts
                    # down this socket explicitly, so no write timeout is needed.
                    self.connection.settimeout(None)
                    self._headers()
                    while True:
                        # read1 returns available bytes without waiting to fill the buffer.
                        data = process.stdout.read1(188 * 256)
                        if not data:
                            break
                        self.wfile.write(data)
                        sent = True
                    complete = sent and process.wait(timeout=2) == 0
                except (OSError, subprocess.TimeoutExpired):
                    pass
                finally:
                    relay._finish(process, complete)
                    process.stdout.close()

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._server.block_on_close = False
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}{self._path}"
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self._thread.start()
        debug_log(f"RELAY listening port={self._server.server_address[1]} replay={self.replay}")

    @property
    def completed(self) -> bool:
        with self._lock:
            return self._completed

    def _begin(self, connection):
        with self._lock:
            if self._closed:
                raise RuntimeError("Relay closed")
            # VLC may reconnect after a probe. Only the latest client owns FFmpeg.
            _disconnect(self._connection)
            _stop_process(self._process)
            self._process = None
            self._connection = None
            self._completed = False
            process = subprocess.Popen(
                self._command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._process = process
            self._connection = connection
            debug_log(f"RELAY started pid={process.pid}")
            return process

    def _finish(self, process, complete):
        _stop_process(process)
        with self._lock:
            if self._process is process:
                self._completed = complete
                self._process = None
                self._connection = None
        debug_log(f"RELAY exited pid={process.pid} code={process.returncode} complete={complete}")

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            process, connection = self._process, self._connection
            self._process = self._connection = None
        _disconnect(connection)
        _stop_process(process)
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=1)
        debug_log("RELAY closed")

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
