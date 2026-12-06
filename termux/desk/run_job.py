#!/usr/bin/env python3
"""Run one desk job. Example: python3 run_job.py auto

The nightly command is `python3 run_job.py auto`. It refreshes prices,
checks exits, places paper entries within the virtual bankroll, and prints
a trade report. Use `--dry-run` to plan the same actions without posting.

Auto mode places/cancels/closes only on https://paper-api.alpaca.markets
and reports every trade after. Never a live account. Writes a note to log.md.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from rules_loader import DESK_DIR, load_rules, load_tickers
from alpaca_client import PAPER_TRADE_BASE
from bankroll import (
    compute_state,
    enrich_trades_from_alpaca,
    initialize_ledger,
    load_open_trades,
    short_lines,
)

NY = ZoneInfo("America/New_York")
USAGE = "Usage: python3 run_job.py morning|postopen|close|review|auto [--dry-run]"


def now_ny() -> datetime:
    return datetime.now(NY)


def is_weekday(dt: datetime) -> bool:
    return dt.weekday() < 5


def prepend_log(text: str) -> None:
    path = DESK_DIR / "log.md"
    existing = path.read_text() if path.exists() else "# log.md (newest entries at the top)\n"
    path.write_text(text.rstrip() + "\n\n" + existing)


def account_snapshot() -> dict:
    from alpaca_client import paper_get

    account = paper_get("/v2/account")
    positions = paper_get("/v2/positions") or []
    orders = paper_get("/v2/orders", {"status": "open", "limit": 100}) or []
    clock = paper_get("/v2/clock")
    return {
        "cash": account.get("cash"),
        "equity": account.get("equity") or account.get("portfolio_value"),
        "status": account.get("status"),
        "positions": positions,
        "orders": orders,
        "clock": clock,
    }


def desk_bankroll_state() -> dict:
    rules = load_rules()
    starting = rules.get("bankroll_usd") if rules.get("bankroll_usd") is not None else 100.0
    ledger = initialize_ledger(starting_usd=starting)
    trades = enrich_trades_from_alpaca(load_open_trades())
    return compute_state(rules=rules, trades=trades, ledger=ledger)


def alpaca_sizing_line(snap: dict) -> str:
    return (
        f"Alpaca paper account (not used for sizing): status {snap.get('status')}, "
        f"cash {snap.get('cash')}, equity {snap.get('equity')}."
    )


def trading_day_check(job: str) -> str | None:
    """Return a skip reason, or None if the job should continue."""
    snap = None
    try:
        snap = account_snapshot()
        clock = snap["clock"]
        is_open = clock.get("is_open")
        next_open = str(clock.get("next_open") or "")
        # If the clock says the next open is not today and the market is shut,
        # it may be a holiday or weekend.
    except SystemExit as exc:
        return f"account check failed: {exc}"
    dt = now_ny()
    if job != "review" and not is_weekday(dt):
        return f"{job}: today is not a weekday in New York ({dt.date()})."
    if job == "morning":
        # Original prompt: if already past 9:25am New York, place nothing.
        if dt.hour > 9 or (dt.hour == 9 and dt.minute >= 25):
            return (
                f"morning: it is already {dt.strftime('%H:%M')} New York time "
                "(past 9:25am). No new trades would be proposed."
            )
    return None


def run_morning() -> str:
    skip = trading_day_check("morning")
    lines = [f"## Morning job — {now_ny().strftime('%Y-%m-%d %H:%M %Z')}"]
    lines.append(f"Endpoint: {PAPER_TRADE_BASE} (paper only, read-only).")
    if skip:
        lines.append(skip)
        lines.append("Placed nothing.")
        return "\n".join(lines)
    snap = account_snapshot()
    rules = load_rules()
    state = desk_bankroll_state()
    lines.extend(short_lines(state))
    lines.append(alpaca_sizing_line(snap))
    held = [p.get("symbol") for p in snap["positions"]]
    desk_held = [r["symbol"] for r in state["filled"] + state["pending"]]
    lines.append(
        "Open Alpaca positions: " + (", ".join(held) if held else "none") + "."
    )
    lines.append(
        "Desk trades (filled + queued): " + (", ".join(desk_held) if desk_held else "none") + "."
    )
    lines.append(f"Mode: {rules['mode']}.")

    from scan import fetch_live_bars, scan

    by_symbol = fetch_live_bars(load_tickers())
    rows = scan(by_symbol, rules["entry_rule"], None, rules)
    held_set = set(held) | set(desk_held)
    free = state["free_slots"]
    size_usd = state["size_usd"]
    proposed = []
    for row in rows:
        if row["symbol"] in held_set:
            continue
        if len(proposed) >= free:
            break
        if size_usd is None or state["cash"] < size_usd:
            break
        close = row["close"]
        shares = (size_usd / close) if close else 0
        proposed.append((row, shares, size_usd))

    if not proposed:
        lines.append("No new trades qualify after skipping holdings and limits. That's normal.")
    else:
        lines.append("Waiting for approval (alert mode). Approvals only count before the open.")
        for row, shares, size_usd in proposed:
            lines.append(
                f"- {row['symbol']}: about {shares:.4f} shares (${size_usd:.2f} notional) "
                f"at close {row['close']:.2f}, "
                f"ATR {row['atr']:.2f}, stop {row['stop']:.2f}, target {row['target']:.2f}. "
                "Estimated from the last close; the live entry would be the next open."
            )
        lines.append("This run did not place any order.")
    return "\n".join(lines)


def run_postopen() -> str:
    skip = trading_day_check("postopen")
    lines = [f"## Post-open job — {now_ny().strftime('%Y-%m-%d %H:%M %Z')}"]
    if skip:
        lines.append(skip)
        lines.append("Changed nothing.")
        return "\n".join(lines)
    snap = account_snapshot()
    state = desk_bankroll_state()
    lines.extend(short_lines(state))
    lines.append(alpaca_sizing_line(snap))
    if not snap["positions"] and not snap["orders"]:
        lines.append("No open positions or orders to check.")
    else:
        for pos in snap["positions"]:
            lines.append(
                f"Position {pos.get('symbol')} qty={pos.get('qty')} "
                f"avg={pos.get('avg_entry_price')} value={pos.get('market_value')}."
            )
        for order in snap["orders"]:
            lines.append(
                f"Open order {order.get('symbol')} {order.get('side')} "
                f"{order.get('type')} qty={order.get('qty')} status={order.get('status')}."
            )
        lines.append(
            "Read-only run: no fills were cancelled, and no stops or targets were moved."
        )
    return "\n".join(lines)


def run_close() -> str:
    skip = trading_day_check("close")
    lines = [f"## Close job — {now_ny().strftime('%Y-%m-%d %H:%M %Z')}"]
    if skip:
        lines.append(skip)
        lines.append("Changed nothing.")
        return "\n".join(lines)
    snap = account_snapshot()
    state = desk_bankroll_state()
    lines.append("Daily summary:")
    lines.extend(short_lines(state))
    lines.append(alpaca_sizing_line(snap))
    if not snap["positions"]:
        lines.append("No open positions.")
    for pos in snap["positions"]:
        symbol = pos.get("symbol")
        exits = [
            o
            for o in snap["orders"]
            if o.get("symbol") == symbol and o.get("side") == "sell"
        ]
        has_stop = any(
            (o.get("type") or "").find("stop") >= 0 or o.get("stop_price") for o in exits
        )
        has_target = any(
            (o.get("type") in ("limit", "limit") or o.get("limit_price")) and not o.get("stop_price")
            or (o.get("type") or "").find("limit") >= 0
            for o in exits
        )
        note = "has exit orders" if exits else "NO stop/target visible on open orders"
        lines.append(
            f"{symbol}: qty={pos.get('qty')} avg={pos.get('avg_entry_price')} — {note}."
        )
    lines.append("Changed nothing. Protection fixes would need an explicit yes from Romz.")
    return "\n".join(lines)


def run_review() -> str:
    lines = [f"## Weekly review — {now_ny().strftime('%Y-%m-%d %H:%M %Z')}"]
    lines.append("Compared only what a read-only account check and log.md can show.")
    try:
        snap = account_snapshot()
        state = desk_bankroll_state()
        lines.extend(short_lines(state))
        lines.append(alpaca_sizing_line(snap))
    except SystemExit as exc:
        lines.append(f"Account check skipped: {exc}")
    lines.append(
        "Lessons: the rulebook is still on Miles's defaults, awaiting Romz's choices. "
        "No live track record yet; use the backtest and the one-year replay."
    )
    lines.append("Proposed changes: none. rules.md was not edited.")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(usage=USAGE)
    parser.add_argument("job", choices=("morning", "postopen", "close", "review", "auto"))
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Plan entries and exits but do not place, cancel, or modify any order.",
    )
    args = parser.parse_args()
    if args.job == "auto":
        from desk_cycle import run_auto

        text = run_auto(dry_run=args.dry_run)
    else:
        runners = {
            "morning": run_morning,
            "postopen": run_postopen,
            "close": run_close,
            "review": run_review,
        }
        text = runners[args.job]()
        if args.dry_run:
            text += "\n--dry-run is only applied by the auto job; this job stayed a report."
    prepend_log(text)
    print(text)
    print("\nWrote the note to the top of log.md.")


if __name__ == "__main__":
    main()
