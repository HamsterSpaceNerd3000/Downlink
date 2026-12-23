"""Show release notes after a successful Downlink update."""

import json
import re
import webbrowser

from pathlib import Path
from urllib.parse import quote

from app_support import (
    APP_DATA_DIR,
    APP_VERSION,
    debug_log,
)


NOTES_FILE = (
    Path(APP_DATA_DIR) / "pending_update_notes.json"
)

RELEASES_URL = (
    "https://github.com/"
    "HamsterSpaceNerd3000/Downlink/releases/tag/"
)


def _version_key(value):

    match = re.fullmatch(
        r"v?(\d+)\.(\d+)\.(\d+)",
        str(value).strip(),
    )

    if not match:
        return None

    return tuple(map(int, match.groups()))


def save_pending_update_notes(version, notes):

    data = {
        "version": version,
        "previous_version": APP_VERSION,
        "notes": notes if isinstance(notes, str) else "",
    }

    NOTES_FILE.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    temporary = NOTES_FILE.with_suffix(".tmp")

    temporary.write_text(
        json.dumps(
            data,
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    temporary.replace(NOTES_FILE)


def load_pending_update_notes():

    try:
        data = json.loads(
            NOTES_FILE.read_text(encoding="utf-8")
        )

        if not isinstance(data, dict):
            return None

        current = _version_key(APP_VERSION)
        target = _version_key(data.get("version"))

        if current is None or target is None:
            return None

        # Discard notes for an older version.
        if current > target:
            NOTES_FILE.unlink(missing_ok=True)
            return None

        # The update hasn't been installed yet.
        if current != target:
            return None

        return data

    except (OSError, ValueError):
        return None


def show_pending_update_notes(app):

    record = load_pending_update_notes()

    if record is None:
        return False

    existing = getattr(
        app,
        "_update_notes_window",
        None,
    )

    if existing is not None and existing.winfo_exists():
        existing.lift()
        return True

    import customtkinter as ctk

    window = ctk.CTkToplevel(app)

    app._update_notes_window = window

    window.title("What's New in Downlink")
    window.geometry("640x500")
    window.minsize(460, 320)
    window.transient(app)

    window.grid_columnconfigure(0, weight=1)
    window.grid_rowconfigure(2, weight=1)

    # Title

    ctk.CTkLabel(
        window,
        text=f"What's New in Downlink {APP_VERSION}",
        font=ctk.CTkFont(
            size=24,
            weight="bold",
        ),
        anchor="w",
    ).grid(
        row=0,
        column=0,
        padx=20,
        pady=(20, 4),
        sticky="ew",
    )

    # Previous version

    previous = record.get(
        "previous_version",
        "an earlier version",
    )

    ctk.CTkLabel(
        window,
        text=f"Updated from {previous}",
        text_color="gray",
        anchor="w",
    ).grid(
        row=1,
        column=0,
        padx=20,
        pady=(0, 12),
        sticky="ew",
    )

    # Release notes

    notes = record.get("notes")

    if not isinstance(notes, str) or not notes.strip():
        notes = (
            "No release notes were provided "
            "for this version."
        )

    textbox = ctk.CTkTextbox(
        window,
        wrap="word",
        font=ctk.CTkFont(size=14),
    )

    textbox.grid(
        row=2,
        column=0,
        padx=20,
        sticky="nsew",
    )

    textbox.insert("1.0", notes)
    textbox.configure(state="disabled")

    # Footer

    footer = ctk.CTkFrame(
        window,
        fg_color="transparent",
    )

    footer.grid(
        row=3,
        column=0,
        padx=20,
        pady=20,
        sticky="ew",
    )

    def dismiss():

        try:
            NOTES_FILE.unlink(missing_ok=True)

        except OSError as exc:
            debug_log(
                f"UPDATE_NOTES_CLEAR_FAILED {exc}"
            )

        app._update_notes_window = None
        window.destroy()

    ctk.CTkButton(
        footer,
        text="View on GitHub",
        command=lambda: webbrowser.open(
            RELEASES_URL
            + quote(record["version"], safe="")
        ),
    ).pack(side="left")

    ctk.CTkButton(
        footer,
        text="Done",
        command=dismiss,
    ).pack(side="right")

    window.protocol(
        "WM_DELETE_WINDOW",
        dismiss,
    )

    window.lift()

    return True