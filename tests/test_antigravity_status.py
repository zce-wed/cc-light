import json
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import antigravity_status as agy
import cc_light as light


def test_status_updates_take_priority_and_track_live_process_identity(tmp_path):
    payload = {"product": "antigravity", "conversation_id": "example", "cwd": str(tmp_path),
               "conversation_title": "测试", "email": "private@example.com"}
    starts = {41: 100.5, 42: 101.5}
    agy.record(tmp_path, dict(payload, agent_state="idle"), 42, starts[42])
    for extra, color in (({"agent_state": "working"}, "yellow"),
                         ({"agent_state": "tool_use", "tool_confirmation_pending": True}, "red"),
                         ({"agent_state": "tool_use"}, "yellow"),
                         ({"agent_state": "idle", "task_count": 2}, "yellow"),
                         ({"agent_state": "idle"}, "green")):
        agy.record(tmp_path, dict(payload, **extra), 41, starts[41])
        sessions = agy.scan(tmp_path, lambda pids: starts)
        assert len(sessions) == 2
        assert light.aggregate(sessions) == (color, 2)
        row = next(d for d in sessions.values() if d["termpid"] == 41)
        assert row["title"] == "测试"
        assert "email" not in row
        assert light.effective_state(row, now=time.time() + 3600) == color
    # Same executable and PID after a restart still cannot own the old session.
    assert agy.scan(tmp_path, lambda pids: {41: 200.5}) == {}
    assert list(tmp_path.glob("*.json")) == []


def test_hide_survives_resume_and_tool_steps_until_explicit_prompt(tmp_path):
    transcript = tmp_path / "transcript.jsonl"
    rows = tmp_path / "sessions"
    created = "2026-01-01T00:00:00Z"

    def add_step(index, source):
        with transcript.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"type": "USER_INPUT", "source": source,
                                  "created_at": created, "step_index": index}) + "\n")

    payload = {"product": "antigravity", "conversation_id": "example", "agent_state": "idle",
               "transcript_path": str(transcript)}
    add_step(1, "USER_EXPLICIT")
    agy.record(rows, payload, 41, 100.5)
    with patch.object(light, "ANTIGRAVITY_SESSIONS_DIR", rows), \
         patch.object(light, "_antigravity_process_starts", return_value={41: 100.5}), \
         patch.object(light, "_config", {"monitor_claude": False, "monitor_codex": False,
                                        "monitor_dsh": False, "monitor_antigravity": True}):
        sid, session = next(iter(light.read_sessions().items()))
        with patch.object(agy.time, "time", return_value=1_767_225_600):
            light.hide_session(sid, session)
        assert light.read_sessions() == {}

    add_step(2, "SYSTEM")
    agy.record(rows, dict(payload, agent_state="working"), 42, 101.5)
    starts = {42: 101.5}
    assert agy.scan(rows, lambda pids: starts) == {}
    add_step(3, "USER_EXPLICIT")
    assert [d["state"] for d in agy.scan(rows, lambda pids: starts).values()] == ["yellow"]


def test_install_preserves_settings_and_existing_custom_command(tmp_path):
    settings = tmp_path / "settings.json"
    original = {"model": "custom-model", "notifications": False}
    agy.write_json(settings, original)
    assert agy.configure(settings, "install") == "Installed"
    assert agy.configure(settings, "status") == "Installed"
    assert agy.configure(settings, "install") == "Already installed"
    assert len(list(tmp_path.glob("settings.json.bak-cc-light-*"))) == 1
    config = agy.read_json(settings)
    assert config.pop("statusLine")["stack_with_default"] is True
    assert config == original
    assert agy.configure(settings, "uninstall") == "Uninstalled"
    assert agy.read_json(settings) == original
    custom = dict(original, statusLine={"command": "custom.sh"})
    agy.write_json(settings, custom)
    try:
        agy.configure(settings, "install")
    except ValueError:
        pass
    else:
        raise AssertionError("Installation should preserve a custom status line")
    assert agy.configure(settings, "uninstall") == "Not installed"
    assert agy.read_json(settings) == custom


def test_projectmanager_headless_job_lights_without_a_statusline_file(tmp_path):
    manager = tmp_path / "ProjectManager"
    exe = str(tmp_path / "Program Files" / "agy.exe")
    stream = ["--input-format", "stream-json", "--output-format", "stream-json"]
    contexts = {
        41: {"command": subprocess.list2cmdline([exe, *stream, "--conversation", "existing"]), "cwd": str(manager)},
        42: {"command": subprocess.list2cmdline([exe, *stream]), "cwd": str(manager)},
        43: {"command": subprocess.list2cmdline([exe, "-i", "--print"]), "cwd": str(manager)},
        44: {"command": subprocess.list2cmdline([exe, "--print", "a prompt"]), "cwd": str(manager)},
        50: {"command": "node agent-server.js", "cwd": str(manager / "sever")},
    }
    starts = {41: 90.5, 42: 91.5, 43: 92.5, 44: 93.5}
    with patch.object(light, "MANAGER_ROOT", str(manager), create=True), \
         patch.object(light, "ANTIGRAVITY_SESSIONS_DIR", tmp_path / "indicator"), \
         patch.object(light, "SESSIONS_DIR", str(tmp_path / "sessions")), \
         patch.object(light, "_image_process_starts", side_effect=lambda image, pids: starts.copy()), \
         patch.object(light, "_windows_process_context", side_effect=contexts.__getitem__, create=True), \
         patch.object(light, "_ancestor_pids", side_effect=lambda pid, max_depth: [pid, 50] if pid == 41 else [pid]), \
         patch.object(light, "_AGY_HEADLESS_CACHE", {"checked": float("-inf"), "jobs": {}}, create=True), \
         patch.object(light, "_config", {"monitor_claude": False, "monitor_codex": False,
                                        "monitor_dsh": False, "monitor_antigravity": True}):
        sessions = light.read_sessions(100)
        assert light.aggregate(sessions) == ("yellow", 2)
        assert {d["termpid"] for d in sessions.values()} == {41, 44}
        sid, session = next((sid, d) for sid, d in sessions.items() if d["termpid"] == 41)
        assert session["headless"] and session["manager"]
        light.hide_session(sid, session)
        assert set(d["termpid"] for d in light.read_sessions(100).values()) == {44}

        starts.pop(41)
        starts.pop(44)
        assert light.aggregate(light.read_sessions(103)) == ("gray", 0)
        assert not list((tmp_path / "indicator" / "hidden").glob("*.json"))
