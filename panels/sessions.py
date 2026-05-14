from __future__ import annotations

from datetime import datetime, timedelta, timezone

_RECENT_HOURS = 24  # sessions active within this window are considered "open"

from textual.app import ComposeResult
from textual.message import Message
from textual.widgets import Label, Static
from textual.widget import Widget

from data_store import DataStore, Session


def compute_session_burn_rate(session: Session) -> float:
    """Rolling 5-min burn rate for one session, extrapolated to $/hr."""
    now = datetime.now(tz=timezone.utc)
    window_start = now - timedelta(minutes=5)
    total = 0.0
    for snap in session.snapshots:
        ts = snap.timestamp
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if ts >= window_start:
            total += snap.cost_usd
    return (total / 5.0) * 60.0


def get_activity_state(session: Session) -> str:
    """Returns 'active' (≤60s), 'idle' (≤600s), or 'dormant' (>600s)."""
    if session.last_seen is None:
        return "dormant"
    now = datetime.now(tz=timezone.utc)
    ts = session.last_seen
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    age = (now - ts).total_seconds()
    if age <= 60:
        return "active"
    if age <= 600:
        return "idle"
    return "dormant"


class SessionRow(Static):
    DEFAULT_CSS = """
    SessionRow {
        height: auto;
        padding: 0 1;
        border-bottom: dashed $surface-lighten-2;
    }
    SessionRow:hover {
        background: $surface-lighten-1;
    }
    SessionRow.selected {
        background: $accent 15%;
        border-left: solid $accent;
        padding-left: 0;
    }
    SessionRow.dormant {
        opacity: 60%;
    }
    """

    class Selected(Message):
        def __init__(self, session_id: str) -> None:
            self.session_id = session_id
            super().__init__()

    def __init__(self, session: Session, burn_rate: float, activity: str) -> None:
        super().__init__()
        self._session = session
        self._burn_rate = burn_rate
        self._activity = activity

    def render(self) -> str:
        s = self._session
        activity = self._activity
        is_dormant = activity == "dormant"

        dot = "●" if activity == "active" else "○"
        is_selected = "selected" in self.classes
        indicator = "▶ " if is_selected else "  "
        name = s.display_name[:15]
        cost = f"${s.total_cost:.3f}"
        approx = "~" if any(snap.approximate for snap in s.snapshots) else " "

        if activity == "active" and self._burn_rate >= 0.01:
            rate_str = f"[green]↑ ${self._burn_rate:.0f}/hr[/]"
        elif activity == "idle":
            rate_str = "[dim]— idle[/]"
        else:
            rate_str = ""

        color = s.color
        tokens = f"in:{_fmt(s.total_input_tokens)} out:{_fmt(s.total_output_tokens)}"

        line1 = (
            f"[{color}]{dot}[/]{indicator}"
            f"[{color}]{name:<15}[/] "
            f"{approx}{cost:>8}"
            + (f"  {rate_str}" if rate_str else "")
        )
        return f"{line1}\n   [dim]{tokens}[/]"

    def on_mount(self) -> None:
        if self._activity == "dormant":
            self.add_class("dormant")

    def on_click(self) -> None:
        self.post_message(self.Selected(self._session.session_id))


class SessionsPanel(Widget):
    DEFAULT_CSS = """
    SessionsPanel {
        height: 100%;
        overflow-y: auto;
    }
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._highlighted_id: str | None = None

    def compose(self) -> ComposeResult:
        yield Label("[bold]Sessions[/bold]", id="sessions-title")

    def refresh_sessions(self, store: DataStore) -> None:
        for row in self.query(SessionRow):
            row.remove()

        # Only show sessions that look like open terminal tabs:
        # - had hook entries (hook fired = Claude Code process was running), OR
        # - had JSONL activity within the last 24 hours (covers when hook not yet active)
        cutoff = datetime.now(tz=timezone.utc) - timedelta(hours=_RECENT_HOURS)
        visible = [
            s for s in store.sessions.values()
            if s.session_id in store.hook_session_ids
            or (
                s.last_seen is not None
                and (s.last_seen if s.last_seen.tzinfo else s.last_seen.replace(tzinfo=timezone.utc))
                >= cutoff
            )
        ]

        if not visible:
            self.mount(Static("[dim]No active sessions yet.[/]\n[dim]Run a Claude Code prompt to start tracking.[/]", id="no-sessions"))
            return

        # Remove empty-state label if sessions appear
        for w in self.query("#no-sessions"):
            w.remove()

        _ACTIVITY_ORDER = {"active": 0, "idle": 1, "dormant": 2}
        sessions = sorted(
            visible,
            key=lambda s: (
                _ACTIVITY_ORDER[get_activity_state(s)],
                -(s.last_seen.timestamp() if s.last_seen else 0),
            ),
        )

        for session in sessions:
            rate = compute_session_burn_rate(session)
            activity = get_activity_state(session)
            row = SessionRow(session, burn_rate=rate, activity=activity)
            if session.session_id == self._highlighted_id:
                row.add_class("selected")
            self.mount(row)

    def set_highlighted(self, session_id: str | None) -> None:
        self._highlighted_id = session_id
        for row in self.query(SessionRow):
            if session_id and row._session.session_id == session_id:
                row.add_class("selected")
            else:
                row.remove_class("selected")


def _fmt(n: int) -> str:
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n/1_000:.1f}K"
    return str(n)
