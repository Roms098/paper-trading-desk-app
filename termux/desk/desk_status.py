#!/usr/bin/env python3
"""Show the virtual desk bankroll and the Alpaca paper account.

GET only. Never places, cancels, or modifies orders.
Alpaca paper balances are shown for context and are not used for sizing.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from bankroll import (
    compute_state,
    enrich_trades_from_alpaca,
    fetch_alpaca_snapshot,
    format_report,
    initialize_ledger,
    load_open_trades,
    record_over_allocation_event,
)
from rules_loader import load_rules

MANILA = ZoneInfo("Asia/Manila")


def main() -> None:
    now = datetime.now(MANILA).strftime("%Y-%m-%d %H:%M Asia/Manila (UTC+8)")
    print(f"Desk status — {now}")
    print("Paper trading only. GET-only check; no orders placed, cancelled, or modified.")
    print()

    rules = load_rules()
    starting = rules.get("bankroll_usd") if rules.get("bankroll_usd") is not None else 100.0
    ledger = initialize_ledger(starting_usd=starting)
    trades = load_open_trades()
    # Overlay fill fields from a GET of each order. Skip quietly if a GET fails.
    trades = enrich_trades_from_alpaca(trades)
    state = compute_state(rules=rules, trades=trades, ledger=ledger)
    record_over_allocation_event(state, ledger)

    alpaca = None
    try:
        alpaca = fetch_alpaca_snapshot()
    except SystemExit as exc:
        alpaca = {"error": str(exc)}

    print(format_report(state, alpaca))


if __name__ == "__main__":
    main()
