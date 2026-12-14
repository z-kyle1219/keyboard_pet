"""Local credentials entered from the desktop settings window."""
import json
import os
from pathlib import Path

from config import BASE_DIR

SETTINGS_PATH = Path(BASE_DIR) / 'api_settings.json'


def load():
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def value(name):
    return load().get(name, os.environ.get(name, '').strip())


def save(values):
    temporary = SETTINGS_PATH.with_suffix('.tmp')
    temporary.write_text(json.dumps(values), encoding='utf-8')
    temporary.replace(SETTINGS_PATH)
