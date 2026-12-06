"""Virtual desk bankroll. Alpaca paper account balance is ignored for sizing.

Open P&L is marked from desk trades in open_trades.csv. Realized P&L comes
from ledger events of type "realized" (written when a paper exit fills or is
reconciled). Cost basis of a filled trade is its notional. Position value is
qty * last price once filled. Unfilled (queued) trades reserve cash but have
no position value yet. Closed trades are removed from open_trades.csv.

The ledger can represent over-allocation: reserved and filled cost may
exceed the starting bankroll, and cash may go negative. This module never
places, cancels, or modifies Alpaca orders.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from rules_loader import DESK_DIR, load_rules

MANILA = ZoneInfo("Asia/Manila")
LEDGER_PATH = DESK_DIR / "bankroll.json"
TRADES_PATH = DESK_DIR / "open_trades.csv"
CLOSED_TRADES_PATH = DESK_DIR / "closed_trades.csv"

TRADE_FIELDS = [
    "symbol",
    "order_id",
    "side",
    "notional",
    "qty",
    "order_status",
    "submitted_at",
    "entry_date",
    "fill_price",
    "stop",
    "target",
    "time_limit_trading_days",
    "time_limit_note",
    "error",
    "exit_order_id",
    "exit_status",
    "exit_reason",
]

CLOSED_TRADE_FIELDS = TRADE_FIELDS + ["exit_date", "exit_price", "pnl", "realized_note"]


def write_open_trades(rows: list[dict], path: Path | None = None) -> None:
    path = path or TRADES_PATH
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=TRADE_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({name: row.get(name, "") if row.get(name) is not None else "" for name in TRADE_FIELDS})


def append_event(ledger: dict, event: dict, path: Path | None = None) -> dict:
    ledger.setdefault("events", []).append(event)
    save_ledger(ledger, path)
    return ledger

PRICES_PATH = DESK_DIR / "prices.csv"

OPEN_STATUSES = {
    "new",
    "accepted",
    "pending_new",
    "pending_review",
    "accepted_for_bidding",
    "held",
    "partially_filled",
    "calculated",
    "replaced",
    "done_for_day",
}
FILLED_STATUSES = {"filled"}
DEAD_STATUSES = {"canceled", "cancelled", "expired", "rejected", "replaced_away", "stopped"}


def _now_iso() -> str:
    return datetime.now(MANILA).strftime("%Y-%m-%d %H:%M:%S Asia/Manila (UTC+8)")


def _money(value: float) -> float:
    return round(float(value), 2)


def _fmt(value: float) -> str:
    # Sign sits in front of the dollar sign for negatives: -$50.00
    n = _money(value)
    if n < 0:
        return f"-${abs(n):,.2f}"
    return f"${n:,.2f}"


def load_ledger(path: Path | None = None) -> dict:
    path = path or LEDGER_PATH
    if not path.exists():
        return default_ledger()
    return json.loads(path.read_text())


def default_ledger() -> dict:
    return {
        "starting_usd": 100.0,
        "currency": "USD",
        "note": (
            "Virtual desk-tracked bankroll. Alpaca paper account balance is "
            "ignored for sizing and for desk P&L."
        ),
        "initialized_at": None,
        "events": [],
    }


def save_ledger(ledger: dict, path: Path | None = None) -> None:
    path = path or LEDGER_PATH
    path.write_text(json.dumps(ledger, indent=2) + "\n")


def initialize_ledger(starting_usd: float = 100.0, path: Path | None = None) -> dict:
    """Create the ledger if missing. Never overwrites existing events."""
    path = path or LEDGER_PATH
    if path.exists():
        ledger = load_ledger(path)
        return ledger

    now = _now_iso()
    ledger = default_ledger()
    ledger["starting_usd"] = _money(starting_usd)
    ledger["initialized_at"] = now
    ledger["events"] = [
        {
            "ts": now,
            "type": "init",
            "amount": _money(starting_usd),
            "note": (
                "Virtual bankroll set to $100. The Alpaca paper account was "
                "left untouched and is not used for sizing."
            ),
        }
    ]
    save_ledger(ledger, path)
    return ledger


def realized_pnl(ledger: dict) -> float:
    total = 0.0
    for event in ledger.get("events") or []:
        if event.get("type") == "realized":
            try:
                total += float(event.get("amount") or 0)
            except (TypeError, ValueError):
                continue
    return _money(total)




def realized_event_for(ledger: dict, trade: dict) -> dict | None:
    """Find an existing realized event for this trade (buy order_id, else symbol+entry_date)."""
    order_id = (trade.get("order_id") or "").strip()
    symbol = (trade.get("symbol") or "").strip().upper()
    entry = (trade.get("entry_date") or "").strip()
    for event in ledger.get("events") or []:
        if event.get("type") != "realized":
            continue
        if order_id and (event.get("order_id") or "").strip() == order_id:
            return event
        ev_sym = (event.get("symbol") or "").strip().upper()
        ev_entry = (event.get("entry_date") or "").strip()
        if symbol and entry and ev_sym == symbol and ev_entry == entry:
            return event
    return None


def realized_pnl_amount(trade: dict, exit_price: float) -> float:
    """Proceeds minus notional: the same basis compute_state uses for unrealized P&L."""
    notional = trade_notional(trade)
    qty = trade_qty(trade)
    if qty is not None:
        proceeds = _money(qty * float(exit_price))
    else:
        proceeds = notional
    return _money(proceeds - notional)


def append_closed_trade(row: dict, path: Path | None = None) -> None:
    path = path or CLOSED_TRADES_PATH
    exists = path.exists()
    with path.open("a", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CLOSED_TRADE_FIELDS, extrasaction="ignore")
        if not exists:
            writer.writeheader()
        writer.writerow({name: row.get(name, "") if row.get(name) is not None else "" for name in CLOSED_TRADE_FIELDS})


def record_realized_close(
    trade: dict,
    *,
    exit_price: float,
    exit_date: str,
    reason: str = "",
    exit_order_id: str = "",
    estimated: bool = False,
    ledger: dict | None = None,
    ledger_path: Path | None = None,
    closed_path: Path | None = None,
) -> tuple[dict, float, bool]:
    """Book a closed paper trade: one realized ledger event and one closed_trades.csv row.

    Idempotent on (order_id) or (symbol, entry_date). Returns (ledger, pnl, already_recorded).
    Does not rewrite open_trades.csv; the caller removes the row.
    """
    ledger = ledger if ledger is not None else load_ledger(ledger_path)
    existing = realized_event_for(ledger, trade)
    if existing is not None:
        try:
            pnl = _money(float(existing.get("amount") or 0))
        except (TypeError, ValueError):
            pnl = 0.0
        return ledger, pnl, True
    pnl = realized_pnl_amount(trade, exit_price)
    notional = trade_notional(trade)
    qty = trade_qty(trade)
    event = {
        "ts": _now_iso(),
        "type": "realized",
        "symbol": (trade.get("symbol") or "").upper(),
        "order_id": (trade.get("order_id") or "").strip(),
        "exit_order_id": (exit_order_id or trade.get("exit_order_id") or "").strip(),
        "amount": pnl,
        "notional": notional,
        "qty": qty if qty is not None else "",
        "fill_price": trade.get("fill_price") or "",
        "exit_price": _money(float(exit_price)),
        "entry_date": (trade.get("entry_date") or "").strip(),
        "exit_date": exit_date,
        "reason": reason,
        "estimated": bool(estimated),
        "note": (
            f"Closed {(trade.get('symbol') or '').upper()} at {float(exit_price):.2f}, "
            f"realized {_fmt(pnl)}"
            + (" (estimated; no sell fill found)." if estimated else ".")
        ),
    }
    append_event(ledger, event, path=ledger_path)
    closed_row = dict(trade)
    closed_row.update(
        {
            "order_status": "closed",
            "exit_order_id": event["exit_order_id"],
            "exit_status": "filled",
            "exit_reason": reason,
            "exit_date": exit_date,
            "exit_price": f"{_money(float(exit_price)):.2f}",
            "pnl": f"{pnl:.2f}",
            "realized_note": event["note"],
        }
    )
    append_closed_trade(closed_row, path=closed_path)
    return ledger, pnl, False


def load_open_trades(path: Path | None = None) -> list[dict]:
    path = path or TRADES_PATH
    if not path.exists():
        return []
    with path.open(newline="") as handle:
        rows = []
        for row in csv.DictReader(handle):
            symbol = (row.get("symbol") or "").strip()
            if not symbol:
                continue
            rows.append(row)
        return rows


def last_prices(symbols: list[str] | None = None, path: Path | None = None) -> dict[str, float]:
    """Last close in prices.csv for each symbol. Missing file or symbol is skipped."""
    path = path or PRICES_PATH
    wanted = {s.upper() for s in symbols} if symbols else None
    prices: dict[str, float] = {}
    if not path.exists():
        return prices
    with path.open(newline="") as handle:
        for row in csv.DictReader(handle):
            symbol = (row.get("symbol") or "").strip().upper()
            if not symbol:
                continue
            if wanted is not None and symbol not in wanted:
                continue
            close = row.get("close")
            if close in (None, ""):
                continue
            try:
                prices[symbol] = float(close)
            except (TypeError, ValueError):
                continue
    return prices


def _to_float(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _status(trade: dict) -> str:
    return (trade.get("order_status") or trade.get("status") or "").strip().lower()


def is_dead(trade: dict) -> bool:
    return _status(trade) in DEAD_STATUSES


def is_closed(trade: dict) -> bool:
    """True once the desk has booked this trade as a closed (sold) position."""
    flag = (trade.get("closed") or "").strip().lower()
    if flag in {"1", "true", "yes", "closed"}:
        return True
    if _status(trade) in {"closed", "sold"}:
        return True
    if _to_float(trade.get("exit_price")) is not None and (trade.get("exit_date") or "").strip():
        return True
    return False


def is_exit_pending(trade: dict) -> bool:
    """A sell has been submitted (or an open sell was attached) but has not filled."""
    if is_closed(trade) or is_dead(trade):
        return False
    return bool((trade.get("exit_order_id") or "").strip())


def is_filled(trade: dict) -> bool:
    if is_closed(trade):
        return False
    if _to_float(trade.get("fill_price")) and (
        trade.get("entry_date") or _status(trade) in FILLED_STATUSES or _to_float(trade.get("qty"))
    ):
        # A fill price alone on a still-pending row should not count until
        # status or qty or entry_date says it filled. filled_avg_price may be
        # empty or "0" while queued.
        if _status(trade) in OPEN_STATUSES and not _to_float(trade.get("qty")) and not trade.get("entry_date"):
            fill = _to_float(trade.get("fill_price"))
            if not fill:
                return False
        if _status(trade) in DEAD_STATUSES:
            return False
        if _status(trade) in FILLED_STATUSES:
            return True
        if trade.get("entry_date") and _to_float(trade.get("fill_price")):
            return True
        if _to_float(trade.get("qty")) and _to_float(trade.get("fill_price")):
            return True
    if _status(trade) in FILLED_STATUSES:
        return True
    return False


def is_pending(trade: dict) -> bool:
    if is_dead(trade) or is_closed(trade) or is_filled(trade):
        return False
    # Queued or accepted, or any non-dead desk trade still waiting to fill.
    return True


def trade_notional(trade: dict, default: float | None = None) -> float:
    value = _to_float(trade.get("notional"))
    if value is not None:
        return _money(value)
    if default is not None:
        return _money(default)
    return 0.0


def trade_qty(trade: dict) -> float | None:
    qty = _to_float(trade.get("qty"))
    if qty:
        return qty
    fill = _to_float(trade.get("fill_price"))
    notional = _to_float(trade.get("notional"))
    if fill and notional and is_filled(trade):
        return notional / fill
    return None


def enrich_trades_from_alpaca(trades: list[dict]) -> list[dict]:
    """GET each order by id and overlay fill fields. Never posts or cancels.

    Returns new row dicts. On any GET failure, returns the original rows
    unchanged rather than raising, so a desk status report still works.
    """
    ids = [t.get("order_id") for t in trades if t.get("order_id")]
    if not ids:
        return [dict(t) for t in trades]
    try:
        from alpaca_client import paper_get
    except Exception:
        return [dict(t) for t in trades]

    updated = []
    for trade in trades:
        row = dict(trade)
        order_id = (row.get("order_id") or "").strip()
        if not order_id or "/" in order_id or ".." in order_id:
            updated.append(row)
            continue
        try:
            order = paper_get(f"/v2/orders/{order_id}")
        except SystemExit:
            updated.append(row)
            continue
        if not isinstance(order, dict):
            updated.append(row)
            continue
        if order.get("status"):
            row["order_status"] = order.get("status")
        filled_avg = order.get("filled_avg_price")
        filled_qty = order.get("filled_qty") or order.get("qty")
        if _to_float(filled_avg):
            row["fill_price"] = filled_avg
        if _to_float(filled_qty) and _to_float(filled_qty) > 0:
            row["qty"] = filled_qty
        filled_at = order.get("filled_at") or order.get("updated_at") or ""
        if is_filled(row) and not row.get("entry_date") and filled_at:
            row["entry_date"] = str(filled_at)[:10]
        updated.append(row)
    return updated


def compute_state(
    rules: dict | None = None,
    trades: list[dict] | None = None,
    prices: dict[str, float] | None = None,
    ledger: dict | None = None,
) -> dict:
    rules = rules if rules is not None else load_rules()
    ledger = ledger if ledger is not None else (
        load_ledger() if LEDGER_PATH.exists() else default_ledger()
    )
    trades = trades if trades is not None else load_open_trades()
    starting = _money(
        rules.get("bankroll_usd")
        if rules.get("bankroll_usd") is not None
        else ledger.get("starting_usd") or 100.0
    )
    size_usd = rules.get("size_usd")
    size_usd = _money(size_usd) if size_usd is not None else None
    max_positions = int(rules.get("max_positions") or 0)
    realized = realized_pnl(ledger)

    symbols = [(t.get("symbol") or "").upper() for t in trades]
    if prices is None:
        prices = last_prices(symbols)

    filled_rows: list[dict] = []
    pending_rows: list[dict] = []
    dead_rows: list[dict] = []
    cost_basis = 0.0
    reserved = 0.0
    positions_value = 0.0

    for trade in trades:
        symbol = (trade.get("symbol") or "").upper()
        notional = trade_notional(trade, default=size_usd)
        if is_dead(trade):
            dead_rows.append({"symbol": symbol, "notional": notional, "trade": trade})
            continue
        if is_filled(trade):
            qty = trade_qty(trade)
            last = prices.get(symbol)
            fill = _to_float(trade.get("fill_price"))
            if qty is None and last and notional:
                qty = notional / last
            if last is not None and qty is not None:
                value = _money(qty * last)
            else:
                # No mark yet; carry at cost so total does not jump to zero.
                value = notional
            cost_basis += notional
            positions_value += value
            filled_rows.append(
                {
                    "symbol": symbol,
                    "notional": notional,
                    "qty": qty,
                    "fill_price": fill,
                    "last": last,
                    "value": value,
                    "unrealized": _money(value - notional),
                    "stop": trade.get("stop") or "",
                    "target": trade.get("target") or "",
                    "order_id": trade.get("order_id") or "",
                    "order_status": _status(trade),
                }
            )
            continue
        if is_pending(trade):
            reserved += notional
            pending_rows.append(
                {
                    "symbol": symbol,
                    "notional": notional,
                    "order_id": trade.get("order_id") or "",
                    "order_status": _status(trade) or "pending",
                    "submitted_at": trade.get("submitted_at") or "",
                    "stop": trade.get("stop") or "",
                    "target": trade.get("target") or "",
                }
            )

    cost_basis = _money(cost_basis)
    reserved = _money(reserved)
    positions_value = _money(positions_value)
    # Cash after reserving queued buys and funding filled cost. May be negative.
    cash = _money(starting + realized - cost_basis - reserved)
    on_hand = _money(starting + realized - cost_basis)
    total = _money(cash + reserved + positions_value)
    pnl = _money(total - starting)
    pnl_pct = (pnl / starting * 100.0) if starting else 0.0
    committed = _money(cost_basis + reserved)
    over_allocated = committed - starting > 0.004
    shortfall = _money(max(0.0, committed - starting))

    if size_usd and size_usd > 0:
        bankroll_capacity = int(starting // size_usd)
    else:
        bankroll_capacity = max_positions
    effective_max = min(max_positions, bankroll_capacity) if max_positions else bankroll_capacity
    slots_used = len(filled_rows) + len(pending_rows)
    if size_usd and size_usd > 0 and cash >= size_usd:
        cash_slots = int(cash // size_usd)
    else:
        cash_slots = 0
    free_slots = max(0, min(effective_max - slots_used, max_positions - slots_used, cash_slots))
    can_open_new = bool(size_usd and cash >= size_usd and free_slots > 0)

    return {
        "starting": starting,
        "realized": realized,
        "cash": cash,
        "on_hand": on_hand,
        "reserved": reserved,
        "cost_basis": cost_basis,
        "positions_value": positions_value,
        "total": total,
        "pnl": pnl,
        "pnl_pct": pnl_pct,
        "committed": committed,
        "over_allocated": over_allocated,
        "shortfall": shortfall,
        "size_usd": size_usd,
        "max_positions": max_positions,
        "bankroll_capacity": bankroll_capacity,
        "effective_max": effective_max,
        "slots_used": slots_used,
        "free_slots": free_slots,
        "can_open_new": can_open_new,
        "filled": filled_rows,
        "pending": pending_rows,
        "dead": dead_rows,
    }


def record_over_allocation_event(state: dict, ledger: dict | None = None) -> dict:
    """Append a one-time over-allocation event if the ledger does not have one."""
    ledger = ledger if ledger is not None else (
        load_ledger() if LEDGER_PATH.exists() else initialize_ledger()
    )
    if not state.get("over_allocated"):
        return ledger
    if any(e.get("type") == "over_allocation" for e in ledger.get("events") or []):
        return ledger
    names = ", ".join(p["symbol"] for p in state.get("pending") or []) or "queued desk trades"
    event = {
        "ts": _now_iso(),
        "type": "over_allocation",
        "amount": state["reserved"] or state["committed"],
        "cash_on_hand": state["on_hand"],
        "shortfall": state["shortfall"],
        "symbols": [p["symbol"] for p in state.get("pending") or []],
        "note": (
            f"{names} total {_fmt(state['committed'])}, which is "
            f"{_fmt(state['shortfall'])} over the {_fmt(state['starting'])} bankroll. "
            "No Alpaca orders were cancelled or changed."
        ),
    }
    ledger.setdefault("events", []).append(event)
    save_ledger(ledger)
    return ledger


def format_report(state: dict, alpaca: dict | None = None) -> str:
    lines = []
    lines.append("DESK BANKROLL (virtual, used for sizing)")
    lines.append(f"  Starting:          {_fmt(state['starting'])}")
    lines.append(
        f"  Cash:              {_fmt(state['cash'])}  "
        f"( {_fmt(state['on_hand'])} on hand minus {_fmt(state['reserved'])} reserved for queued buys )"
    )
    lines.append(f"  Positions value:   {_fmt(state['positions_value'])}")
    lines.append(f"  Total:             {_fmt(state['total'])}")
    lines.append(f"  P&L:               {_fmt(state['pnl'])}  ({state['pnl_pct']:.2f}%)")
    if state["size_usd"] is not None:
        lines.append(f"  Size:              {_fmt(state['size_usd'])} per trade")
    lines.append(
        f"  Max positions:     {state['max_positions']} (rule) / "
        f"{state['bankroll_capacity']} (bankroll capacity) / "
        f"effective {state['effective_max']}"
    )
    lines.append(
        f"  Open desk trades:  {state['slots_used']} "
        f"({len(state['filled'])} filled, {len(state['pending'])} pending)"
    )
    lines.append(f"  Free slots:        {state['free_slots']}")
    if state["size_usd"] is not None:
        able = "yes" if state["can_open_new"] else "no"
        lines.append(
            f"  New {_fmt(state['size_usd'])} trade:     {able} "
            f"(available cash {_fmt(state['cash'])}"
            f"{'' if state['can_open_new'] else ' < ' + _fmt(state['size_usd'])})"
        )

    if state["filled"]:
        lines.append("  Filled positions:")
        for row in state["filled"]:
            qty = f"{row['qty']:.6f}".rstrip("0").rstrip(".") if row["qty"] is not None else "?"
            last = _fmt(row["last"]) if row["last"] is not None else "n/a"
            lines.append(
                f"    {row['symbol']:5} qty={qty}  cost={_fmt(row['notional'])}  "
                f"last={last}  value={_fmt(row['value'])}  "
                f"unrealized={_fmt(row['unrealized'])}"
            )

    if state["pending"]:
        lines.append("  Queued buys (not cancelled):")
        for row in state["pending"]:
            oid = row["order_id"] or "(no id)"
            lines.append(
                f"    {row['symbol']:5} {_fmt(row['notional'])}  "
                f"status={row['order_status']}  order {oid}"
            )

    if state["over_allocated"]:
        names = ", ".join(p["symbol"] for p in state["pending"]) or "queued trades"
        lines.append("")
        lines.append(
            f"  OVER-ALLOCATION: queued desk buys total {_fmt(state['committed'])}, "
            f"which is {_fmt(state['shortfall'])} over the {_fmt(state['starting'])} bankroll."
        )
        lines.append(
            f"  {names} were already queued (three $50 buys) before the desk "
            "switched to a virtual $100 bankroll."
        )
        lines.append(
            "  No Alpaca orders were cancelled or changed. The ledger records the "
            "shortfall so the conflict is visible."
        )
        lines.append(
            "  To stay within $100, one of the three $50 buys needs to be cancelled "
            "(keep two of DIS, HD, MCD). That takes an explicit yes from Romz; "
            "this desk will not cancel on its own."
        )

    lines.append("")
    lines.append("ALPACA PAPER ACCOUNT (not used for sizing)")
    if not alpaca:
        lines.append("  (not fetched)")
        return "\n".join(lines)

    if alpaca.get("error"):
        lines.append(f"  Fetch error: {alpaca['error']}")
        return "\n".join(lines)

    lines.append(f"  Endpoint:     {alpaca.get('endpoint') or 'https://paper-api.alpaca.markets'}")
    lines.append(f"  Status:       {alpaca.get('status')}")
    cash = alpaca.get("cash")
    equity = alpaca.get("equity")
    buying_power = alpaca.get("buying_power")
    lines.append(f"  Cash:         {cash}")
    lines.append(f"  Equity:       {equity}")
    lines.append(f"  Buying power: {buying_power}")
    positions = alpaca.get("positions") or []
    orders = alpaca.get("orders") or []
    if not positions:
        lines.append("  Positions:    none")
    else:
        lines.append(f"  Positions:    {len(positions)}")
        for pos in positions:
            lines.append(
                "    {sym:6} qty={qty}  avg={avg}  last={price}  "
                "value={value}  unrealized={pl}".format(
                    sym=pos.get("symbol"),
                    qty=pos.get("qty"),
                    avg=pos.get("avg_entry_price"),
                    price=pos.get("current_price"),
                    value=pos.get("market_value"),
                    pl=pos.get("unrealized_pl"),
                )
            )
    if not orders:
        lines.append("  Open orders:  none")
    else:
        lines.append(f"  Open orders:  {len(orders)}")
        for order in orders:
            notional = order.get("notional")
            qty = order.get("qty")
            size = f"notional={notional}" if notional not in (None, "") else f"qty={qty}"
            lines.append(
                "    {sym:6} {side} {typ} {size} status={status} tif={tif}".format(
                    sym=order.get("symbol"),
                    side=order.get("side"),
                    typ=order.get("type") or order.get("order_type"),
                    size=size,
                    status=order.get("status"),
                    tif=order.get("time_in_force"),
                )
            )
    return "\n".join(lines)


def fetch_alpaca_snapshot() -> dict:
    """GET-only paper account snapshot. Never places or cancels."""
    from alpaca_client import PAPER_TRADE_BASE, paper_get

    account = paper_get("/v2/account")
    positions = paper_get("/v2/positions") or []
    orders = paper_get("/v2/orders", {"status": "open", "limit": 100}) or []
    clock = paper_get("/v2/clock")
    return {
        "endpoint": PAPER_TRADE_BASE,
        "status": account.get("status"),
        "cash": account.get("cash"),
        "equity": account.get("equity") or account.get("portfolio_value"),
        "buying_power": account.get("buying_power"),
        "positions": positions,
        "orders": orders,
        "clock": clock,
    }


def short_lines(state: dict) -> list[str]:
    """A few compact lines for morning/night job reports."""
    lines = [
        (
            f"Desk bankroll (virtual, used for sizing): starting {_fmt(state['starting'])}, "
            f"cash {_fmt(state['cash'])}, positions value {_fmt(state['positions_value'])}, "
            f"total {_fmt(state['total'])}, P&L {_fmt(state['pnl'])} ({state['pnl_pct']:.2f}%)."
        )
    ]
    if state["reserved"]:
        lines.append(
            f"Reserved for queued desk buys: {_fmt(state['reserved'])} "
            f"({len(state['pending'])} pending)."
        )
    if state["over_allocated"]:
        names = ", ".join(p["symbol"] for p in state["pending"]) or "queued trades"
        lines.append(
            f"OVER-ALLOCATION: {names} total {_fmt(state['committed'])}, "
            f"{_fmt(state['shortfall'])} over the {_fmt(state['starting'])} bankroll. "
            "No orders were cancelled. Ask Romz which one to cancel."
        )
    lines.append(
        f"New trade sizing: {_fmt(state['size_usd']) if state['size_usd'] is not None else 'n/a'} "
        f"only if desk cash >= that size; free slots {state['free_slots']} "
        f"(effective max {state['effective_max']})."
    )
    return lines
