from __future__ import annotations

from textual.app import ComposeResult
from textual.message import Message
from textual.widgets import Label, Static
from textual.widget import Widget

from data_store import DataStore, Session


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
    """

    class Selected(Message):
        def __init__(self, session_id: str) -> None:
            self.session_id = session_id
            super().__init__()

    def __init__(self, session: Session) -> None:
        super().__init__()
        self._session = session

    def render(self) -> str:
        s = self._session
        dot = "●" if s.is_active else "○"
        is_selected = "selected" in self.classes
        indicator = "▶ " if is_selected else "  "
        name = s.display_name[:15]
        cost = f"${s.total_cost:.3f}"
        approx = "~" if any(snap.approximate for snap in s.snapshots) else " "
        tokens = f"in:{_fmt(s.total_input_tokens)} out:{_fmt(s.total_output_tokens)}"
        return (
            f"[{s.color}]{dot}[/]{indicator}[{s.color}]{name:<15}[/] {approx}{cost:>8}\n"
            f"   [dim]{tokens}[/]"
        )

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

        sessions = sorted(
            store.sessions.values(),
            key=lambda s: (not s.is_active, -(s.last_seen.timestamp() if s.last_seen else 0)),
        )

        for session in sessions:
            row = SessionRow(session)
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
