"""Config handling for acreetion-phone.

The phone's address and the shared token live in
~/.config/acreetion-phone/config.json with 0600. The token is the one key
to the phone's messages and calls, so the file is never world-readable and
never synced anywhere.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "acreetion-phone"
CONFIG_FILE = CONFIG_DIR / "config.json"

DEFAULTS = {
    "host": "",
    "port": 8790,
    "token": "",
    "scheme": "http",
}


def load() -> tuple[dict, list[str]]:
    """Return (config, problems).

    A missing file or missing keys fall back to defaults. A *saved value
    that is invalid* is never silently substituted — it goes into
    `problems` so the app can say so and send the user to Settings instead
    of quietly connecting somewhere (or over clear text) they didn't ask for.
    """
    cfg = dict(DEFAULTS)
    problems: list[str] = []
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return cfg, problems
    except (OSError, ValueError) as exc:
        problems.append(f"the saved config could not be read ({exc})")
        return cfg, problems
    if not isinstance(data, dict):
        problems.append("the saved config is not a JSON object")
        return cfg, problems

    if data.get("host") is not None:
        cfg["host"] = str(data["host"]).strip()
    if data.get("token") is not None:
        cfg["token"] = str(data["token"])
    if data.get("port") is not None:
        raw_port = data["port"]
        try:
            port = int(raw_port)
        except (TypeError, ValueError):
            port = None
        if port is None or not 1 <= port <= 65535:
            problems.append(f"port {raw_port!r} is not a number from 1 to 65535")
        else:
            cfg["port"] = port
    if data.get("scheme") is not None:
        scheme = str(data["scheme"])
        if scheme not in ("http", "https"):
            problems.append(f"scheme {scheme!r} is not http or https")
        else:
            cfg["scheme"] = scheme
    return cfg, problems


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

    # Write a 0600 temp file next to the config and rename it into place:
    # an interrupted or failed write must leave the previous settings intact
    # instead of truncating them away, and the token is never readable by
    # anyone else even for an instant.
    fd, tmp_path = tempfile.mkstemp(dir=str(CONFIG_DIR), prefix="config.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, CONFIG_FILE)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
