"""Where the gateway keeps its files on each operating system.

The data directory holds config.json, secrets.env (0600 / admin-only ACL), the SQLite spool and the logs.
`--config` or GROHR_ADMS_CONFIG always win; these are only the defaults."""

import os
import sys
from pathlib import Path

APP_DIR_NAME = "GroHR ADMS Gateway"
UNIX_NAME = "grohr-adms-gateway"


def is_windows() -> bool:
    return sys.platform.startswith("win")


def is_macos() -> bool:
    return sys.platform == "darwin"


def is_root() -> bool:
    if is_windows():
        try:
            import ctypes

            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:  # noqa: BLE001
            return False
    return os.geteuid() == 0


def default_data_dir() -> Path:
    if is_windows():
        return Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / APP_DIR_NAME
    if is_macos():
        return Path("/Library/Application Support") / APP_DIR_NAME if is_root() else \
            Path.home() / "Library" / "Application Support" / APP_DIR_NAME
    if is_root():
        return Path("/var/lib") / UNIX_NAME
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / UNIX_NAME


def default_config_path() -> Path:
    env = os.environ.get("GROHR_ADMS_CONFIG")
    return Path(env) if env else default_data_dir() / "config.json"


def executable_command() -> list[str]:
    """How a service manager should start this program (frozen binary or `python -m`)."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, "-m", "grohr_adms_gateway"]
