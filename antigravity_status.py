"""Install and consume Antigravity CLI status-line updates for cc-light."""
import argparse
import base64
from datetime import datetime
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import tempfile
import time


STATUS_ARGUMENT = "--antigravity-status"
SETTINGS = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
ENCODED_COMMAND = "powershell.exe -NoProfile -NonInteractive -EncodedCommand "
CONVERSATION_ID = re.compile(r"[a-zA-Z0-9_-]{1,128}")
SESSION_FILE = re.compile(r"(\d+)-(\d+)\.json")
HEADLESS_PREFIX = "agy-bg-"
VALUE_OPTIONS = frozenset((
    "--add-dir", "--agent", "--conversation", "--effort", "--input-format", "--json-schema",
    "--log-file", "--mode", "--model", "--output-format", "--print-timeout", "--project",
    "--prompt-interactive", "--resume", "--settings", "--print", "--prompt", "-i", "-p", "-r",
))


def read_json(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object in %s" % path)
    return data


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _cmd_path(path):
    import ctypes

    if re.fullmatch(r'[^\s"&|<>^()%!]+', path):
        return path
    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetShortPathNameW(path, buffer, len(buffer))
    if 0 < length < len(buffer) and re.fullmatch(r'[^\s"&|<>^()%!]+', buffer.value):
        return buffer.value
    return ""


def status_config():
    python = str(Path(sys.executable).resolve())
    script = str(Path(__file__).resolve().with_name("cc_light.py"))
    if os.name == "nt":
        # agy passes the string as one cmd /c argument and escapes embedded quotes.
        paths = [_cmd_path(path) for path in (python, script)]
        if all(paths):
            command = " ".join(paths + [STATUS_ARGUMENT])
        else:
            literal = "& '%s' '%s' %s" % (python.replace("'", "''"), script.replace("'", "''"), STATUS_ARGUMENT)
            encoded = base64.b64encode(literal.encode("utf-16-le")).decode("ascii")
            command = ENCODED_COMMAND + encoded
    else:
        command = " ".join(shlex.quote(arg) for arg in (python, script, STATUS_ARGUMENT))
    return {"type": "command", "command": command, "enabled": True, "stack_with_default": True}


def managed(config):
    command = config.get("command") if isinstance(config, dict) else None
    if not isinstance(command, str):
        return False
    if command.startswith(ENCODED_COMMAND):
        try:
            command = base64.b64decode(command[len(ENCODED_COMMAND):], validate=True).decode("utf-16-le")
        except ValueError:
            return False
    return command.endswith(" " + STATUS_ARGUMENT) and "cc_light.py" in command.lower()


def configure(path, action):
    data = read_json(path) if path.exists() else {}
    current = data.get("statusLine")
    if action == "status":
        if managed(current):
            if current.get("enabled", True) is False:
                return "Installed (disabled)"
            return "Installed" if current == status_config() else "Installed (settings differ)"
        return "Custom status line present" if "statusLine" in data else "Not installed"
    if action == "install":
        if "statusLine" in data and not managed(current):
            raise ValueError("The existing Antigravity statusLine belongs to another configuration.")
        replacement = status_config()
        if current == replacement:
            return "Already installed"
        data["statusLine"] = replacement
    else:
        if not managed(current):
            return "Not installed"
        del data["statusLine"]
    if path.exists():
        shutil.copy2(path, str(path) + ".bak-cc-light-" + str(time.time_ns()))
    write_json(path, data)
    return "Installed" if action == "install" else "Uninstalled"


def _process_key(pid, started):
    return "%d-%d" % (pid, round(started * 1_000_000))


def headless_mode(args):
    """Identify print and stream modes without treating prompt text as flags."""
    options = {}
    remaining = iter(args[1:])
    for argument in remaining:
        flag, equals, value = argument.partition("=")
        if flag in ("-h", "--help", "-v", "--version"):
            return ""
        if argument == "--" or not argument.startswith("-"):
            break
        if flag in VALUE_OPTIONS:
            options[flag] = value if equals else next(remaining, "")
    if options.get("--input-format") == "stream-json":
        return "stream" if options.get("--output-format") == "stream-json" else ""
    return "print" if any(flag in options for flag in ("-p", "--print", "--prompt")) else ""


def headless_session(pid, started, cwd, manager):
    return HEADLESS_PREFIX + _process_key(pid, started), {
        "provider": "antigravity", "state": "yellow", "ts": started,
        "termpid": pid, "name": os.path.basename(cwd.rstrip("/\\")) or "agy",
        "headless": True, "manager": manager,
    }


def visible_headless_sessions(directory, jobs):
    visible = jobs.copy()
    for marker in (directory / "hidden").glob(HEADLESS_PREFIX + "*.json"):
        if marker.stem in jobs:
            visible.pop(marker.stem, None)
        else:
            try:
                marker.unlink(missing_ok=True)
            except OSError:
                pass
    return visible


def record(directory, payload, pid, started):
    """Write only the fields consumed by the indicator."""
    if not isinstance(payload, dict) or payload.get("product") != "antigravity":
        return
    conversation = payload.get("conversation_id") or payload.get("session_id") or ""
    if conversation and (not isinstance(conversation, str) or not CONVERSATION_ID.fullmatch(conversation)):
        return
    agent_state = payload.get("agent_state")
    if payload.get("tool_confirmation_pending") is True or agent_state == "reviewing":
        state = "red"
    elif agent_state in ("working", "tool_use", "initializing") or payload.get("task_count", 0):
        state = "yellow"
    elif agent_state in ("idle", "error"):
        state = "green"
    else:
        state = "gray"
    cwd = payload.get("cwd") or ""
    write_json(directory / (_process_key(pid, started) + ".json"), {
        "provider": "antigravity", "conversation": conversation, "state": state,
        "ts": time.time(), "termpid": pid,
        "name": os.path.basename(cwd.rstrip("/\\")) or "agy",
        "title": payload.get("conversation_title") or "",
        "transcript": payload.get("transcript_path") or "",
    })


@lru_cache(maxsize=128)
def _last_user_input(path, size, modified):
    # Read from the tail because transcripts can contain large tool results.
    with open(path, "rb") as stream:
        offset = size
        fragment = b""
        while offset:
            start = max(0, offset - 65536)
            stream.seek(start)
            lines = (stream.read(offset - start) + fragment).split(b"\n")
            fragment = lines.pop(0) if start else b""
            offset = start
            for line in reversed(lines):
                if b'"USER_INPUT"' not in line:
                    continue
                try:
                    step = json.loads(line)
                    if step.get("type") != "USER_INPUT" or step.get("source") != "USER_EXPLICIT":
                        continue
                    stamp = datetime.fromisoformat(step["created_at"].replace("Z", "+00:00")).timestamp()
                    return [stamp, step.get("step_index")]
                except (ValueError, KeyError, AttributeError):
                    continue


def _prompt(session):
    paths = [session["transcript"]] if session.get("transcript") else []
    if session.get("conversation"):
        # agy can report a path under the shared Antigravity data directory.
        cli_log = SETTINGS.parent / "brain" / session["conversation"] / ".system_generated" / "logs" / "transcript.jsonl"
        paths.append(str(cli_log))
    for path in paths:
        try:
            stat = os.stat(path)
            prompt = _last_user_input(path, stat.st_size, stat.st_mtime_ns)
            if prompt:
                return prompt
        except OSError:
            pass


def _hidden_path(directory, sid, session):
    return directory / "hidden" / ((session.get("conversation") or sid) + ".json")


def hide(directory, sid, session):
    write_json(_hidden_path(directory, sid, session), {"at": int(time.time()), "prompt": _prompt(session)})


def scan(directory, process_starts):
    files = [(path, match) for path in directory.glob("*.json")
             for match in (SESSION_FILE.fullmatch(path.name),) if match]
    if not files:
        return {}
    starts = process_starts({int(match[1]) for _, match in files})
    result = {}
    for path, match in files:
        pid = int(match[1])
        try:
            if pid not in starts or path.stem != _process_key(pid, starts[pid]):
                path.unlink(missing_ok=True)
                (directory / "hidden" / ("agy-" + path.stem + ".json")).unlink(missing_ok=True)
                continue
            session = read_json(path)
            sid = "agy-" + path.stem
            if session.get("conversation"):
                sid += "-" + session["conversation"]
            marker = _hidden_path(directory, sid, session)
            if marker.exists():
                hidden = read_json(marker)
                prompt = _prompt(session)
                if not prompt or prompt == hidden.get("prompt") or prompt[0] < hidden["at"]:
                    continue
                marker.unlink(missing_ok=True)
            result[sid] = session
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "status", "uninstall"))
    parser.add_argument("--path", type=Path, default=SETTINGS)
    args = parser.parse_args()
    try:
        print(configure(args.path, args.action), args.path)
    except (OSError, ValueError) as exc:
        parser.exit(1, str(exc) + "\n")
