"""Run the scan and add one line of news for each candidate (read-only).

Never places orders and never gives an opinion on the trade.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone

from rules_loader import DESK_DIR, load_rules
from scan import fetch_live_bars, load_prices_csv, load_tickers, print_table, scan
from bankroll import compute_state, initialize_ledger, load_open_trades, short_lines


def latest_news_line(symbol: str) -> str:
    """One short line from Alpaca news, or a note if none is available."""
    try:
        from alpaca_client import data_get

        payload = data_get(
            "/v1beta1/news",
            {"symbols": symbol, "limit": 1, "include_content": "false"},
        )
    except SystemExit:
        return "news unavailable"
    items = payload.get("news") or payload.get("feed") or []
    if not items:
        return "no recent news"
    item = items[0]
    headline = (item.get("headline") or item.get("title") or "").strip()
    created = str(item.get("created_at") or item.get("updated_at") or "")[:10]
    headline_l = headline.lower()
    if "earnings" in headline_l:
        return f"{created} earnings-related: {headline[:160]}"
    return f"{created} {headline[:180]}".strip()


def main() -> None:
    parser = argparse.ArgumentParser(description="Scan plus one line of news per candidate.")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--date")
    args = parser.parse_args()
    rules = load_rules()
    rule = rules["entry_rule"]
    if args.live:
        by_symbol = fetch_live_bars(load_tickers())
        as_of = None
    else:
        path = DESK_DIR / "prices.csv"
        if not path.exists():
            raise SystemExit("prices.csv is missing. Run python3 get_prices.py first, or use --live.")
        by_symbol = load_prices_csv(path)
        as_of = args.date
    rows = scan(by_symbol, rule, as_of, rules)
    print_table(rows, rule)
    starting = rules.get("bankroll_usd") if rules.get("bankroll_usd") is not None else 100.0
    state = compute_state(
        rules=rules,
        trades=load_open_trades(),
        ledger=initialize_ledger(starting_usd=starting),
    )
    print()
    print("Candidate sizing (virtual desk bankroll; Alpaca balance not used):")
    for line in short_lines(state):
        print("  " + line)
    if not rows:
        return
    print("\nNews (one line each, no opinion):")
    for row in rows:
        line = latest_news_line(row["symbol"])
        print(f"  {row['symbol']}: {line}")


if __name__ == "__main__":
    main()
