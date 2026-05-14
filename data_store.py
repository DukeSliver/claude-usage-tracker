from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from pricing import cost_for_tokens, model_key

SESSION_COLOR_CYCLE = [
    "#3CB7F0",  # Sky
    "#2970FF",  # Blue
    "#957BF9",  # Lavender
    "#4B369B",  # Indigo
    "#7B201A",  # Maroon
    "#BF531A",  # Rust
    "#EAAA08",  # Gold
    "#FEDF89",  # Butter
    "#18E0B0",  # Mint
    "#0B6B4F",  # Emerald
    "#F55FA0",  # Pink
    "#88B422",  # Olive
    "#E8564D",  # Coral
    "#75E6F0",  # Aqua
    "#C084FC",  # Orchid
    "#D4A054",  # Bronze
]


@dataclass
class TokenSnapshot:
    timestamp: datetime
    session_id: str
    parent_uuid: str
    input_tokens: int
    output_tokens: int
    cache_creation_tokens: int
    cache_read_tokens: int
    model: str
    cost_usd: float
    source: str       # "backfill" | "hook"
    approximate: bool


@dataclass
class HookEntry:
    timestamp: datetime
    session_id: str
    transcript_path: str
    cwd: str
    model_id: str
    total_cost_usd: float
    total_duration_ms: int
    total_input_tokens: int
    total_output_tokens: int
    current_input_tokens: int | None
    current_output_tokens: int | None
    current_cache_creation: int | None
    current_cache_read: int | None


@dataclass
class Session:
    session_id: str
    project_dir: str
    display_name: str
    color: str
    snapshots: list[TokenSnapshot] = field(default_factory=list)
    last_seen: datetime | None = None
    first_user_text: str | None = None

    @property
    def total_cost(self) -> float:
        return sum(s.cost_usd for s in self.snapshots)

    @property
    def total_input_tokens(self) -> int:
        return sum(s.input_tokens for s in self.snapshots)

    @property
    def total_output_tokens(self) -> int:
        return sum(s.output_tokens for s in self.snapshots)

    @property
    def total_api_calls(self) -> int:
        return len(self.snapshots)

    @property
    def is_active(self) -> bool:
        if self.last_seen is None:
            return False
        cutoff = datetime.now(tz=timezone.utc) - timedelta(seconds=30)
        ts = self.last_seen
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return ts >= cutoff


@dataclass
class BucketData:
    start_time: datetime
    costs_by_session: dict[str, float]
    input_costs_by_session: dict[str, float]
    output_costs_by_session: dict[str, float]
    all_approximate: bool


class DataStore:
    def __init__(self) -> None:
        self.sessions: dict[str, Session] = {}
        self.hook_entries: list[HookEntry] = []
        self._seen_pairs: set[tuple[str, str]] = set()
        self._color_counter = 0
        self.hook_session_ids: set[str] = set()  # sessions seen in hook log

    def assign_color(self, session_id: str) -> str:
        color = SESSION_COLOR_CYCLE[self._color_counter % len(SESSION_COLOR_CYCLE)]
        self._color_counter += 1
        return color

    def get_or_create_session(
        self, session_id: str, project_dir: str, display_name: str | None = None
    ) -> Session:
        if session_id not in self.sessions:
            name = display_name or f"{_basename(project_dir)}-{session_id[:6]}"
            color = self.assign_color(session_id)
            self.sessions[session_id] = Session(
                session_id=session_id,
                project_dir=project_dir,
                display_name=name,
                color=color,
            )
        return self.sessions[session_id]

    def add_snapshot(self, snap: TokenSnapshot) -> bool:
        key = (snap.session_id, snap.parent_uuid)
        if key in self._seen_pairs:
            return False
        self._seen_pairs.add(key)
        session = self.sessions.get(snap.session_id)
        if session is None:
            return False
        session.snapshots.append(snap)
        ts = snap.timestamp
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if session.last_seen is None or ts > session.last_seen:
            session.last_seen = ts
        return True

    def add_hook_entry(self, entry: HookEntry) -> None:
        self.hook_entries.append(entry)
        self.hook_session_ids.add(entry.session_id)
        session = self.get_or_create_session(
            entry.session_id, entry.cwd
        )
        ts = entry.timestamp
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if session.last_seen is None or ts > session.last_seen:
            session.last_seen = ts

    def get_buckets(
        self,
        window_hours: int = 12,
        bucket_minutes: int = 30,
    ) -> list[BucketData]:
        import math as _math
        now = datetime.now(tz=timezone.utc)
        # Snap window end up to the next bucket boundary so labels land on clean times
        bucket_secs = bucket_minutes * 60
        snapped_epoch = _math.ceil(now.timestamp() / bucket_secs) * bucket_secs
        now = datetime.fromtimestamp(snapped_epoch, tz=timezone.utc)
        window_start = now - timedelta(hours=window_hours)
        n_buckets = (window_hours * 60) // bucket_minutes

        costs: list[dict[str, float]] = [{} for _ in range(n_buckets)]
        in_costs: list[dict[str, float]] = [{} for _ in range(n_buckets)]
        out_costs: list[dict[str, float]] = [{} for _ in range(n_buckets)]
        approx_flags: list[set[bool]] = [set() for _ in range(n_buckets)]

        for session in self.sessions.values():
            for snap in session.snapshots:
                ts = snap.timestamp
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                if ts < window_start:
                    continue
                elapsed = (ts - window_start).total_seconds()
                idx = int(elapsed / (bucket_minutes * 60))
                idx = min(idx, n_buckets - 1)
                sid = session.session_id
                costs[idx][sid] = costs[idx].get(sid, 0.0) + snap.cost_usd
                approx_flags[idx].add(snap.approximate)

                rates = _split_cost(snap)
                in_costs[idx][sid] = in_costs[idx].get(sid, 0.0) + rates[0]
                out_costs[idx][sid] = out_costs[idx].get(sid, 0.0) + rates[1]

        buckets: list[BucketData] = []
        for i in range(n_buckets):
            start = window_start + timedelta(minutes=i * bucket_minutes)
            buckets.append(
                BucketData(
                    start_time=start,
                    costs_by_session=costs[i],
                    input_costs_by_session=in_costs[i],
                    output_costs_by_session=out_costs[i],
                    all_approximate=bool(approx_flags[i]) and True not in approx_flags[i],
                )
            )
        return buckets

    def daily_stats(self, day_start: datetime) -> dict:
        day_end = day_start + timedelta(hours=23, minutes=59, seconds=59)
        if day_start.tzinfo is None:
            day_start = day_start.replace(tzinfo=timezone.utc)
        if day_end.tzinfo is None:
            day_end = day_end.replace(tzinfo=timezone.utc)

        total_cost = 0.0
        total_input = 0
        total_output = 0
        total_calls = 0
        hourly: dict[int, float] = {}

        for session in self.sessions.values():
            for snap in session.snapshots:
                ts = snap.timestamp
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                if ts < day_start or ts > day_end:
                    continue
                total_cost += snap.cost_usd
                total_input += snap.input_tokens
                total_output += snap.output_tokens
                total_calls += 1
                hour = int((ts - day_start).total_seconds() // 3600)
                hourly[hour] = hourly.get(hour, 0.0) + snap.cost_usd

        max_hour = max(hourly.keys(), default=0)
        hourly_list = [hourly.get(h, 0.0) for h in range(max_hour + 1)]

        return {
            "total_cost": total_cost,
            "input_tokens": total_input,
            "output_tokens": total_output,
            "api_calls": total_calls,
            "hourly_costs": hourly_list,
        }


def _basename(path: str) -> str:
    if not path:
        return "unknown"
    import os
    return os.path.basename(path.rstrip("/\\")) or "unknown"


def _split_cost(snap: TokenSnapshot) -> tuple[float, float]:
    from pricing import PRICING, model_key, CACHE_READ_MULT, CACHE_WRITE_MULT
    rates = PRICING.get(model_key(snap.model), PRICING["default"])
    r_in = rates["input"] / 1_000_000
    r_out = rates["output"] / 1_000_000
    input_cost = (
        snap.input_tokens * r_in
        + snap.cache_creation_tokens * r_in * CACHE_WRITE_MULT
        + snap.cache_read_tokens * r_in * CACHE_READ_MULT
    )
    output_cost = snap.output_tokens * r_out
    return input_cost, output_cost
