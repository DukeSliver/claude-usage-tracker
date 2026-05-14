from __future__ import annotations

import math
from typing import TYPE_CHECKING

from rich.text import Text
from textual.widget import Widget

if TYPE_CHECKING:
    from data_store import DataStore

# Gradient stops: (pct, (R, G, B))
_GRADIENT = [
    (0.0, (0x22, 0xD3, 0xA7)),  # green
    (0.4, (0xEA, 0xAA, 0x08)),  # yellow
    (0.7, (0xBF, 0x53, 0x1A)),  # orange
    (1.0, (0xE8, 0x56, 0x4D)),  # red
]
_DIM_ARC = "#2c2c2c"
_BLOCK = "█"  # █


def _arc_color(pct: float) -> str:
    for i in range(len(_GRADIENT) - 1):
        p0, c0 = _GRADIENT[i]
        p1, c1 = _GRADIENT[i + 1]
        if pct <= p1:
            t = (pct - p0) / (p1 - p0) if p1 > p0 else 0.0
            t = max(0.0, min(1.0, t))
            r = round(c0[0] + t * (c1[0] - c0[0]))
            g = round(c0[1] + t * (c1[1] - c0[1]))
            b = round(c0[2] + t * (c1[2] - c0[2]))
            return f"#{r:02X}{g:02X}{b:02X}"
    r, g, b = _GRADIENT[-1][1]
    return f"#{r:02X}{g:02X}{b:02X}"


def compute_gauge_max(store: DataStore, default: float = 150.0) -> float:
    """95th percentile of hourly burn rates from past 7 days; default until enough data."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(tz=timezone.utc)
    window_start = now - timedelta(days=7)
    hourly: dict[int, float] = {}
    for session in store.sessions.values():
        for snap in session.snapshots:
            ts = snap.timestamp
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if ts < window_start:
                continue
            hour_key = int((ts - window_start).total_seconds() // 3600)
            hourly[hour_key] = hourly.get(hour_key, 0.0) + snap.cost_usd
    non_zero = sorted(v for v in hourly.values() if v > 0)
    if len(non_zero) < 5:
        return default
    p95_idx = min(int(len(non_zero) * 0.95), len(non_zero) - 1)
    return max(10.0, non_zero[p95_idx] * 1.1)


def compute_aggregate_burn_rate(store: DataStore) -> float:
    """Rolling 5-min window across all sessions, extrapolated to $/hr."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(tz=timezone.utc)
    window_start = now - timedelta(minutes=5)
    total = 0.0
    for session in store.sessions.values():
        for snap in session.snapshots:
            ts = snap.timestamp
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if ts >= window_start:
                total += snap.cost_usd
    return (total / 5.0) * 60.0


def _render_gauge(rate: float, gauge_max: float, W: int, H: int) -> Text:
    """Render semicircular burn-rate gauge into a W×H character grid."""
    if W < 10 or H < 4:
        label = f"${rate:.0f}/hr" if rate >= 1 else f"${rate:.2f}/hr"
        return Text(label)

    pct = min(1.0, max(0.0, rate / gauge_max)) if gauge_max > 0 else 0.0

    # Geometry — arc baseline sits 2 rows from the bottom (labels on last row)
    cx = W / 2.0
    cy = float(H - 2)
    r_outer = (W / 2.0) * 0.88
    r_inner = max(r_outer - 2.5, r_outer * 0.65)

    # Needle angle: 0% → θ=π (left), 100% → θ=0 (right)
    needle_angle = math.pi * (1.0 - pct)

    # Build W×H grid of (char, style)
    grid: list[list[tuple[str, str]]] = [[(" ", "") for _ in range(W)] for _ in range(H)]

    def put(row: int, col: int, ch: str, style: str) -> None:
        if 0 <= row < H and 0 <= col < W:
            grid[row][col] = (ch, style)

    # --- 1. Arc band: cell scan with aspect-ratio-corrected ellipse ---
    for yi in range(H - 1):  # skip label row
        dy_raw = cy - yi
        if dy_raw < 0:
            continue
        dy_eff = dy_raw * 2.0  # compensate for ~2:1 char height:width ratio
        for xi in range(W):
            dx = float(xi) - cx
            r2_out = (dx / r_outer) ** 2 + (dy_eff / r_outer) ** 2
            if r2_out > 1.02:
                continue
            r2_in = (dx / r_inner) ** 2 + (dy_eff / r_inner) ** 2
            if r2_in < 0.98:
                continue
            # Fill percentage at this cell: atan2 gives [0..π] for upper half
            angle = math.atan2(dy_eff, dx)
            cell_pct = 1.0 - angle / math.pi  # left→0.0, right→1.0
            if cell_pct <= pct:
                grid[yi][xi] = (_BLOCK, _arc_color(cell_pct))
            else:
                grid[yi][xi] = (_BLOCK, _DIM_ARC)

    # --- 2. Needle ---
    # Endpoint on inner arc boundary (aspect-ratio corrected)
    ne_x = cx + math.cos(needle_angle) * r_inner
    ne_y = cy - math.sin(needle_angle) * (r_inner / 2.0)
    n_steps = max(1, round(math.hypot(ne_x - cx, ne_y - cy)) + 2)
    for i in range(1, n_steps + 1):
        t = i / n_steps
        nx = cx + t * (ne_x - cx)
        ny = cy + t * (ne_y - cy)
        xi, yi = round(nx), round(ny)
        if 0 <= xi < W and 0 <= yi < H - 1 and grid[yi][xi][0] == " ":
            s = math.sin(needle_angle)
            c = math.cos(needle_angle)
            if abs(s) > 0.8:
                ch = "│"   # │ vertical
            elif abs(c) > 0.8:
                ch = "─"   # ─ horizontal
            elif c > 0:
                ch = "/"
            else:
                ch = "\\"
            grid[yi][xi] = (ch, "bold white")

    # --- 3. Center pivot dot ---
    put(round(cy), round(cx), "●", "white")  # ●

    # --- 4. Rate text (rendered last, overwrites needle if overlapping) ---
    if rate >= 100:
        amount = f"${rate:.0f}"
    elif rate >= 1:
        amount = f"${rate:.0f}"
    else:
        amount = f"${rate:.2f}"
    unit = "/hr"
    text_row = max(0, min(H - 3, round(cy) - 3))
    tx = max(0, round(cx - len(amount) / 2.0))
    for j, ch in enumerate(amount):
        put(text_row, tx + j, ch, "bold white")
    ux = max(0, round(cx - len(unit) / 2.0))
    for j, ch in enumerate(unit):
        put(text_row + 1, ux + j, ch, "dim")

    # --- 5. Bottom labels ---
    label_row = H - 1
    for j, ch in enumerate("$0"):
        put(label_row, j, ch, "dim #22D3A7")
    max_label = f"${gauge_max:.0f}"
    for j, ch in enumerate(max_label):
        put(label_row, W - len(max_label) + j, ch, "dim #E8564D")

    # --- Render grid → Rich Text ---
    result = Text()
    for ri, row in enumerate(grid):
        for ch, style in row:
            if style:
                result.append(ch, style=style)
            else:
                result.append(ch)
        result.append("\n")
    return result


class GaugePanel(Widget):
    DEFAULT_CSS = """
    GaugePanel {
        height: 100%;
    }
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._rate: float = 0.0
        self._gauge_max: float = 150.0

    def update_rate(self, rate: float, gauge_max: float) -> None:
        self._rate = rate
        self._gauge_max = max(gauge_max, 1.0)
        self.refresh()

    def render(self) -> Text:
        W = max(10, self.size.width)
        H = max(4, self.size.height)
        return _render_gauge(self._rate, self._gauge_max, W, H)
