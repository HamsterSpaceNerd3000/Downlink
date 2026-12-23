"""YouTube broadcast metadata and playback-delay monitoring."""

import json
import os
import threading

from urllib.parse import urlencode
from urllib.request import Request, urlopen


class LiveStatusMonitor:
    def __init__(self, feeds):
        self._key = os.getenv(
            "DOWNLINK_YOUTUBE_API_KEY", ""
        ).strip()

        self._ids = list(dict.fromkeys(
            feed["video_id"]
            for feed in feeds
            if feed.get("video_id")
        ))

        self._status = {}
        self._stop = threading.Event()
        self._changed = threading.Event()
        self._lock = threading.Lock()

        if self._key:
            threading.Thread(
                target=self._run,
                daemon=True
            ).start()

    def set_feeds(self, feeds):
        ids = list(dict.fromkeys(
            feed["video_id"]
            for feed in feeds
            if feed.get("video_id")
        ))

        with self._lock:
            if ids == self._ids:
                return

            self._ids = ids

            self._status = {
                video_id: state
                for video_id, state in self._status.items()
                if video_id in ids
            }

            self._changed.set()

    def _run(self):
        while not self._stop.is_set():

            with self._lock:
                self._changed.clear()
                current_ids = list(self._ids)

            result = {}

            try:
                for i in range(0, len(current_ids), 50):

                    ids = current_ids[i:i + 50]

                    query = urlencode({
                        "part": "snippet,liveStreamingDetails",
                        "id": ",".join(ids),
                        "fields": (
                            "items(id,snippet/liveBroadcastContent,"
                            "liveStreamingDetails/actualEndTime)"
                        ),
                        "key": self._key
                    })

                    req = Request(
                        "https://www.googleapis.com/youtube/v3/videos?"
                        + query,
                        headers={
                            "Accept": "application/json"
                        }
                    )

                    with urlopen(req, timeout=10) as response:
                        data = json.load(response)

                    for video in data.get("items", []):

                        state = video.get(
                            "snippet", {}
                        ).get("liveBroadcastContent")

                        details = video.get(
                            "liveStreamingDetails", {}
                        )

                        if details.get("actualEndTime"):
                            state = "ended"

                        elif state not in ("live", "upcoming"):
                            state = "video"

                        result[video["id"]] = state

            except Exception:
                result = {}

            with self._lock:
                if current_ids == self._ids:
                    self._status = result

            if self._stop.is_set():
                break

            self._changed.wait(120)

    def snapshot(self):
        with self._lock:
            return self._status.copy()

    def close(self):
        self._stop.set()
        self._changed.set()


YOUTUBE_LIVE_JS = r"""

const liveSamples = new Map();
let broadcastStatus = {};


async function refreshBroadcastStatus() {

    try {

        const response = await fetch('/live-status', {
            cache: 'no-store'
        });

        if (!response.ok)
            throw new Error('Status unavailable');

        broadcastStatus = await response.json();

    } catch (_) {

        broadcastStatus = {};

    }
}


if (document.querySelector('.live-state')) {

    refreshBroadcastStatus();

    setInterval(
        refreshBroadcastStatus,
        15000
    );
}


function updateLiveStatus(index) {

    const cell = cellsByIndex.get(index);
    const badge = cell?.querySelector('.live-state');
    const go = button(index, 'live');
    const entry = players.get(index);

    if (!badge || !go || !entry?.ready)
        return;

    const now = performance.now() / 1000;

    let s = liveSamples.get(index);

    if (!s) {

        s = {
            at: now - 1,
            position: NaN,
            duration: NaN,
            lastMotion: now,
            drift: 0,
            growth: 0,
            lastGrowth: -Infinity,
            started: false
        };

        liveSamples.set(index, s);
    }

    if (now - s.at < 1)
        return;

    const broadcast =
        broadcastStatus[cell.dataset.videoId] || 'unknown';


    function show(text, color, canRejoin = true) {

        badge.textContent = text;
        badge.dataset.state = color;

        go.disabled = !canRejoin;

        go.textContent =
            broadcast === 'live'
                ? 'Go live'
                : 'Rejoin';

        go.title =
            broadcast === 'live'
                ? 'Rejoin the broadcast at its default live position'
                : 'Reload this feed at its default position (restarts ordinary videos)';

        badge.title =
            'Estimated delay added since playback began or rejoined; not camera-to-screen latency.';
    }


    try {

        const p = entry.player;

        const state = p.getPlayerState();
        const position = Number(p.getCurrentTime());
        const duration = Number(p.getDuration());

        const dt = now - s.at;


        // Monitor actual playback progress.

        if (Number.isFinite(position) && position >= 0) {

            if (s.started && Number.isFinite(s.position)) {

                const advance = position - s.position;

                if (
                    advance < -2 ||
                    advance > dt + 5 ||
                    dt > 30
                ) {

                    s.drift = 0;

                } else {

                    s.drift = Math.max(
                        0,
                        s.drift + dt - Math.max(0, advance)
                    );
                }

                if (
                    Math.abs(advance) >= 0.15 ||
                    state !== 1
                ) {

                    s.lastMotion = now;
                }

            } else {

                s.lastMotion = now;
            }

            if (state === 1)
                s.started = true;

            s.position = position;
        }


        // Monitor duration changes when available.

        if (Number.isFinite(duration) && duration > 0) {

            if (Number.isFinite(s.duration)) {

                const change = duration - s.duration;

                if (
                    change < -2 ||
                    change > Math.max(30, dt * 3 + 5)
                ) {

                    s.growth = 0;
                    s.lastGrowth = -Infinity;

                } else if (change >= 0.5) {

                    if (now - s.lastGrowth > 30)
                        s.growth = 0;

                    s.growth++;

                    s.lastGrowth = now;
                }
            }

            s.duration = duration;
        }

        s.at = now;


        const inferredLive =
            s.growth >= 2 &&
            now - s.lastGrowth <= 30;

        const knownLive =
            broadcast === 'live';

        const possibleLive =
            broadcast === 'unknown' &&
            inferredLive;

        const ordinary =
            broadcast === 'video' ||
            broadcast === 'ended';

        const added = Math.round(s.drift);

        const delay =
            !ordinary && added >= 8
                ? ' +' + added + 's'
                : '';


        if (state === 0) {

            show('ENDED', 'offline');

        } else if (
            broadcast === 'upcoming' &&
            state !== 1
        ) {

            show('UPCOMING', 'waiting');

        } else if (state === 2) {

            show('PAUSED' + delay, 'waiting');

        } else if (state === 3) {

            show('BUFFERING' + delay, 'waiting');

        } else if (state !== 1) {

            show('WAITING', 'waiting');

        } else if (now - s.lastMotion > 6) {

            show('STALLED' + delay, 'offline');

        } else if (knownLive || possibleLive) {

            const text = knownLive
                ? 'LIVE'
                : 'LIKELY LIVE';

            if (
                inferredLive &&
                Number.isFinite(position) &&
                Number.isFinite(duration) &&
                position <= duration + 5
            ) {

                const behind = Math.max(
                    0,
                    Math.round(duration - position)
                );

                show(
                    behind <= 10
                        ? text + ' EDGE'
                        : '~' + behind + 's BEHIND',

                    behind <= 10
                        ? 'live'
                        : 'waiting'
                );

                badge.title =
                    'Estimated distance from the reported YouTube live edge.';

            } else {

                show(
                    text + (delay || ' / DELAY ?'),
                    delay ? 'waiting' : 'live'
                );
            }

        } else if (broadcast === 'ended') {

            show('REPLAY', 'unknown');

        } else {

            show(
                'PLAYING' + delay,
                delay ? 'waiting' : 'unknown'
            );
        }

    } catch (_) {

        show('UNAVAILABLE', 'unknown');
    }
}


function goToLive(index) {

    const entry = players.get(index);
    const cell = cellsByIndex.get(index);
    const id = cell?.dataset.videoId;

    if (!entry?.ready || !id)
        return;

    liveSamples.delete(index);

    entry.player.loadVideoById(id);
}

"""