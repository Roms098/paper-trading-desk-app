"""One auto cycle for the paper desk: refresh prices, exits, entries, report.

Places, cancels, or closes orders only on https://paper-api.alpaca.markets.
Dry-run plans the same actions and posts nothing.
"""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from alpaca_client import PAPER_TRADE_BASE
from bankroll import (
    append_event,
    compute_state,
    enrich_trades_from_alpaca,
    format_report,
    initialize_ledger,
    is_closed,
    is_exit_pending,
    is_filled,
    last_prices,
    load_ledger,
    load_open_trades,
    record_realized_close,
    short_lines,
    write_open_trades,
    _to_float,
)
import desk_features
from place_orders import assert_paper_base, place_notional_buy, place_qty_sell, _has_position, _same_sell
from rules_loader import DESK_DIR, load_rules, load_tickers

NY = ZoneInfo("America/New_York")
MANILA = ZoneInfo("Asia/Manila")


def now_manila_label() -> str:
    return datetime.now(MANILA).strftime("%Y-%m-%d %H:%M Asia/Manila (UTC+8)")


def refresh_prices() -> str:
    """Rewrite prices.csv from Alpaca/Nasdaq/Stooq. Returns a short source note."""
    import get_prices

    get_prices.main()
    return "prices.csv refreshed"


def atr_and_levels(symbol: str, fill_price: float, rules: dict) -> dict | None:
    from scan import bars_to_arrays, load_prices_csv
    from signals import wilder_atr

    path = DESK_DIR / "prices.csv"
    if not path.exists():
        return None
    series = load_prices_csv(path).get(symbol.upper())
    if not series:
        return None
    _dates, highs, lows, closes = bars_to_arrays(series)
    period = int(rules.get("atr_period") or 14)
    atr = wilder_atr(highs, lows, closes, period, len(closes) - 1)
    if atr is None:
        return None
    stop = fill_price - float(rules["stop_atr_mult"]) * atr
    target = fill_price + float(rules["target_atr_mult"]) * atr
    return {"atr": atr, "stop": round(stop, 2), "target": round(target, 2)}


def session_dates() -> list[str]:
    from scan import load_prices_csv

    path = DESK_DIR / "prices.csv"
    if not path.exists():
        return []
    by = load_prices_csv(path)
    # Use SPY if present, else the longest series.
    series = by.get("SPY")
    if not series:
        series = max(by.values(), key=len) if by else []
    return [row["date"] for row in series]


def sessions_since(entry_date: str, dates: list[str]) -> int:
    return len([d for d in dates if d > entry_date])


def sync_fills(rules: dict) -> list[str]:
    """Overlay Alpaca GET fill fields and recompute stop/target from fill + ATR."""
    notes: list[str] = []
    trades = enrich_trades_from_alpaca(load_open_trades())
    changed = False
    for trade in trades:
        status = (trade.get("order_status") or "").lower()
        fill = trade.get("fill_price")
        try:
            fill_px = float(fill) if fill not in (None, "") else None
        except (TypeError, ValueError):
            fill_px = None
        if status == "filled" and fill_px:
            if not trade.get("entry_date"):
                trade["entry_date"] = datetime.now(NY).date().isoformat()
                changed = True
            levels = atr_and_levels(trade["symbol"], fill_px, rules)
            if levels:
                old_stop, old_target = trade.get("stop"), trade.get("target")
                trade["stop"] = f"{levels['stop']:.2f}"
                trade["target"] = f"{levels['target']:.2f}"
                if (old_stop, old_target) != (trade["stop"], trade["target"]):
                    notes.append(
                        f"{trade['symbol']}: stop/target recomputed from fill "
                        f"{fill_px:.2f} and ATR(14) {levels['atr']:.2f} -> "
                        f"stop {trade['stop']}, target {trade['target']}."
                    )
                    changed = True
    if changed or trades:
        write_open_trades(trades)
    return notes


def _trailing_hit(fx: dict, trade: dict, symbol: str, last: float, rules: dict, by_symbol_px: dict) -> str | None:
    """Reason text if the OPTIONAL trailing stop (desk_features.json, off by default) is hit."""
    if not fx["trailing_stop"]["enabled"]:
        return None
    try:
        fill = float(trade.get("fill_price"))
    except (TypeError, ValueError):
        return None
    info = desk_features.trailing_for_position(
        by_symbol_px.get(symbol) or [], (trade.get("entry_date") or "").strip(), fill,
        int(rules.get("atr_period") or 14), fx,
    )
    if info and info["level"] is not None and last <= info["level"]:
        return (
            f"trailing stop hit (last {last:.2f} <= trail {info['level']:.2f}, "
            f"highest close {info['highest_close']:.2f}, ATR {info['atr']:.2f})"
        )
    return None



DEAD_EXIT_STATUSES = {"canceled", "cancelled", "expired", "rejected", "stopped", "replaced_away"}


def _order_id(order: dict | None) -> str:
    return ((order or {}).get("id") or "").strip()


def _find_order(order_id: str, *groups: list) -> dict | None:
    if not order_id:
        return None
    for group in groups:
        for order in group or []:
            if _order_id(order) == order_id:
                return order
    return None


def _closed_paper_orders() -> list[dict]:
    """GET recently closed paper orders. Never posts or cancels."""
    try:
        from alpaca_client import paper_get

        return paper_get("/v2/orders", {"status": "closed", "limit": 100}) or []
    except SystemExit:
        return []


def _get_order(order_id: str) -> dict | None:
    if not order_id or "/" in order_id or ".." in order_id:
        return None
    try:
        from alpaca_client import paper_get

        order = paper_get(f"/v2/orders/{order_id}")
        return order if isinstance(order, dict) else None
    except SystemExit:
        return None


def _exit_date_of(order: dict | None, fallback: str | None = None) -> str:
    if order:
        stamp = order.get("filled_at") or order.get("updated_at") or ""
        if stamp:
            return str(stamp)[:10]
    if fallback:
        return fallback
    return datetime.now(NY).date().isoformat()


def _best_filled_sell(symbol: str, trade: dict, closed_orders: list[dict]) -> dict | None:
    """Pick the filled paper sell that belongs to this desk trade, if any."""
    symbol = symbol.upper()
    entry = (trade.get("entry_date") or trade.get("submitted_at") or "")[:10]
    qty = None
    try:
        from bankroll import trade_qty

        qty = trade_qty(trade)
    except Exception:
        qty = None
    found: list[tuple] = []
    for order in closed_orders or []:
        if (order.get("symbol") or "").upper() != symbol:
            continue
        if (order.get("side") or "").lower() != "sell":
            continue
        if (order.get("status") or "").lower() != "filled":
            continue
        if _to_float(order.get("filled_avg_price")) is None:
            continue
        filled_day = str(order.get("filled_at") or "")[:10]
        if entry and filled_day and filled_day < entry:
            continue
        filled_qty = _to_float(order.get("filled_qty") or order.get("qty"))
        qty_score = 0
        if qty and filled_qty and abs(filled_qty - qty) < 1e-6:
            qty_score = 1
        found.append((qty_score, filled_day, order))
    if not found:
        return None
    found.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return found[0][2]


def _book_close(trade: dict, exit_price: float, exit_date: str, reason: str, exit_order_id: str,
                estimated: bool, ledger: dict, dry_run: bool) -> tuple[dict, str]:
    if dry_run:
        pnl_est = None
        try:
            from bankroll import realized_pnl_amount

            pnl_est = realized_pnl_amount(trade, exit_price)
        except Exception:
            pnl_est = None
        extra = f", realized about ${pnl_est:.2f}" if pnl_est is not None else ""
        kind = "estimated last close" if estimated else f"{exit_price:.2f}"
        return ledger, (
            f"{(trade.get('symbol') or '').upper()}: would close at {kind}{extra} "
            f"({reason}). Ledger and open_trades.csv left unchanged."
        )
    ledger, pnl, already = record_realized_close(
        trade,
        exit_price=exit_price,
        exit_date=exit_date,
        reason=reason,
        exit_order_id=exit_order_id,
        estimated=estimated,
        ledger=ledger,
    )
    symbol = (trade.get("symbol") or "").upper()
    if already:
        return ledger, f"{symbol}: realized P&L already in the ledger (${pnl:.2f}); removing from open trades."
    note = f"{symbol}: closed at {exit_price:.2f}, realized ${pnl:.2f} ({reason})."
    if estimated:
        note += " Exit price is the last close; no sell fill was found."
    return ledger, note


def reconcile_exits(rules: dict, alpaca: dict | None, prices: dict[str, float], dry_run: bool = False) -> list[str]:
    """Match open desk trades to Alpaca paper positions/orders (GET only) and book fills.

    Closes a trade once its exit order has filled, or the paper position is gone.
    Stamps an existing open sell onto the row so a later run will not send another.
    Clears a dead exit order so the rule can propose a sell again. Dry-run reports
    the same conclusions and writes nothing to the ledger or open_trades.csv.
    """
    from bankroll import is_dead

    notes: list[str] = []
    trades = load_open_trades()
    if not trades:
        return notes
    positions = (alpaca or {}).get("positions") or []
    open_orders = (alpaca or {}).get("orders") or []
    closed_orders = list((alpaca or {}).get("closed_orders") or [])
    if (alpaca or {}).get("closed_orders") is None:
        closed_orders = _closed_paper_orders()
    ledger = load_ledger()
    keep: list[dict] = []
    changed = False
    for trade in trades:
        symbol = (trade.get("symbol") or "").upper()
        if is_dead(trade) or is_closed(trade) or not is_filled(trade):
            keep.append(trade)
            continue

        open_sell = next((o for o in open_orders if _same_sell(o, symbol)), None)
        exit_id = (trade.get("exit_order_id") or "").strip()
        if open_sell and not exit_id:
            exit_id = _order_id(open_sell)
            notes.append(f"{symbol}: found an open paper sell {exit_id}; not sending another.")
            if not dry_run:
                trade["exit_order_id"] = exit_id
                trade["exit_status"] = open_sell.get("status") or ""
                if not trade.get("exit_reason"):
                    trade["exit_reason"] = "open sell already exists"
                changed = True

        exit_order = _find_order(exit_id, open_orders, closed_orders)
        if exit_id and exit_order is None:
            exit_order = _get_order(exit_id)
            if exit_order:
                closed_orders.append(exit_order)

        if exit_order:
            status = (exit_order.get("status") or "").lower()
            fill_px = _to_float(exit_order.get("filled_avg_price"))
            if status == "filled" and fill_px:
                ledger, note = _book_close(
                    trade, fill_px, _exit_date_of(exit_order),
                    trade.get("exit_reason") or "exit order filled",
                    _order_id(exit_order) or exit_id, False, ledger, dry_run,
                )
                notes.append(note)
                if dry_run:
                    keep.append(trade)
                else:
                    changed = True
                continue
            if status in DEAD_EXIT_STATUSES:
                notes.append(f"{symbol}: exit order {status}; will propose again if the exit rule still holds.")
                if not dry_run:
                    trade["exit_order_id"] = ""
                    trade["exit_status"] = status
                    changed = True
                keep.append(trade)
                continue
            keep.append(trade)
            continue

        held = _has_position(positions, symbol)
        if held is not None:
            keep.append(trade)
            continue

        sell = _best_filled_sell(symbol, trade, closed_orders)
        if sell is None and exit_id:
            sell = exit_order
        if sell and _to_float(sell.get("filled_avg_price")):
            ledger, note = _book_close(
                trade, float(sell["filled_avg_price"]), _exit_date_of(sell),
                trade.get("exit_reason") or "paper position gone; matched filled sell",
                _order_id(sell), False, ledger, dry_run,
            )
            notes.append(note)
            if dry_run:
                keep.append(trade)
            else:
                changed = True
            continue

        last = prices.get(symbol)
        if last is None:
            notes.append(f"{symbol}: no paper position and no sell fill found; left open (no last price to estimate P&L).")
            keep.append(trade)
            continue
        ledger, note = _book_close(
            trade, last, datetime.now(NY).date().isoformat(),
            trade.get("exit_reason") or "paper position gone; no sell fill found",
            exit_id, True, ledger, dry_run,
        )
        notes.append(note)
        if dry_run:
            keep.append(trade)
        else:
            changed = True

    if changed and not dry_run:
        write_open_trades(keep)
    return notes


def _stamp_exit_order(trade: dict, result: dict) -> dict:
    trade = dict(trade)
    trade["exit_order_id"] = result.get("order_id") or trade.get("exit_order_id") or ""
    trade["exit_status"] = result.get("order_status") or trade.get("exit_status") or ""
    trade["exit_reason"] = result.get("exit_reason") or trade.get("exit_reason") or ""
    return trade


def planned_exits(rules: dict, prices: dict[str, float]) -> list[dict]:
    """Filled desk positions that have hit the stop, target, or 30-day limit."""
    from bankroll import is_filled, trade_qty

    trades = load_open_trades()
    dates = session_dates()
    limit = int(rules.get("time_limit_days") or 30)
    exits: list[dict] = []
    fx = desk_features.load_features()
    by_symbol_px: dict = {}
    if fx["trailing_stop"]["enabled"]:
        from scan import load_prices_csv

        px_path = DESK_DIR / "prices.csv"
        by_symbol_px = load_prices_csv(px_path) if px_path.exists() else {}
    for trade in trades:
        if not is_filled(trade) or is_closed(trade) or is_exit_pending(trade):
            continue
        symbol = (trade.get("symbol") or "").upper()
        qty = trade_qty(trade)
        if not qty:
            continue
        last = prices.get(symbol)
        try:
            stop = float(trade["stop"]) if trade.get("stop") not in (None, "") else None
        except (TypeError, ValueError):
            stop = None
        try:
            target = float(trade["target"]) if trade.get("target") not in (None, "") else None
        except (TypeError, ValueError):
            target = None
        reason = None
        if last is not None and stop is not None and last <= stop:
            reason = f"stop hit (last {last:.2f} <= stop {stop:.2f})"
        elif last is not None and target is not None and last >= target:
            reason = f"target hit (last {last:.2f} >= target {target:.2f})"
        elif last is not None and (trail_reason := _trailing_hit(fx, trade, symbol, last, rules, by_symbol_px)):
            reason = trail_reason
        else:
            entry = (trade.get("entry_date") or "").strip()
            if entry:
                held = sessions_since(entry, dates)
                if held >= limit:
                    reason = f"time limit ({held} sessions since {entry}, limit {limit})"
        if reason:
            exits.append({"symbol": symbol, "qty": qty, "reason": reason, "last": last, "trade": trade})
    return exits


def planned_entries(rules: dict, state: dict) -> list[dict]:
    """Top-ranked breakout candidates that fit remaining bankroll slots."""
    from scan import load_prices_csv, scan

    if not state["can_open_new"] or state["free_slots"] <= 0:
        return []
    path = DESK_DIR / "prices.csv"
    if not path.exists():
        return []
    allowed = set(load_tickers())
    held = {row["symbol"].upper() for row in state["filled"] + state["pending"]}
    by_symbol = load_prices_csv(path)
    rows = scan(by_symbol, rules["entry_rule"], None, rules)
    size = float(state["size_usd"] or rules.get("size_usd") or 50)
    cash = float(state["cash"])
    picks: list[dict] = []
    for row in rows:
        symbol = row["symbol"].upper()
        if symbol not in allowed or symbol in held:
            continue
        if len(picks) >= state["free_slots"]:
            break
        if cash < size:
            break
        close = row["close"]
        shares = (size / close) if close else 0
        picks.append(
            {
                "symbol": symbol,
                "notional": size,
                "shares": shares,
                "close": close,
                "atr": row.get("atr"),
                "stop": row.get("stop"),
                "target": row.get("target"),
                "rank": row.get("rank"),
            }
        )
        cash -= size
        held.add(symbol)
    return picks


def _exit_event(item: dict, trade: dict, sessions: list[str]) -> dict:
    """In-run exit for the protections (estimated pnl: last close vs fill). Keyed so it is never counted twice."""
    qty = float(item["qty"])
    fill = float(trade.get("fill_price") or 0)
    entry = (trade.get("entry_date") or "").strip()
    return {
        "idx": desk_features.next_fill_idx(sessions),
        "pnl": qty * (float(item["last"] or 0) - fill),
        "kind": desk_features.classify_reason(item["reason"]),
        "key": (item["symbol"], entry),
    }


def fetch_alpaca() -> dict:
    from bankroll import fetch_alpaca_snapshot

    return fetch_alpaca_snapshot()


def run_auto(dry_run: bool = False) -> str:
    """Refresh prices, check exits, place entries within the bankroll, report."""
    assert_paper_base(PAPER_TRADE_BASE)
    lines = [
        f"## Auto job — {now_manila_label()}",
        f"Endpoint: {PAPER_TRADE_BASE} (paper only).",
        f"Mode: auto. {'DRY RUN — no orders placed, cancelled, or modified.' if dry_run else 'Live paper execution. Every trade is reported below.'}",
        "Never a live account.",
    ]
    actions: list[dict] = []

    # 1. Refresh prices
    try:
        note = refresh_prices()
        lines.append(f"Prices: {note}")
    except SystemExit as exc:
        lines.append(f"Prices: refresh failed ({exc}); using existing prices.csv if present.")
    except Exception as exc:
        lines.append(f"Prices: refresh failed ({exc}); using existing prices.csv if present.")

    rules = load_rules()
    if rules.get("mode") != "auto" and not dry_run:
        lines.append("rules.md mode is not auto; refusing to place paper orders.")
        return "\n".join(lines)

    starting = rules.get("bankroll_usd") if rules.get("bankroll_usd") is not None else 100.0
    ledger = initialize_ledger(starting_usd=starting)

    # 2. Sync fills and recompute levels
    try:
        fill_notes = sync_fills(rules)
        if fill_notes:
            lines.extend(fill_notes)
        else:
            lines.append("Fills: no new fills to recompute stop/target from.")
    except SystemExit as exc:
        lines.append(f"Fills: GET overlay skipped ({exc}).")

    alpaca = None
    try:
        alpaca = fetch_alpaca()
        clock = alpaca.get("clock") or {}
        lines.append(
            f"Alpaca clock: is_open={clock.get('is_open')} "
            f"next_open={clock.get('next_open')} next_close={clock.get('next_close')}."
        )
    except SystemExit as exc:
        lines.append(f"Alpaca snapshot failed: {exc}")

    prices = last_prices()
    trades = load_open_trades()
    state = compute_state(rules=rules, trades=trades, prices=prices, ledger=load_ledger())

    # 2b. Reconcile paper exits against Alpaca (GET). Books realized P&L; never posts.
    try:
        rec_notes = reconcile_exits(rules, alpaca, prices, dry_run=dry_run)
        if rec_notes:
            lines.append("Reconcile:")
            lines.extend("  " + n for n in rec_notes)
        else:
            lines.append("Reconcile: open desk trades match the paper positions.")
    except SystemExit as exc:
        lines.append(f"Reconcile: skipped ({exc}).")

    # Optional add-ons (desk_features.json, ALL OFF by default; nothing below changes when off).
    fx = desk_features.load_features()
    protections_on = desk_features.protections_enabled(fx)
    session_list = session_dates() if protections_on else []
    exit_events: list[dict] = []
    if desk_features.any_enabled(fx):
        lines.append(f"Add-ons on: {desk_features.describe(fx)}.")

    # 3. Exits
    exits = planned_exits(rules, prices)
    if not exits:
        lines.append("Exits: none. No filled desk position is at its stop, target, or 30-day limit.")
    else:
        open_orders = (alpaca or {}).get("orders") or []
        positions = (alpaca or {}).get("positions") or []
        for item in exits:
            result = place_qty_sell(
                item["symbol"],
                item["qty"],
                dry_run=dry_run,
                open_orders=open_orders,
                positions=positions,
                reason=item["reason"],
            )
            actions.append(result)
            if protections_on and result["status"] in ("placed", "dry_run"):
                tr = item["trade"]
                exit_events.append(_exit_event(item, tr, session_list))
                if result["status"] == "placed":
                    desk_features.record_paper_exit(
                        item["symbol"], (tr.get("entry_date") or "").strip(),
                        datetime.now(NY).date().isoformat(), item["reason"], float(item["qty"]),
                        float(tr.get("fill_price") or 0), float(item["last"] or 0),
                    )
            if not dry_run and result["status"] in ("placed", "skipped") and result.get("order_id"):
                trades = load_open_trades()
                updated = False
                for row in trades:
                    if (row.get("symbol") or "").upper() == item["symbol"] and is_filled(row):
                        stamped = _stamp_exit_order(row, result)
                        row.update(stamped)
                        updated = True
                if updated:
                    write_open_trades(trades)
                # Immediate fill: book it now so the same run cannot sell twice.
                order = result.get("order") or {}
                fill_px = _to_float(order.get("filled_avg_price"))
                if (result.get("order_status") or "").lower() == "filled" and fill_px:
                    rec = reconcile_exits(rules, alpaca, prices, dry_run=False)
                    for n in rec:
                        lines.append("  " + n)
            elif not dry_run and result["status"] == "skipped" and "no paper position" in (result.get("reason") or ""):
                rec = reconcile_exits(rules, alpaca, prices, dry_run=False)
                for n in rec:
                    lines.append("  " + n)
            lines.append(
                f"Exit {item['symbol']}: qty={item['qty']} reason={item['reason']} "
                f"-> {result['status']} {result.get('order_id') or ''} {result.get('reason') or ''}."
            )

    # Recompute after any (dry-run does not change the book)
    trades = load_open_trades()
    state = compute_state(rules=rules, trades=trades, prices=prices, ledger=load_ledger())

    # 4. Entries within bankroll
    picks = planned_entries(rules, state)
    if picks and protections_on:
        hist = desk_features.merge_events(desk_features.events_from_state(session_list), exit_events)
        gate = desk_features.protection_status(
            hist, desk_features.next_fill_idx(session_list), fx, float(state["starting"])
        )
        if gate["blocked"]:
            lines.append("Entries: paused by protections. " + desk_features.gate_text(gate))
            picks = []
    if not picks:
        lines.append(
            "Entries: none. "
            f"Free slots {state['free_slots']}, available cash ${state['cash']:.2f}, "
            f"size ${float(state['size_usd'] or 0):.2f}."
        )
    else:
        open_orders = (alpaca or {}).get("orders") or []
        positions = (alpaca or {}).get("positions") or []
        allowed = set(load_tickers())
        for pick in picks:
            if pick["symbol"] not in allowed:
                lines.append(f"Entry {pick['symbol']}: skipped, not in stocks.txt.")
                continue
            result = place_notional_buy(
                pick["symbol"],
                pick["notional"],
                dry_run=dry_run,
                open_orders=open_orders,
                positions=positions,
            )
            actions.append(result)
            if result["status"] == "placed" and result.get("order_id"):
                trades = load_open_trades()
                trades.append(
                    {
                        "symbol": pick["symbol"],
                        "order_id": result.get("order_id") or "",
                        "side": "buy",
                        "notional": f"{pick['notional']:.2f}",
                        "qty": "",
                        "order_status": result.get("order_status") or "accepted",
                        "submitted_at": result.get("submitted_at") or "",
                        "entry_date": "",
                        "fill_price": "",
                        "stop": f"{pick['stop']:.2f}" if pick.get("stop") is not None else "",
                        "target": f"{pick['target']:.2f}" if pick.get("target") is not None else "",
                        "time_limit_trading_days": str(int(rules.get("time_limit_days") or 30)),
                        "time_limit_note": "Sell at the open after 30 trading days from fill date. Stop/target are last-close estimates until fill.",
                        "error": "",
                    }
                )
                write_open_trades(trades)
                if not dry_run and result.get("order_id"):
                    open_orders.append({"id": result["order_id"], "symbol": pick["symbol"], "side": "buy", "type": "market", "notional": str(pick["notional"])})
            lines.append(
                f"Entry {pick['symbol']}: ${pick['notional']:.2f} notional, "
                f"about {pick['shares']:.4f} shares at close {pick['close']:.2f}, "
                f"stop {pick.get('stop')}, target {pick.get('target')} "
                f"-> {result['status']} {result.get('order_id') or ''} {result.get('reason') or ''}."
            )

    # 5. Report
    trades = load_open_trades()
    state = compute_state(rules=rules, trades=trades, prices=prices, ledger=load_ledger())
    lines.append("")
    lines.append("TRADE REPORT")
    bought = [a for a in actions if a.get("action") == "buy"]
    sold = [a for a in actions if a.get("action") == "sell"]
    if not bought and not sold:
        lines.append("  Bought: none this run.")
        lines.append("  Sold: none this run.")
    else:
        if bought:
            lines.append("  Bought:")
            for a in bought:
                lines.append(
                    f"    {a['symbol']} ${float(a.get('notional') or 0):.2f} "
                    f"status={a['status']} id={a.get('order_id') or 'n/a'} "
                    f"{a.get('reason') or ''}"
                )
        else:
            lines.append("  Bought: none this run.")
        if sold:
            lines.append("  Sold:")
            for a in sold:
                lines.append(
                    f"    {a['symbol']} qty={a.get('qty')} "
                    f"status={a['status']} id={a.get('order_id') or 'n/a'} "
                    f"{a.get('exit_reason') or a.get('reason') or ''}"
                )
        else:
            lines.append("  Sold: none this run.")
    lines.append("")
    lines.extend(short_lines(state))
    lines.append("")
    lines.append(format_report(state, alpaca))
    if dry_run:
        lines.append("")
        lines.append("Dry run complete. No paper orders were placed, cancelled, or modified.")
    return "\n".join(lines)
