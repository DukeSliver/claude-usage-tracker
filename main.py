from __future__ import annotations

import sys
from pathlib import Path


def main() -> None:
    claude_dir = Path("~/.claude").expanduser()

    # Phase 0: Bootstrap (idempotent)
    from bootstrap import bootstrap
    actions = bootstrap(claude_dir)
    if actions:
        print("\nSetup:")
        for action in actions:
            print(f"  • {action}")
        print()

    # Phase 1: Backfill historical JSONL data
    from data_store import DataStore
    store = DataStore()

    from backfill import backfill_all, seed_hook_session_ids
    count = backfill_all(claude_dir, store)
    seed_hook_session_ids(claude_dir / "usage-log.jsonl", store)
    if count:
        print(f"Loaded {count} historical snapshots (~estimated costs) from JSONL files.")
    else:
        print("No historical snapshots found. Waiting for live hook data…")

    session_count = len(store.sessions)
    if session_count:
        active = sum(1 for s in store.sessions.values() if s.is_active)
        print(f"Found {session_count} sessions ({active} active).\n")

    # Phase 2: Launch TUI
    from app import ClaudeUsageApp
    app = ClaudeUsageApp(store)
    app.run()


if __name__ == "__main__":
    main()
