import json
from pathlib import Path

from app_support import APP_DATA_DIR

SETTINGS_FILE = Path(APP_DATA_DIR) / "playback_settings.json"

DEFAULT_SETTINGS = {
    "custom_controls": True,
    "restore_playbacks": False,
}


def load_playback_settings():
    try:
        data = json.loads(
            SETTINGS_FILE.read_text(encoding="utf-8")
        )

        if isinstance(data, dict):
            result = {**DEFAULT_SETTINGS, **data}

            if type(result["custom_controls"]) is not bool:
                result["custom_controls"] = True

            return result

    except (OSError, ValueError):
        pass

    return DEFAULT_SETTINGS.copy()


def save_playback_settings(settings):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)

    temp = SETTINGS_FILE.with_suffix(".json.tmp")

    temp.write_text(
        json.dumps(settings, indent=2),
        encoding="utf-8",
    )

    temp.replace(SETTINGS_FILE)