"""Seek controls for embedded YouTube players."""

YOUTUBE_SEEK_JS = r"""

const seekStates = new Map();


function seekTime(seconds) {

    seconds = Math.max(0, Math.floor(seconds));

    const h = Math.floor(seconds / 3600);
    const m = Math.floor(seconds / 60) % 60;

    const s = String(
        seconds % 60
    ).padStart(2, '0');

    return h
        ? h + ':' + String(m).padStart(2, '0') + ':' + s
        : m + ':' + s;
}


function updateSeek(index) {

    const state = seekStates.get(index);
    const entry = players.get(index);

    if (
        !state ||
        !entry?.ready ||
        state.dragging ||
        state.dirty
    ) {
        return;
    }

    try {

        const p = entry.player;

        const duration = Number(p.getDuration());
        const position = Number(p.getCurrentTime());

        if (
            !Number.isFinite(duration) ||
            duration <= 0 ||
            !Number.isFinite(position) ||
            position < 0
        ) {

            state.slider.disabled = true;

            state.buttons.forEach(
                btn => btn.disabled = true
            );

            return;
        }

        const now = performance.now();

        if (state.pending) {

            const q = state.pending;

            // Prevent the slider snapping backward while
            // YouTube processes the requested seek.

            if (
                now - q.lastRequestAt < 2000 &&
                Math.abs(position - q.target) > 2
            ) {
                return;
            }

            // Update the live monitoring system using
            // the actual destination, not the requested time.

            const live = liveSamples.get(index);

            if (
                live &&
                live === q.live &&
                Number.isFinite(q.from)
            ) {

                live.drift = Math.max(
                    0,
                    q.drift +
                    (now - q.at) / 1000 -
                    (position - q.from)
                );

                live.position = position;
                live.at = now / 1000;
                live.lastMotion = now / 1000;
            }

            state.pending = null;
        }

        // Some livestreams report a stale duration.

        const end = Math.ceil(
            Math.max(duration, position)
        );

        state.slider.max = end;

        state.slider.value = Math.min(
            end,
            Math.floor(position)
        );

        state.current.textContent =
            seekTime(position);

        state.end.textContent =
            seekTime(end);

        state.slider.disabled = false;

        state.buttons.forEach(
            btn => btn.disabled = false
        );

    } catch (_) {}
}


function commitSeek(index, requested) {

    const state = seekStates.get(index);
    const entry = players.get(index);

    if (
        !state ||
        !entry?.ready ||
        state.slider.disabled
    ) {
        return;
    }

    const target = Math.max(
        0,
        Math.min(
            Number(state.slider.max),
            Number(requested)
        )
    );

    if (!Number.isFinite(target))
        return;

    try {

        const now = performance.now();

        const p = entry.player;

        const live = liveSamples.get(index);

        // Preserve the original delay baseline when
        // repeatedly clicking the skip buttons.

        const q = state.pending || {
            from: Number(p.getCurrentTime()),
            drift: live?.drift || 0,
            live: live,
            at: now,
            target: target
        };

        const pending = {
            ...q,
            lastRequestAt: now,
            target: target
        };

        p.seekTo(target, true);

        state.pending = pending;

        state.slider.value = target;

        state.current.textContent =
            seekTime(target);

    } catch (_) {

        state.pending = null;

        updateSeek(index);
    }
}


function bindSeek(cell) {

    const index = Number(cell.dataset.feed);

    const slider = cell.querySelector(
        'input[data-action="seek"]'
    );

    if (!slider)
        return;

    const state = {
        slider,

        current: cell.querySelector(
            '.seek-current'
        ),

        end: cell.querySelector(
            '.seek-end'
        ),

        buttons: [
            ...cell.querySelectorAll(
                '[data-seek-offset]'
            )
        ],

        dragging: false,
        dirty: false,
        pending: null
    };

    seekStates.set(index, state);


    function finish(commit = true) {

        const target = Number(slider.value);
        const dirty = state.dirty;

        state.dragging = false;
        state.dirty = false;

        cell.classList.remove('is-scrubbing');

        if (commit && dirty) {

            commitSeek(index, target);

        } else {

            updateSeek(index);
        }
    }


    slider.addEventListener(
        'pointerdown',
        event => {

            if (slider.disabled)
                return;

            state.dragging = true;

            cell.classList.add('is-scrubbing');

            try {

                slider.setPointerCapture(
                    event.pointerId
                );

            } catch (_) {}
        }
    );


    slider.addEventListener(
        'input',
        () => {

            state.dirty = true;

            state.current.textContent =
                seekTime(Number(slider.value));
        }
    );


    slider.addEventListener(
        'change',
        () => finish()
    );


    slider.addEventListener(
        'pointerup',
        () => {

            finish();

            slider.blur();
        }
    );


    slider.addEventListener(
        'lostpointercapture',
        () => finish()
    );


    slider.addEventListener(
        'pointercancel',
        () => finish(false)
    );


    slider.addEventListener(
        'blur',
        () => {

            if (state.dragging || state.dirty)
                finish();
        }
    );


    for (const btn of state.buttons) {

        btn.addEventListener(
            'click',
            () => {

                const base = Number(slider.value);

                commitSeek(
                    index,
                    base + Number(btn.dataset.seekOffset)
                );

                btn.blur();
            }
        );
    }
}

for (const cell of cells) bindSeek(cell);
"""