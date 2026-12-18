"""The check that mpv can be started at all (a missing DLL must not end as a black stage)."""

import asyncio
import json
import stat
import sys

import pytest

from aethra import app
from aethra.config import parse_config
from aethra.mpvproc import mpv_start_problem

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="uses shell scripts as fake players")


def fake_player(tmp_path, name, body):
    path = tmp_path / name
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def test_working_player_has_no_problem(tmp_path):
    assert mpv_start_problem(fake_player(tmp_path, "ok", "echo mpv v0.40.0 Copyright")) is None


def test_silent_exit_is_reported_with_its_code(tmp_path):
    problem = mpv_start_problem(fake_player(tmp_path, "silent", "exit 3"))
    assert problem is not None and "exit code 3" in problem


def test_missing_dll_exit_code_is_explained(tmp_path, monkeypatch):
    class Result:
        stdout = ""
        returncode = 0xC0000135  # STATUS_DLL_NOT_FOUND, as Windows reports it

    monkeypatch.setattr("aethra.mpvproc.subprocess.run", lambda *a, **k: Result())
    problem = mpv_start_problem(str(tmp_path / "mpv-missing-dll.exe"))
    assert "DLL" in problem and "vulkan-1.dll" in problem and "0xC0000135" in problem


def test_unstartable_file_is_reported(tmp_path):
    path = tmp_path / "not-a-program"
    path.write_text("nothing")
    assert "cannot be started" in mpv_start_problem(str(path))


def test_show_refuses_to_start_with_a_broken_player(tmp_path, monkeypatch):
    player = fake_player(tmp_path, "broken", "exit 1")
    monkeypatch.setattr(app, "runtime_dir", lambda: tmp_path)
    cfg = parse_config(
        {"mpv": {"path": player}, "midi": {"enabled": False}, "osc": {"enabled": False},
         "logging": {"dir": str(tmp_path / "logs")}, "cues": [{"id": "x", "file": "x.mp4"}]},
        tmp_path / "show.yaml",
    )
    code = asyncio.run(app.run_show(cfg, app.RunOptions(headless=True, no_hotkeys=True)))
    assert code == app.EXIT_CONFIG
    status = json.loads((tmp_path / "main-status.json").read_text())
    assert status["mode"] == "failed to start" and "mpv does not start" in status["error"]
    events = [json.loads(line) for log in (tmp_path / "logs").glob("*.jsonl") for line in log.read_text().splitlines()]
    assert any(e["event"] == "mpv_broken" and e["level"] == "error" for e in events)
