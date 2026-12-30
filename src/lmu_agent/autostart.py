"""Start the recorder when the Windows session opens, with no console window.

A `.cmd` in the user's Startup folder launches `pythonw.exe` from the project venv. No admin right and no
scheduled task are needed, and Smart App Control accepts the stdlib venv launchers. The recorder waits for
the game on its own, so it can run all day."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .config import DATA_DIR

ENTRY_NAME = "Pit Wall recorder.cmd"
LOG_FILE = DATA_DIR / "logs" / "recorder.log"


def startup_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise SystemExit("Autostart needs Windows (APPDATA is not set).")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def _pythonw() -> Path:
    windowless = Path(sys.executable).with_name("pythonw.exe")
    return windowless if windowless.exists() else Path(sys.executable)


def command(opponents: bool) -> str:
    extra = " --opponents" if opponents else ""
    return f'start "" "{_pythonw()}" -m lmu_agent.cli record --log-file "{LOG_FILE}"{extra}'


def enable(opponents: bool = False) -> Path:
    entry = startup_dir() / ENTRY_NAME
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(f"@echo off\r\n{command(opponents)}\r\n", encoding="utf-8")
    return entry


def disable() -> bool:
    entry = startup_dir() / ENTRY_NAME
    if not entry.exists():
        return False
    entry.unlink()
    return True


def status() -> dict:
    entry = startup_dir() / ENTRY_NAME
    text = entry.read_text(encoding="utf-8") if entry.exists() else ""
    return {"enabled": entry.exists(), "entry": entry, "opponents": "--opponents" in text, "log": LOG_FILE}
