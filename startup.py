"""Downlink startup and playback session management."""

import json
import sys

from pathlib import Path

from app_support import APP_DATA_DIR, debug_log


RUN_KEY = (
    r"Software\Microsoft\Windows\CurrentVersion\Run"
)

RUN_NAME = "Downlink"

SESSION_FILE = (
    Path(APP_DATA_DIR) / "playback_session.json"
)


# --------------------------------------------------
# Windows startup
# --------------------------------------------------

def startup_supported():

    return (
        sys.platform == "win32"
        and bool(getattr(sys, "frozen", False))
    )


def startup_enabled():

    if not startup_supported():
        return False

    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY,
        ) as key:

            value, _ = winreg.QueryValueEx(
                key,
                RUN_NAME,
            )

        return isinstance(value, str) and bool(value.strip())

    except FileNotFoundError:
        return False


def set_startup_enabled(enabled):

    if not startup_supported():
        raise OSError(
            "Startup is only available in the "
            "Windows executable."
        )

    import winreg

    if enabled:

        command = f'"{sys.executable}"'

        if len(command) > 260:
            raise OSError(
                "The executable path is too long "
                "for Windows startup."
            )

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:

            winreg.SetValueEx(
                key,
                RUN_NAME,
                0,
                winreg.REG_SZ,
                command,
            )

    else:

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                RUN_KEY,
                0,
                winreg.KEY_SET_VALUE,
            ) as key:

                winreg.DeleteValue(
                    key,
                    RUN_NAME,
                )

        except FileNotFoundError:
            pass


# --------------------------------------------------
# Playback session management
# --------------------------------------------------

def save_playback_session(app):

    if (
        getattr(app, "_closing_app", False)
        or getattr(app, "_restoring_session", False)
    ):
        return

    try:

        if not app.playback_settings.get(
            "restore_playbacks",
            False,
        ):

            SESSION_FILE.unlink(missing_ok=True)
            app._last_saved_session = None

            return

        records = []

        for index, playback in enumerate(app.playbacks):

            window = app.windows.get(id(playback))

            if window is not None and window.winfo_exists():

                records.append({
                    "index": index,
                    "name": playback.get("name", ""),
                })

        # Avoid unnecessary disk writes.

        if records == getattr(
            app,
            "_last_saved_session",
            None,
        ):
            return

        SESSION_FILE.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        temporary = SESSION_FILE.with_suffix(".tmp")

        temporary.write_text(
            json.dumps(records, indent=2),
            encoding="utf-8",
        )

        temporary.replace(SESSION_FILE)

        app._last_saved_session = records

    except (OSError, ValueError) as exc:

        debug_log(
            "PLAYBACK_SESSION_SAVE_FAILED "
            f"{type(exc).__name__}"
        )


def schedule_playback_restore(app):

    if not app.playback_settings.get(
        "restore_playbacks",
        False,
    ):
        return

    try:

        records = json.loads(
            SESSION_FILE.read_text(encoding="utf-8")
        )

        if not isinstance(records, list):
            return

    except (OSError, ValueError):
        return

    app._restoring_session = True

    def restore():

        try:

            if not app.playback_settings.get(
                "restore_playbacks",
                False,
            ):
                return

            for record in records:

                if not isinstance(record, dict):
                    continue

                index = record.get("index")
                name = record.get("name")

                if not isinstance(name, str):
                    continue

                # Find the original playback.

                if (
                    type(index) is int
                    and 0 <= index < len(app.playbacks)
                    and app.playbacks[index].get("name") == name
                ):

                    playback = app.playbacks[index]

                else:

                    # Handle reordered playbacks safely.

                    matches = [
                        p for p in app.playbacks
                        if p.get("name") == name
                    ]

                    if len(matches) != 1:
                        continue

                    playback = matches[0]

                try:

                    app.open_playback(playback)

                except Exception as exc:

                    debug_log(
                        "PLAYBACK_SESSION_RESTORE_FAILED "
                        f"{type(exc).__name__}"
                    )

        finally:

            app._restoring_session = False
            save_playback_session(app)

    # Allow the main interface to finish loading.

    app.after(1000, restore)