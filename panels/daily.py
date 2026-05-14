from __future__ import annotations

from datetime import datetime, timedelta, timezone

from textual.app import ComposeResult
from textual.widget import Widget
from textual.widgets import Label, Sparkline, Static

from data_store import DataStore


def compute_day_start(now: datetime | None = None) -> datetime:
    if now is None:
        now = datetime.now()
    local = now.astimezone()
    base = local.replace(hour=7, minute=0, second=0, microsecond=0)
    if local.hour < 7:
        base -= timedelta(days=1)
    return base


class DailyPanel(Widget):
    DEFAULT_CSS = """
    DailyPanel {
        height: 100%;
        overflow-y: auto;
        padding: 0 1;
    }
    #daily-title {
        text-style: bold;
        margin-bottom: 1;
    }
    #daily-stats {
        margin-bottom: 1;
    }
    """

    def compose(self) -> ComposeResult:
        yield Label("Daily Summary", id="daily-title")
        yield Static("Loading…", id="daily-stats")
        yield Sparkline([], id="hourly-sparkline", summary_function=max)
        yield Label("", id="daily-window-label")

    def refresh_daily(self, store: DataStore) -> None:
        now = datetime.now()
        day_start = compute_day_start(now)
        stats = store.daily_stats(day_start)

        day_end = day_start + timedelta(hours=23, minutes=59, seconds=59)
        window_str = (
            f"{day_start.strftime('%b %d %H:%M')} –\n"
            f"{day_end.strftime('%b %d %H:%M')}"
        )

        cost = stats["total_cost"]
        inp = stats["input_tokens"]
        out = stats["output_tokens"]
        calls = stats["api_calls"]
        hourly = stats["hourly_costs"]

        lines = [
            f"[bold]Spend:[/]  [green]${cost:.4f}[/]",
            f"[bold]Input:[/]  {_fmt(inp)}",
            f"[bold]Output:[/] {_fmt(out)}",
            f"[bold]Calls:[/]  {calls}",
        ]
        self.query_one("#daily-stats", Static).update("\n".join(lines))
        self.query_one("#daily-window-label", Label).update(f"[dim]{window_str}[/]")

        sparkline = self.query_one("#hourly-sparkline", Sparkline)
        sparkline.data = hourly if hourly else [0.0]


def _fmt(n: int) -> str:
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n/1_000:.1f}K"
    return str(n)
