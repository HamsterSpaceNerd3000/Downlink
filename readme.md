# Downlink

[![Latest Release](https://img.shields.io/github/v/release/HamsterSpaceNerd3000/Downlink?label=Latest%20Version&color=2ea44f&logo=github)](https://github.com/HamsterSpaceNerd3000/Downlink/releases/latest)
[![Platform](https://img.shields.io/badge/Platform-Windows-0078D4)](https://github.com/HamsterSpaceNerd3000/Downlink/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/HamsterSpaceNerd3000/Downlink/total?color=blue)](https://github.com/HamsterSpaceNerd3000/Downlink/releases)

**All your live feeds. One place.**

Downlink is a Windows desktop multistream monitoring application designed for watching, organizing, and capturing multiple live feeds simultaneously.

Originally designed for spaceflight and launch coverage, Downlink brings streams from different platforms together into a single, customizable workspace without the need for multiple browser tabs or media players.

## Features

- Organize and manage a library of streaming feeds.
- Create customizable multistream playback layouts.
- Open multiple playback windows simultaneously.
- Watch YouTube, X, and other supported streams together.
- Independently control playback, audio, and volume.
- Fullscreen individual feeds.
- Refresh individual streams without restarting the entire playback window.
- Monitor YouTube playback status and estimated delay.
- Capture and export animated WebP clips.
- Quickly copy formatted source credits.
- Save, import, and export playback configurations.

## Installation

### Download Downlink

[Download the latest version](https://github.com/HamsterSpaceNerd3000/Downlink/releases/latest/download/DownlinkSetup.exe)

Run the installer and follow the installation instructions.

Downlink automatically checks for updates on startup and
notifies you when a new version is available.

Downlink is distributed as a standalone Windows application. **Installing Python is not required.**

Keep any accompanying files and folders together with the executable.

### System Requirements

- Windows 10 or Windows 11.
- VLC Media Player or the required LibVLC runtime.
- FFmpeg is required to run non-YouTube streams.
- An active internet connection.

## Getting Started

### Adding Feeds

1. Launch Downlink.
2. Select **+ Feed**.
3. Enter a name and stream URL.
4. Optionally configure a custom source credit link.
5. Save the feed to your library.

### Creating a Playback

1. Select **+ Playback**.
2. Configure the desired playback layout.
3. Drag feeds from your library into the available slots.
4. Select **Open** to launch the playback window.

Multiple playback windows can be opened simultaneously, allowing you to organize feeds across multiple monitors.

Your feed library and playback configurations are automatically saved between sessions.

## Supported Sources

| Source | Supported |
| --- | :---: |
| YouTube livestreams | Yes |
| YouTube videos | Yes |
| X livestreams | Yes |
| X broadcast replays | Yes |
| HLS streams | Yes |
| Direct media URLs | Yes |
| RTSP streams | Yes |

Playback availability depends on the source, stream permissions, and supported media formats.

## Playback Controls

Hover over a feed to reveal its playback controls.

| Control | Description |
| --- | --- |
| Link | Copy a formatted source credit |
| Play / Pause | Pause or resume playback |
| Mute / Unmute | Toggle feed audio |
| Volume | Adjust individual feed volume |
| Timeline | Seek through supported videos and streams |
| -10s / +10s | Skip backward or forward |
| Go Live / Rejoin | Reload a YouTube feed at its default playback position |
| Refresh | Reconnect an individual feed |
| Full / Grid | Toggle individual feed fullscreen |
| Quick | Quickly export an animated WebP |
| WebP | Configure and export an animated WebP |

Downlink's custom playback controls can be enabled or disabled in **Settings**.

## Animated WebP Capture

Downlink maintains a rolling capture history for visible feeds, allowing you to capture moments after they happen without starting a recording in advance.

### Quick Capture

Select **Quick** to export up to 30 seconds of available footage.

### Custom Capture

Select **WebP** to configure:

- Capture duration.
- Output resolution.
- Playback speed.
- Image quality.

Up to 60 seconds of available video history can be exported.

Animated WebP files are saved to your **Downloads** folder by default.

WebP capture records displayed video and does not include audio. Keep the desired feed visible and unobstructed while capturing.

## Source Credits

Downlink includes an integrated source credit system.

Selecting **Link** on a feed copies a formatted credit to your clipboard:

```text
[ Credit: [Source Name](https://example.com) ]
```

A custom credit URL can be configured independently of the stream URL.

This allows footage and screenshots to be credited to the original provider rather than a temporary playback URL.

## YouTube Live Monitoring

Downlink monitors playback progress to detect buffering, stalled playback, and accumulated stream delay.

| Status | Description |
| --- | --- |
| LIVE EDGE | Estimated to be near the available live edge |
| LIVE | Confirmed active broadcast |
| BEHIND | Estimated playback delay |
| BUFFERING | Waiting for video data |
| STALLED | Playback is no longer advancing |
| PAUSED | Playback is paused |
| PLAYING | Playback is progressing normally |
| REPLAY | A previously live broadcast has ended |

Verified live broadcast detection can optionally be enabled using a YouTube Data API v3 key.

Live delay measurements are estimates, and seeking through livestreams depends on the broadcaster's DVR configuration.

## Settings

Downlink includes configurable playback preferences accessible through the **Settings** button.

Settings are saved automatically and retained between sessions.

Changes to the playback control interface take effect when opening or reopening a playback window.

## Troubleshooting

### A feed has stopped playing

Hover over the affected feed and select **Refresh**.

This reconnects the individual feed without interrupting your other streams.

### YouTube playback is unavailable

Ensure that the Microsoft Edge WebView2 Runtime is installed.

### X streams or other non-YouTube sources do not play

Ensure VLC and FFmpeg are available to Downlink.

### A WebP capture is empty or incomplete

Ensure the feed is visible and unobstructed, and allow several seconds of footage to accumulate before attempting another capture.

### Additional assistance

Application logs can be found at:

```text
Documents/Downlink/downlink_log.log
```

When reporting an issue, please include the application version, a description of the problem, and any relevant log messages.

Do not share authentication cookies, API keys, or private stream URLs.

## Application Data

Downlink stores user-specific data in:

```text
Documents/Downlink/
```

This directory contains your saved feeds, playback configurations, settings, browser profiles, and logs.

Keeping this directory when updating Downlink allows your existing configurations to be retained.

## Development

Downlink is written in Python and uses CustomTkinter for its desktop interface.

### Technologies

- Python
- CustomTkinter
- LibVLC
- pywebview
- Microsoft Edge WebView2
- YouTube IFrame Player API
- yt-dlp
- FFmpeg
- Pillow
- PyInstaller

### Running from Source

For development purposes, install the required Python dependencies:

```bash
python -m pip install customtkinter python-vlc pywebview yt-dlp Pillow
```

Run the application:

```bash
python Main.py
```

### Project Structure

```text
Downlink/
├── Main.py
├── app_support.py
├── streaming.py
├── stream_relay.py
├── vlc_player.py
├── youtube_player.py
├── youtube_live.py
├── youtube_seek.py
├── playback_controls.py
├── playback_settings.py
├── webp_capture.py
├── extra/
├── .gitignore
└── README.md
```

### Building the Executable

Downlink is packaged as a Windows executable using PyInstaller.

Generated build files and compiled distributions are excluded from the source repository.

## Disclaimer

Downlink is an independent application and is not affiliated with YouTube, Google, X, VLC, or any other streaming provider.

All streamed content remains the property of its respective owners. Users are responsible for complying with applicable platform terms and obtaining any necessary permissions before capturing or redistributing footage.