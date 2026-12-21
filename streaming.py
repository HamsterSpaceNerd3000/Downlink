"""Stream URL classification and resolution."""

import os
import re
from urllib.parse import urlparse

from app_support import YOUTUBE_COOKIES_FILE, debug_log

import yt_dlp

DIRECT_EXTENSIONS = {
    ".mp4",
    ".mkv",
    ".mov",
    ".avi",
    ".webm",
    ".mp3",
    ".wav",
    ".flac",
    ".m4a",
    ".ogg",
    ".m3u8",
}


def redact_url(url: str) -> str:
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return "<direct-url>"
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


def is_direct_stream_url(url: str) -> bool:
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    return scheme in {"rtsp", "rtp", "udp"} or looks_like_direct_media(url)


def looks_like_direct_media(url: str) -> bool:
    path = urlparse(url).path.lower()
    return any(path.endswith(ext) for ext in DIRECT_EXTENSIONS)


def youtube_video_id(url: str) -> str | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower().split(":", 1)[0]
    if host == "youtu.be":
        return parsed.path.strip("/").split("/")[0] or None
    if host.endswith("youtube.com"):
        if parsed.path == "/watch":
            return (
                parsed.query.split("v=", 1)[1].split("&", 1)[0]
                if "v=" in parsed.query
                else None
            )
        match = re.match(r"^/(?:live|embed|shorts)/([^/?]+)", parsed.path)
        return match.group(1) if match else None
    return None


def is_youtube_url(url: str) -> bool:
    return youtube_video_id(url) is not None


def resolve_stream(url: str):
    debug_log(
        f"RESOLVE starting original={redact_url(url)}"
    )

    if is_direct_stream_url(url):
        return url, None, {}

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "live_from_start": False,
        "socket_timeout": 20,
        "retries": 5,
        "fragment_retries": 5,
    }

    if (
        is_youtube_url(url)
        and os.path.isfile(YOUTUBE_COOKIES_FILE)
    ):
        ydl_opts["cookiefile"] = YOUTUBE_COOKIES_FILE

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(
                url,
                download=False
            )

            if not info:
                raise RuntimeError(
                    "Could not extract stream metadata."
                )

            if "entries" in info:
                info = next(
                    (
                        entry for entry in info["entries"]
                        if entry
                    ),
                    None
                )

            if not info:
                raise RuntimeError(
                    "No playable video found."
                )

            live_status = info.get("live_status")

            is_live = (
                info.get("is_live", False)
                or live_status == "is_live"
            )

            formats = info.get("formats") or [info]

            debug_log(
                f"RESOLVE live={is_live} "
                f"status={live_status} "
                f"formats={len(formats)}"
            )

            playable = []

            for fmt in formats:
                if not fmt.get("url"):
                    continue

                if fmt.get("has_drm"):
                    continue

                if fmt.get("vcodec") in (None, "none"):
                    continue

                if fmt.get("acodec") in (None, "none"):
                    continue

                playable.append(fmt)

            if not playable:
                raise RuntimeError(
                    "No combined video/audio format found."
                )

            def quality(fmt):
                return (
                    fmt.get("height") or 0,
                    fmt.get("fps") or 0,
                    fmt.get("tbr") or 0
                )

            def is_hls(fmt):
                return fmt.get(
                    "protocol", ""
                ).startswith("m3u8")

            def is_mp4(fmt):
                return (
                    fmt.get("protocol") in ("http", "https")
                    and fmt.get("ext") == "mp4"
                )

            if is_live:
                preferred = [
                    fmt for fmt in playable
                    if is_hls(fmt)
                ]
            else:
                preferred = [
                    fmt for fmt in playable
                    if is_mp4(fmt)
                ]

            candidates = preferred or playable

            capped = [
                fmt for fmt in candidates
                if (fmt.get("height") or 0) <= 1080
            ]

            selected = max(
                capped or candidates,
                key=quality
            )

            stream_url = selected["url"]

            headers = {
                **(info.get("http_headers") or {}),
                **(selected.get("http_headers") or {})
            }

            thumbnail = info.get("thumbnail")

            debug_log(
                f"RESOLVE selected "
                f"format={selected.get('format_id')} "
                f"protocol={selected.get('protocol')} "
                f"resolution={selected.get('height')} "
                f"vcodec={selected.get('vcodec')} "
                f"acodec={selected.get('acodec')} "
                f"url={redact_url(stream_url)}"
            )

            return stream_url, thumbnail, headers

    except Exception as exc:
        debug_log(
            f"RESOLVE failed for "
            f"{redact_url(url)}: {exc}"
        )

        raise RuntimeError(
            f"Could not extract a playable "
            f"stream from that link: {exc}"
        ) from exc