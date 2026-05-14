from __future__ import annotations

import math
from datetime import datetime
from typing import TYPE_CHECKING

from rich.text import Text
from textual.reactive import reactive
from textual.widget import Widget

if TYPE_CHECKING:
    from data_store import BucketData, DataStore

UNICODE_BLOCKS = " ▁▂▃▄▅▆▇█"
YAXIS_W = 9  # "$12.50  " + trailing space

SPLIT_INPUT_COLORS = [
    "#1A7AB0", "#1245CC", "#5A42CC", "#2A1E7A",
    "#5C1512", "#8A3A12", "#A87B06", "#D4B840",
    "#0A9078", "#064A32", "#A03070", "#558A12",
    "#B03530", "#3AAABB", "#8055CC", "#907030",
]
SPLIT_OUTPUT_COLORS = [
    "#7DDBFF", "#6FA8FF", "#C4AEFF", "#8B72E8",
    "#E05050", "#FF8C4A", "#FFD040", "#FFF0B0",
    "#50FFD0", "#40CCA0", "#FF90CC", "#CCFF60",
    "#FF9090", "#A0F0FF", "#E0A0FF", "#F0D090",
]


def _heckbert_interval(data_range: float, target_ticks: int = 9) -> float:
    if data_range <= 0:
        return 0.01
    raw = data_range / target_ticks
    exp = math.floor(math.log10(raw))
    magnitude = 10 ** exp
    fraction = raw / magnitude
    for nice in (1.0, 2.0, 2.5, 5.0, 10.0):
        if fraction <= nice:
            return nice * magnitude
    return 10.0 * magnitude


def _heckbert_ticks(max_val: float, target_ticks: int = 9) -> list[float]:
    if max_val <= 0:
        return [0.0]
    interval = _heckbert_interval(max_val, target_ticks)
    ticks: list[float] = []
    v = 0.0
    while v <= max_val * 1.001:
        ticks.append(round(v, 10))
        v += interval
    return ticks


def _fmt_time(dt: datetime) -> str:
    local = dt.astimezone()
    h = local.hour % 12 or 12
    m = local.minute
    ampm = "a" if local.hour < 12 else "p"
    return f"{h}:{m:02d}{ampm}"


class ChartPanel(Widget):
    DEFAULT_CSS = """
    ChartPanel {
        height: 100%;
        padding: 0 1;
    }
    """

    highlighted_session: reactive[str | None] = reactive(None)

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._split_mode = False
        self._store: DataStore | None = None

    def watch_highlighted_session(self, _: str | None) -> None:
        self.refresh()

    def toggle_split(self) -> None:
        self._split_mode = not self._split_mode
        self.refresh()

    @property
    def split_mode(self) -> bool:
        return self._split_mode

    def update_store(self, store: DataStore) -> None:
        self._store = store
        self.refresh()

    def render(self) -> Text:
        if self._store is None:
            return Text("No data yet…")

        width = self.size.width
        height = self.size.height

        if width < 20:
            return Text("Terminal too narrow")

        bar_area = width - YAXIS_W
        if bar_area < 1:
            return Text("")

        # Bucket resolution: 30-min for wide charts, 60-min otherwise
        bucket_min = 30 if bar_area >= 60 else 60
        all_buckets = self._store.get_buckets(window_hours=12, bucket_minutes=bucket_min)

        # Filter to buckets with non-zero cost (compress empty stretches)
        if self._split_mode:
            active_buckets = [
                b for b in all_buckets
                if sum(b.input_costs_by_session.values()) + sum(b.output_costs_by_session.values()) > 0
            ]
        else:
            active_buckets = [b for b in all_buckets if sum(b.costs_by_session.values()) > 0]

        if not active_buckets:
            return Text("No cost data in last 12h — run a prompt to see data here.")

        # Bar sizing: allocate space from active buckets, cap to avoid absurd widths
        n_active = len(active_buckets)
        bar_unit = min(8, max(2, bar_area // n_active))
        GAP_W = 1 if bar_unit >= 3 else 0
        BAR_W = bar_unit - GAP_W

        n_display = min(n_active, bar_area // bar_unit)
        buckets = active_buckets[-n_display:]

        # Color maps
        sessions_ordered = sorted(self._store.sessions.values(), key=lambda s: s.session_id)
        color_map: dict[str, str] = {s.session_id: s.color for s in sessions_ordered}
        split_in_map: dict[str, str] = {
            s.session_id: SPLIT_INPUT_COLORS[i % len(SPLIT_INPUT_COLORS)]
            for i, s in enumerate(sessions_ordered)
        }
        split_out_map: dict[str, str] = {
            s.session_id: SPLIT_OUTPUT_COLORS[i % len(SPLIT_OUTPUT_COLORS)]
            for i, s in enumerate(sessions_ordered)
        }

        if self._split_mode:
            max_cost = max(
                sum(b.input_costs_by_session.values()) + sum(b.output_costs_by_session.values())
                for b in buckets
            )
        else:
            max_cost = max(sum(b.costs_by_session.values()) for b in buckets)

        if max_cost == 0.0:
            return Text("No cost data in last 12h — run a prompt to see data here.")

        # Row layout: 1 title + chart_height bars + 1 separator + 1 labels = height
        chart_height = max(2, height - 3)

        # Y-axis ticks via Heckbert nice numbers, targeting ~8 ticks
        target_ticks = min(8, max(3, chart_height // 2))
        ticks = _heckbert_ticks(max_cost, target_ticks)
        tick_row_map: dict[int, float] = {}
        for tv in ticks:
            row = round((tv / max_cost) * (chart_height - 1))
            row = min(row, chart_height - 1)
            tick_row_map[row] = tv

        # Build bar columns
        columns: list[list[tuple[str, str | None, bool]]] = []
        for bucket in buckets:
            if self._split_mode:
                col = _col_split(bucket, max_cost, chart_height)
            else:
                col = _col_normal(bucket.costs_by_session, max_cost, chart_height)
            columns.append(col)

        result = Text()

        # Y-axis title row
        result.append(f"{'Cost ($)':>8} ", style="dim")
        result.append("\n")

        # Chart rows top → bottom
        for row_idx in range(chart_height - 1, -1, -1):
            if row_idx in tick_row_map:
                tv = tick_row_map[row_idx]
                label = f"${tv:.2f}"
                result.append(f"{label:>8} ", style="dim")
            else:
                result.append(" " * YAXIS_W)

            is_tick_row = row_idx in tick_row_map

            for col in columns:
                char, sid, is_output = col[row_idx]
                if char == " " or sid is None:
                    if is_tick_row:
                        result.append("─" * BAR_W, style="#383838")
                    else:
                        result.append(" " * BAR_W)
                    if GAP_W:
                        result.append(" " * GAP_W)
                else:
                    if self._split_mode:
                        base_color = split_out_map.get(sid, "#ffffff") if is_output else split_in_map.get(sid, "#888888")
                    else:
                        base_color = color_map.get(sid, "#ffffff")
                    hl = self.highlighted_session
                    style = f"dim {base_color}" if (hl is not None and hl != sid) else base_color
                    result.append(char * BAR_W, style=style)
                    if GAP_W:
                        result.append(" " * GAP_W)

            result.append("\n")

        # X-axis separator
        sep_width = YAXIS_W + n_display * bar_unit
        result.append("─" * sep_width + "\n", style="dim")

        # X-axis time labels (AM/PM, snapped to round times)
        label_interval = max(1, n_display // 6)
        axis = [" "] * sep_width
        for i, bucket in enumerate(buckets):
            if i % label_interval == 0:
                label = _fmt_time(bucket.start_time)
                pos = YAXIS_W + i * bar_unit
                for j, c in enumerate(label):
                    if pos + j < len(axis):
                        axis[pos + j] = c
        result.append("".join(axis) + "\n", style="dim")

        return result


def _col_normal(
    costs: dict[str, float],
    max_cost: float,
    height: int,
) -> list[tuple[str, str | None, bool]]:
    if not costs or max_cost == 0:
        return [(" ", None, False)] * height

    total = sum(costs.values())
    if total == 0:
        return [(" ", None, False)] * height

    fill_h = (total / max_cost) * height
    result: list[tuple[str, str | None, bool]] = []

    # Highest cost in this bucket → bottom of bar (stable baseline)
    for sid, cost in sorted(costs.items(), key=lambda x: x[1], reverse=True):
        seg_h = (cost / total) * fill_h
        full = int(seg_h)
        frac = seg_h - full
        result.extend([("█", sid, False)] * full)
        if frac > 0.08 and len(result) < height:
            result.append((UNICODE_BLOCKS[max(1, round(frac * 8))], sid, False))

    while len(result) < height:
        result.append((" ", None, False))
    return result[:height]


def _col_split(
    bucket: BucketData,
    max_cost: float,
    height: int,
) -> list[tuple[str, str | None, bool]]:
    if max_cost == 0:
        return [(" ", None, False)] * height

    all_sids = set(bucket.input_costs_by_session) | set(bucket.output_costs_by_session)
    total = sum(
        bucket.input_costs_by_session.get(sid, 0) + bucket.output_costs_by_session.get(sid, 0)
        for sid in all_sids
    )
    if total == 0:
        return [(" ", None, False)] * height

    fill_h = (total / max_cost) * height
    result: list[tuple[str, str | None, bool]] = []

    for sid in sorted(all_sids, key=lambda s: (
        bucket.input_costs_by_session.get(s, 0) + bucket.output_costs_by_session.get(s, 0)
    ), reverse=True):
        ic = bucket.input_costs_by_session.get(sid, 0)
        oc = bucket.output_costs_by_session.get(sid, 0)
        seg_total = ic + oc
        if seg_total == 0:
            continue
        seg_h = (seg_total / total) * fill_h
        in_h = (ic / seg_total) * seg_h
        out_h = seg_h - in_h

        for h_val, is_out in [(out_h, True), (in_h, False)]:
            full = int(h_val)
            frac = h_val - full
            result.extend([("█", sid, is_out)] * full)
            if frac > 0.08 and len(result) < height:
                result.append((UNICODE_BLOCKS[max(1, round(frac * 8))], sid, is_out))

    while len(result) < height:
        result.append((" ", None, False))
    return result[:height]
