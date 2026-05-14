from __future__ import annotations

import json
import queue
import sys
from datetime import datetime, timezone
from pathlib import Path

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import Footer, Header, Static

from backfill import parse_jsonl_file, _parse_timestamp
from data_store import DataStore, HookEntry, TokenSnapshot
from panels.chart import ChartPanel
from panels.daily import DailyPanel
from panels.gauge import GaugePanel, compute_gauge_max, compute_aggregate_burn_rate
from panels.sessions import SessionRow, SessionsPanel
from pricing import cost_for_tokens, model_key
from session_namer import get_cached_name, request_name_async

CLAUDE_DIR = Path("~/.claude").expanduser()
HOOK_LOG = CLAUDE_DIR / "usage-log.jsonl"
PROJECTS_DIR = CLAUDE_DIR / "projects"


class ClaudeUsageApp(App):
    CSS_PATH = Path(__file__).parent / "app.tcss"

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("s", "toggle_split", "Toggle I/O split"),
    ]

    def __init__(self, store: DataStore) -> None:
        super().__init__()
        self.store = store
        self._hook_file_pos = 0
        self._jsonl_mtimes: dict[Path, float] = {}
        self._naming_queue: queue.Queue = queue.Queue()
        self._named_sessions: set[str] = set()
        self._gauge_max: float = 150.0

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield ChartPanel(id="chart-panel")
        from textual.containers import Horizontal, Vertical
        with Horizontal(id="bottom"):
            with Vertical(id="left-col"):
                yield GaugePanel(id="gauge-panel")
                yield DailyPanel(id="daily-panel")
            yield SessionsPanel(id="sessions-panel")
        yield Footer()

    def on_mount(self) -> None:
        self._gauge_max = compute_gauge_max(self.store)

        for sid, session in list(self.store.sessions.items()):
            cached = get_cached_name(sid)
            if cached:
                session.display_name = cached
            # Only attempt naming if we have real user content
            if session.first_user_text:
                self._named_sessions.add(sid)
                request_name_async(
                    sid, session.project_dir, session.first_user_text, self._naming_queue
                )

        if HOOK_LOG.exists():
            self._hook_file_pos = HOOK_LOG.stat().st_size

        self._refresh_all_panels()

        self.set_interval(2, self._poll_hook_log)
        self.set_interval(10, self._poll_jsonl_dirs)
        self.set_interval(1, self._refresh_all_panels)

    def action_toggle_split(self) -> None:
        self.query_one(ChartPanel).toggle_split()

    def on_session_row_selected(self, message: "SessionRow.Selected") -> None:
        chart = self.query_one(ChartPanel)
        sessions_panel = self.query_one(SessionsPanel)
        new_hl = None if chart.highlighted_session == message.session_id else message.session_id
        chart.highlighted_session = new_hl
        sessions_panel.set_highlighted(new_hl)

    def _refresh_all_panels(self) -> None:
        self._drain_naming_queue()
        agg_rate = compute_aggregate_burn_rate(self.store)
        self.query_one(GaugePanel).update_rate(agg_rate, self._gauge_max)
        self.query_one(SessionsPanel).refresh_sessions(self.store)
        self.query_one(ChartPanel).update_store(self.store)
        self.query_one(DailyPanel).refresh_daily(self.store)

    def _drain_naming_queue(self) -> None:
        try:
            while True:
                session_id, name = self._naming_queue.get_nowait()
                if session_id in self.store.sessions:
                    self.store.sessions[session_id].display_name = name
        except queue.Empty:
            pass

    def _poll_hook_log(self) -> None:
        if not HOOK_LOG.exists():
            return

        try:
            file_size = HOOK_LOG.stat().st_size
        except OSError:
            return

        if file_size < self._hook_file_pos:
            self._hook_file_pos = 0

        if file_size == self._hook_file_pos:
            return

        try:
            with open(HOOK_LOG, "rb") as f:
                f.seek(self._hook_file_pos)
                new_bytes = f.read()
                self._hook_file_pos = f.tell()
        except OSError:
            return

        for raw_line in new_bytes.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                entry = _parse_hook_line(line.decode("utf-8", errors="replace"))
                if entry:
                    self.store.add_hook_entry(entry)
                    self._maybe_name_from_hook(entry)
            except Exception:
                pass

    def _maybe_name_from_hook(self, entry: HookEntry) -> None:
        sid = entry.session_id
        session = self.store.sessions.get(sid)
        if session is None:
            return

        # Try to read first_user_text from the transcript (fast: stops at first user line)
        if session.first_user_text is None and entry.transcript_path:
            first_text = _read_first_user_text(entry.transcript_path)
            if first_text:
                session.first_user_text = first_text

        # Don't attempt naming until the user has actually sent their first message
        if not session.first_user_text:
            return

        # Always re-queue once we have content; session_namer handles cache/retry logic
        self._named_sessions.add(sid)
        request_name_async(
            sid,
            entry.cwd or session.project_dir,
            session.first_user_text,
            self._naming_queue,
        )

    def _poll_jsonl_dirs(self) -> None:
        if not PROJECTS_DIR.exists():
            return

        for jsonl_path in PROJECTS_DIR.glob("**/*.jsonl"):
            try:
                mtime = jsonl_path.stat().st_mtime
            except OSError:
                continue

            if self._jsonl_mtimes.get(jsonl_path) == mtime:
                continue
            self._jsonl_mtimes[jsonl_path] = mtime

            snapshots, meta = parse_jsonl_file(jsonl_path)
            for snap in snapshots:
                cwd = meta.get(f"_cwd_{snap.session_id}") or str(jsonl_path.parent)
                session = self.store.get_or_create_session(snap.session_id, cwd)
                user_text = meta.get(snap.session_id)
                if session.first_user_text is None and user_text:
                    session.first_user_text = user_text
                self.store.add_snapshot(snap)

            for sid in {s.session_id for s in snapshots}:
                cwd = meta.get(f"_cwd_{sid}", str(jsonl_path.parent))
                session = self.store.sessions.get(sid)
                if session and session.first_user_text and sid not in self._named_sessions:
                    self._named_sessions.add(sid)
                    request_name_async(sid, cwd, session.first_user_text, self._naming_queue)


def _read_first_user_text(transcript_path: str) -> str | None:
    """Read the first user message from a JSONL transcript file."""
    path = Path(transcript_path)
    if not path.exists():
        # Claude Code sometimes uses forward slashes on Windows
        path = Path(transcript_path.replace("/", "\\"))
        if not path.exists():
            return None
    try:
        with open(path, "rb") as f:
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw.decode("utf-8", errors="replace"))
                    if obj.get("type") != "user":
                        continue
                    msg = obj.get("message", {})
                    content = msg.get("content", "")
                    if isinstance(content, str) and content.strip():
                        return content.strip()[:300]
                    if isinstance(content, list):
                        for block in content:
                            if isinstance(block, dict) and block.get("type") == "text":
                                text = block.get("text", "").strip()
                                if text:
                                    return text[:300]
                except (json.JSONDecodeError, UnicodeDecodeError):
                    pass
    except OSError:
        pass
    return None


def _parse_hook_line(line: str) -> HookEntry | None:
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None

    session_id = obj.get("session_id")
    if not session_id:
        return None

    ts = _parse_timestamp(obj.get("_ts", ""))
    cost_obj = obj.get("cost") or {}
    ctx = obj.get("context_window") or {}
    current = ctx.get("current_usage")
    model_obj = obj.get("model") or {}
    model_id = model_obj.get("id") if isinstance(model_obj, dict) else ""

    return HookEntry(
        timestamp=ts,
        session_id=session_id,
        transcript_path=obj.get("transcript_path", ""),
        cwd=obj.get("cwd", ""),
        model_id=model_id or "",
        total_cost_usd=float(cost_obj.get("total_cost_usd", 0)),
        total_duration_ms=int(cost_obj.get("total_duration_ms", 0)),
        total_input_tokens=int(ctx.get("total_input_tokens", 0)),
        total_output_tokens=int(ctx.get("total_output_tokens", 0)),
        current_input_tokens=int(current["input_tokens"]) if current else None,
        current_output_tokens=int(current["output_tokens"]) if current else None,
        current_cache_creation=int(current.get("cache_creation_input_tokens", 0)) if current else None,
        current_cache_read=int(current.get("cache_read_input_tokens", 0)) if current else None,
    )
