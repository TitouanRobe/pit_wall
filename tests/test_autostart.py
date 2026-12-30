from __future__ import annotations

import pytest

from lmu_agent import autostart
from lmu_agent.cli import main
from lmu_agent.recorder import hold_single_instance


def test_autostart_writes_and_removes_the_startup_entry(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    main(["autostart", "on", "--opponents"])
    entry = autostart.startup_dir() / autostart.ENTRY_NAME
    text = entry.read_text(encoding="utf-8")
    assert "-m lmu_agent.cli record --log-file" in text and "--opponents" in text
    assert autostart.status()["enabled"] and autostart.status()["opponents"]
    main(["autostart", "off"])
    assert not entry.exists()
    main(["autostart", "status"])
    assert "Autostart is off" in capsys.readouterr().out


def test_a_second_recorder_is_refused():
    first = hold_single_instance()
    try:
        with pytest.raises(SystemExit, match="already running"):
            hold_single_instance()
    finally:
        first.close()
    hold_single_instance().close()
