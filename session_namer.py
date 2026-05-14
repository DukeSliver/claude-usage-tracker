from __future__ import annotations

import json
import os
import queue
import threading
from pathlib import Path

NAMES_FILE = Path("~/.claude/session-names.json").expanduser()
API_URL = "https://api.anthropic.com/v1/messages"
NAMING_MODEL = "claude-haiku-4-5"
MAX_TOKENS = 20

SYSTEM_PROMPT = (
    "You name coding sessions. Given a project directory name and the user's initial request, "
    "produce a short kebab-case name (2-4 words, lowercase, hyphens only) capturing the core task.\n\n"
    "Rules:\n"
    "- Output ONLY the name — no explanation, no punctuation, no quotes\n"
    "- 2-4 words in kebab-case\n"
    "- Be specific to the task, not the project\n"
    "- If the request is unclear, use the most prominent noun and verb"
)

_names_lock = threading.Lock()


def load_names() -> dict[str, str]:
    try:
        return json.loads(NAMES_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_name(session_id: str, name: str) -> None:
    with _names_lock:
        names = load_names()
        names[session_id] = name
        NAMES_FILE.write_text(json.dumps(names, indent=2, ensure_ascii=False), encoding="utf-8")


def get_cached_name(session_id: str) -> str | None:
    return load_names().get(session_id)


def get_or_create_name_sync(
    session_id: str,
    project_dir: str,
    first_user_text: str | None,
    api_key: str | None,
) -> str:
    cached = get_cached_name(session_id)
    basename = _project_basename(project_dir)
    fallback = f"{basename}-{session_id[:6]}"

    if cached is not None:
        # Re-attempt if cached name was a bare fallback and we now have content
        is_stale_fallback = (cached == basename or cached.startswith(f"{basename}-"))
        if not (is_stale_fallback and first_user_text and api_key):
            return cached

    # Never cache anything until we have real user content — show temp fallback instead
    if not first_user_text:
        return fallback  # not saved; will retry when content arrives

    if not api_key:
        save_name(session_id, fallback)
        return fallback

    user_msg = f"Project: {basename}\nRequest: {first_user_text[:300]}"
    name = _call_haiku_rest(user_msg, api_key) or fallback
    name = _sanitize(name) or fallback
    save_name(session_id, name)
    return name


def request_name_async(
    session_id: str,
    project_dir: str,
    first_user_text: str | None,
    result_queue: queue.Queue,
) -> None:
    api_key = os.environ.get("ANTHROPIC_API_KEY")

    def _worker():
        name = get_or_create_name_sync(
            session_id, project_dir, first_user_text, api_key
        )
        result_queue.put((session_id, name))

    threading.Thread(target=_worker, daemon=True).start()


def _call_haiku_rest(user_msg: str, api_key: str) -> str | None:
    try:
        import requests

        resp = requests.post(
            API_URL,
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": NAMING_MODEL,
                "max_tokens": MAX_TOKENS,
                "system": SYSTEM_PROMPT,
                "messages": [{"role": "user", "content": user_msg}],
            },
            timeout=5,
        )
        if resp.status_code == 200:
            data = resp.json()
            content = data.get("content", [])
            if content and isinstance(content[0], dict):
                return content[0].get("text", "").strip()
    except Exception:
        pass
    return None


def _project_basename(path: str) -> str:
    if not path:
        return "unknown"
    return Path(path).name or "unknown"


def _sanitize(name: str) -> str:
    import re
    name = name.strip().lower()
    name = re.sub(r"[^a-z0-9\-]", "-", name)
    name = re.sub(r"-+", "-", name).strip("-")
    return name[:40]
