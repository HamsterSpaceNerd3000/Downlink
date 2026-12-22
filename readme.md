# Downlink

Downlink is a desktop multistream monitoring application designed for watching, organizing, and capturing multiple live feeds simultaneously.

Originally designed for spaceflight and launch coverage, Downlink provides a unified interface for monitoring streams from different platforms without needing multiple browser tabs or media player windows.

## Features

### Feed Management
- Create and organize a library of streaming feeds.
- Customize feed names, thumbnails, and source credit links.
- Drag and drop feeds into configurable playback layouts.
- Save playback presets for reuse.
- Import and export feed configurations.

### Playback
- Multiple independent playback windows.
- Configurable multistream grid layouts.
- Embedded YouTube playback.
- Native VLC playback for supported non-YouTube streams.
- Support for X broadcasts, HLS streams, and direct media URLs.
- Individual feed fullscreen and identification.
- Manual feed refresh and automatic VLC reconnection.

### Playback Controls
- Unified, hover-based playback interface.
- Individual play, pause, mute, and volume controls.
- Playback timeline and seeking for supported feeds.
- YouTube live status and playback delay estimation.
- Ability to return to the live broadcast.
- Optional native or custom playback controls.

### WebP Capture
- Rolling video capture history for individual feeds.
- Quick export of up to 30 seconds of available footage.
- Configurable animated WebP exports.
- Adjustable duration, resolution, quality, and playback speed.
- Separate capture history for each feed.

### Source Credits
- Quickly copy formatted source credits to the clipboard.
- Custom credit URLs independent of the playback source.
- Consistent credit formatting across supported streaming platforms.

## Supported Sources

| Source | Playback Method |
| --- | --- |
| YouTube videos | Embedded WebView |
| YouTube livestreams | Embedded WebView |
| X broadcasts and replays | VLC / FFmpeg |
| HLS streams | VLC / FFmpeg |
| Direct media URLs | VLC |
| RTSP streams | VLC |

Source availability depends on the provider, stream permissions, and supported media formats.

## Installation

### Requirements

- Windows
- Python with Tkinter
- VLC Media Player
- Microsoft Edge WebView2 Runtime
- FFmpeg for streams requiring a relay

The VLC installation should match your Python architecture.

### Running from Source

Clone or download the repository and open a terminal in the Downlink directory.

Install the Python dependencies:

```bash
python -m pip install customtkinter python-vlc pywebview yt-dlp Pillow
```

Launch Downlink:

```bash
python Main.py
```

### FFmpeg Setup

FFmpeg is used to improve compatibility with certain HLS streams, including X broadcasts.

Downlink searches for FFmpeg in the following locations:

- The application directory.
- The `extra/` directory.
- The `bin/` directory.
- The system PATH.

A custom executable location can also be configured using an environment variable:

```cmd
setx DOWNLINK_FFMPEG "C:\Path\To\ffmpeg.exe"
```

Restart Downlink and its launching terminal after changing the environment variable.

## Getting Started

1. Launch Downlink.
2. Select **+ Feed** to add a streaming source.
3. Enter a name and URL for the feed.
4. Select **+ Playback** to create a playback output.
5. Drag the desired feeds into the output's available slots.
6. Select **Open** to launch the playback window.
7. Hover over a feed to access its playback and capture controls.

Multiple playback outputs can be opened simultaneously.

## Feed Controls

| Control | Function |
| --- | --- |
| Link | Copy the formatted source credit |
| Play / Pause | Control playback |
| Mute / Unmute | Control feed audio |
| Volume | Adjust individual feed volume |
| Timeline | Seek through supported videos and livestreams |
| -10s / +10s | Skip backward or forward |
| Go Live / Rejoin | Reload a YouTube feed at its default playback position |
| Refresh | Reconnect an individual feed |
| Full / Grid | Toggle feed fullscreen |
| Quick | Export a quick animated WebP |
| WebP | Configure and export an animated WebP |

## YouTube Live Monitoring

Downlink monitors YouTube playback progress to detect buffering, stalls, and accumulated playback delay.

Verified broadcast status can optionally be enabled using the YouTube Data API v3.

To configure an API key:

```cmd
setx DOWNLINK_YOUTUBE_API_KEY "YOUR_API_KEY"
```

Restart Downlink after setting the environment variable.

An API key is not required for normal YouTube playback.

Live latency measurements are estimates. Seeking through active livestreams requires DVR support from the broadcaster.

## WebP Capture

Downlink maintains a rolling capture history of visible video feeds, allowing users to export footage without starting a recording in advance.

Export options include:

- Duration of up to 60 seconds, depending on available history.
- Normal or accelerated playback speed.
- Configurable output resolution.
- Adjustable image quality.

Animated WebP files are saved to the user's Downloads directory by default.

WebP capture records the displayed video and does not include audio. Keep the desired feed visible and unobstructed while capturing.

## Application Data

Downlink stores user-specific application data in:

```text
Documents/Downlink/
```

This includes:

- Feed and playback configurations.
- Playback preferences.
- YouTube session information.
- Browser profiles.
- Debug logs.

Application data is stored separately from the source code so that updating the application does not normally overwrite the user's configurations.

## Project Structure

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

| Module | Responsibility |
| --- | --- |
| `Main.py` | Main interface, feed management, and playback layouts |
| `app_support.py` | Application paths, initialization, and logging |
| `streaming.py` | Source identification and stream resolution |
| `stream_relay.py` | FFmpeg stream relay and compatibility handling |
| `vlc_player.py` | Native VLC playback and reconnection |
| `youtube_player.py` | Embedded YouTube playback |
| `youtube_live.py` | Live status and playback delay monitoring |
| `youtube_seek.py` | YouTube timeline and seeking |
| `playback_controls.py` | Shared player controls and credit actions |
| `playback_settings.py` | Persistent playback preferences |
| `webp_capture.py` | Rolling frame capture and animated WebP export |

## Building

Downlink can be packaged as a Windows executable using PyInstaller.

The generated `build/` and `dist/` directories are excluded from version control.

Use the project's existing PyInstaller configuration when building releases, ensuring that the required assets and runtime dependencies are included.

## Technologies

- Python
- CustomTkinter
- VLC / LibVLC
- pywebview
- Microsoft Edge WebView2
- YouTube IFrame Player API
- yt-dlp
- FFmpeg
- Pillow

## Troubleshooting

If a stream stops playing, hover over the feed and select **Refresh**.

For persistent playback problems:

- Verify VLC and FFmpeg are installed.
- Check that the source stream is accessible.
- Ensure WebView2 is installed for YouTube playback.
- Update yt-dlp if stream resolution fails.
- Consult the debug log located at
  `Documents/Downlink/downlink_log.log`.

Some livestreams may not support pausing, seeking, or replaying.

## Disclaimer

Downlink is an independent application and is not affiliated with YouTube, Google, X, SpaceX, or any streaming provider.

All streamed content remains the property of its respective owners. Users are responsible for complying with applicable platform terms and obtaining any necessary permissions before capturing or redistributing footage.