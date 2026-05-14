from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

HOOK_SCRIPT_NAME = "usage-hook.py"
DISPATCHER_SCRIPT_NAME = "usage-dispatcher.py"
LOG_FILE_NAME = "usage-log.jsonl"

HOOK_SCRIPT_CONTENT = '''\
#!/usr/bin/env python3
"""Claude Code statusline hook — appends usage data to usage-log.jsonl."""
import json
import sys
import os
from datetime import datetime, timezone
from pathlib import Path

LOG_PATH = Path(__file__).parent / "usage-log.jsonl"


def main() -> None:
    raw = sys.stdin.buffer.read()
    if not raw.strip():
        return

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return

    now_iso = datetime.now(tz=timezone.utc).isoformat()

    # Deduplicate: skip if same session_id + total_cost_usd within last second
    session_id = payload.get("session_id", "")
    cost_obj = payload.get("cost") or {}
    total_cost = cost_obj.get("total_cost_usd")

    if LOG_PATH.exists():
        try:
            last_line = _read_last_line(LOG_PATH)
            if last_line:
                prev = json.loads(last_line)
                prev_cost = (prev.get("cost") or {}).get("total_cost_usd")
                prev_ts = prev.get("_ts", "")
                if (
                    prev.get("session_id") == session_id
                    and prev_cost == total_cost
                    and prev_ts
                    and _seconds_since(prev_ts, now_iso) < 1.0
                ):
                    return
        except Exception:
            pass

    payload["_ts"] = now_iso

    # Handle null current_usage gracefully — just write it through
    try:
        line = json.dumps(payload, ensure_ascii=False)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\\n")
            f.flush()
    except OSError:
        pass


def _read_last_line(path: Path) -> str:
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        if size == 0:
            return ""
        # Read last 4096 bytes and find the last non-empty line
        chunk_size = min(4096, size)
        f.seek(-chunk_size, 2)
        data = f.read()
    lines = data.decode("utf-8", errors="replace").splitlines()
    for line in reversed(lines):
        if line.strip():
            return line.strip()
    return ""


def _seconds_since(earlier_iso: str, later_iso: str) -> float:
    try:
        from datetime import datetime, timezone
        def parse(s: str):
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"
            return datetime.fromisoformat(s)
        delta = parse(later_iso) - parse(earlier_iso)
        return delta.total_seconds()
    except Exception:
        return 999.0


if __name__ == "__main__":
    main()
'''

DISPATCHER_SCRIPT_TEMPLATE = '''\
#!/usr/bin/env python3
"""Dispatcher: forwards stdin to two Claude Code statusline hooks."""
import subprocess
import sys

COMMANDS = {commands_json}


def main() -> None:
    data = sys.stdin.buffer.read()
    for cmd in COMMANDS:
        try:
            subprocess.run(cmd, input=data, check=False, timeout=10)
        except Exception:
            pass


if __name__ == "__main__":
    main()
'''


def bootstrap(claude_dir: Path) -> list[str]:
    actions: list[str] = []

    hook_path = claude_dir / HOOK_SCRIPT_NAME
    dispatcher_path = claude_dir / DISPATCHER_SCRIPT_NAME
    settings_path = claude_dir / "settings.json"

    # Write hook script
    if not hook_path.exists() or hook_path.read_text(encoding="utf-8") != HOOK_SCRIPT_CONTENT:
        hook_path.write_text(HOOK_SCRIPT_CONTENT, encoding="utf-8")
        actions.append(f"Wrote hook script to {hook_path}")

    python_exe = sys.executable.replace("\\", "/")
    hook_path_fwd = str(hook_path).replace("\\", "/")
    dispatcher_path_fwd = str(dispatcher_path).replace("\\", "/")

    # Exec-form command list for settings.json
    our_cmd_list = [python_exe, hook_path_fwd]

    result = _update_settings(
        settings_path,
        our_cmd_list,
        python_exe,
        dispatcher_path,
        dispatcher_path_fwd,
    )
    if result == "added":
        actions.append("Added statusLine hook to ~/.claude/settings.json")
        actions.append("Restart any open Claude Code sessions for the hook to take effect.")
    elif result == "dispatcher_created":
        actions.append(
            "Existing statusLine detected — created dispatcher script at "
            f"{dispatcher_path} to call both hooks."
        )
        actions.append("Restart any open Claude Code sessions for the hook to take effect.")
    elif result == "already_set":
        pass  # no-op, already configured

    return actions


def _update_settings(
    settings_path: Path,
    our_cmd_list: list[str],
    python_exe: str,
    dispatcher_path: Path,
    dispatcher_path_fwd: str,
) -> str:
    settings: dict = {}
    if settings_path.exists():
        try:
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            settings = {}

    existing = settings.get("statusLine")
    our_cmd_obj = {"type": "command", "command": our_cmd_list[0], "args": our_cmd_list[1:]}

    if existing is None:
        settings["statusLine"] = our_cmd_obj
        _write_json_atomic(settings_path, settings)
        return "added"

    # Already set to our command (object or string fallback)
    if existing == our_cmd_obj:
        return "already_set"
    if isinstance(existing, str) and our_cmd_list[1] in existing:
        return "already_set"

    # Existing hook is something else — build a dispatcher
    existing_cmd = _cmd_to_list(existing, python_exe)
    dispatcher_content = DISPATCHER_SCRIPT_TEMPLATE.replace(
        "{commands_json}", json.dumps([existing_cmd, our_cmd_list])
    )
    dispatcher_path.write_text(dispatcher_content, encoding="utf-8")

    dispatcher_cmd_obj = {
        "type": "command",
        "command": python_exe,
        "args": [dispatcher_path_fwd],
    }
    settings["statusLine"] = dispatcher_cmd_obj
    _write_json_atomic(settings_path, settings)
    return "dispatcher_created"


def _cmd_to_list(cmd, python_exe: str) -> list[str]:
    if isinstance(cmd, list):
        return cmd
    if isinstance(cmd, dict):
        parts = [cmd.get("command", python_exe)]
        parts.extend(cmd.get("args", []))
        return parts
    if isinstance(cmd, str):
        # best-effort split
        import shlex
        try:
            return shlex.split(cmd)
        except ValueError:
            return [cmd]
    return [str(cmd)]


def _write_json_atomic(path: Path, data: dict) -> None:
    content = json.dumps(data, indent=2, ensure_ascii=False)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
