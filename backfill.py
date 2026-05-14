from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from data_store import DataStore, TokenSnapshot
from pricing import cost_for_tokens, model_key


def seed_hook_session_ids(hook_log: Path, store: DataStore, hours: int = 24) -> None:
    """Pre-populate store.hook_session_ids from entries in the last N hours.

    The hook only fires for running Claude Code processes, so any session ID
    that appears in the hook log within the window corresponds to a terminal
    that was (or is) open.
    """
    if not hook_log.exists():
        return
    since = datetime.now(tz=timezone.utc) - timedelta(hours=hours)
    try:
        content = hook_log.read_bytes()
    except OSError:
        return
    for raw in content.splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw.decode("utf-8", errors="replace"))
            sid = obj.get("session_id")
            if not sid:
                continue
            ts = _parse_timestamp(obj.get("_ts", ""))
            if ts >= since:
                store.hook_session_ids.add(sid)
        except Exception:
            continue


def backfill_all(claude_dir: Path, store: DataStore) -> int:
    projects_dir = claude_dir / "projects"
    if not projects_dir.exists():
        return 0

    count = 0
    for jsonl_path in projects_dir.glob("**/*.jsonl"):
        snapshots, meta = parse_jsonl_file(jsonl_path)
        for snap in snapshots:
            cwd = meta.get(f"_cwd_{snap.session_id}") or str(jsonl_path.parent)
            session = store.get_or_create_session(snap.session_id, cwd)
            user_text = meta.get(snap.session_id)
            if session.first_user_text is None and user_text:
                session.first_user_text = user_text
            if store.add_snapshot(snap):
                count += 1

    return count


def parse_jsonl_file(
    path: Path,
) -> tuple[list[TokenSnapshot], dict[str, str]]:
    snapshots: list[TokenSnapshot] = []
    # Maps session_id → last seen snapshot per (session_id, parent_uuid)
    pending: dict[tuple[str, str], TokenSnapshot] = {}
    first_user_texts: dict[str, str] = {}
    cwd_by_session: dict[str, str] = {}

    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return [], {}

    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue

        msg_type = obj.get("type")
        session_id = obj.get("sessionId") or obj.get("session_id")
        if not session_id:
            continue

        cwd = obj.get("cwd", "")
        if cwd and session_id not in cwd_by_session:
            cwd_by_session[session_id] = cwd

        if msg_type == "user" and session_id not in first_user_texts:
            text = _extract_user_text(obj)
            if text:
                first_user_texts[session_id] = text[:300]

        if msg_type != "assistant":
            continue

        message = obj.get("message", {})
        usage = message.get("usage")
        if not usage:
            continue

        parent_uuid = obj.get("parentUuid") or obj.get("parent_uuid") or ""
        raw_model = message.get("model") or obj.get("model")
        norm_model = model_key(raw_model)

        raw_ts = obj.get("timestamp", "")
        ts = _parse_timestamp(raw_ts)

        input_tokens = int(usage.get("input_tokens", 0))
        output_tokens = int(usage.get("output_tokens", 0))
        cache_creation = int(usage.get("cache_creation_input_tokens", 0))
        cache_read = int(usage.get("cache_read_input_tokens", 0))

        cost = cost_for_tokens(
            norm_model, input_tokens, output_tokens, cache_creation, cache_read
        )

        snap = TokenSnapshot(
            timestamp=ts,
            session_id=session_id,
            parent_uuid=parent_uuid,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_creation_tokens=cache_creation,
            cache_read_tokens=cache_read,
            model=norm_model,
            cost_usd=cost,
            source="backfill",
            approximate=True,
        )
        key = (session_id, parent_uuid)
        # Keep last-seen entry for each (session, parent_uuid) pair
        pending[key] = snap

    # Resolve cwd for snapshots from cwd_by_session
    # (already embedded in session creation in backfill_all)
    snapshots = list(pending.values())

    # Patch cwd into first_user_texts lookup so caller can set it
    # We return cwd info via a side-channel through snapshot.session_id → caller uses cwd_by_session
    # Attach cwd as metadata on first_user_texts dict (hacky but avoids extra return value)
    # Instead, return a combined dict keyed by session_id
    # We'll embed cwd into returned dict with a special key "_cwd_{sid}"
    for sid, cwd in cwd_by_session.items():
        first_user_texts[f"_cwd_{sid}"] = cwd

    return snapshots, first_user_texts


def _infer_project_dir(jsonl_path: Path, first_user_texts: str | None) -> str:
    # project_dir is stored alongside parsed snapshots; we pass it separately
    # Here we just return the encoded directory name as fallback
    return str(jsonl_path.parent)


def _extract_user_text(obj: dict) -> str:
    message = obj.get("message", {})
    content = message.get("content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
        return " ".join(parts)
    return ""


def _parse_timestamp(raw: str) -> datetime:
    if not raw:
        return datetime.now(tz=timezone.utc)
    try:
        # Handle Z suffix
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        now = datetime.now(tz=timezone.utc)
        # Clamp future timestamps
        if dt > now:
            dt = now
        return dt
    except ValueError:
        return datetime.now(tz=timezone.utc)
