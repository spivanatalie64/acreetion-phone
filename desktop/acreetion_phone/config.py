"""Config handling for acreetion-phone.

The phone's address and the shared token live in
~/.config/acreetion-phone/config.json with 0600. The token is the one key
to the phone's messages and calls, so the file is never world-readable and
never synced anywhere.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "acreetion-phone"
CONFIG_FILE = CONFIG_DIR / "config.json"

DEFAULTS = {
    "host": "",
    "port": 8790,
    "token": "",
    "scheme": "http",
}


def load() -> dict:
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for key in DEFAULTS:
                if data.get(key) is not None:
                    cfg[key] = data[key]
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        # A corrupt config must not take the app down; fall back to
        # defaults and let the settings window write a clean file.
        pass

    try:
        cfg["port"] = int(cfg["port"])
    except (TypeError, ValueError):
        cfg["port"] = DEFAULTS["port"]
    if cfg.get("scheme") not in ("http", "https"):
        cfg["scheme"] = "http"
    cfg["host"] = str(cfg.get("host") or "").strip()
    cfg["token"] = str(cfg.get("token") or "")
    return cfg


def save(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(CONFIG_DIR, 0o700)
    except OSError:
        pass

    payload = json.dumps(
        {
            "host": str(cfg.get("host", "")).strip(),
            "port": int(cfg.get("port", DEFAULTS["port"])),
            "token": str(cfg.get("token", "")),
            "scheme": cfg.get("scheme", "http"),
        },
        indent=2,
    ) + "\n"

    # Written through a 0600 descriptor so the token is never readable by
    # anyone else, not even for the instant between open() and chmod().
    fd = os.open(CONFIG_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(payload)
    try:
        os.chmod(CONFIG_FILE, 0o600)
    except OSError:
        pass
