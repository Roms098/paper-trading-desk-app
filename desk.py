"""Load the committed desk ledger and attach live paper prices.

Read-only: the only Alpaca calls are GET requests to
https://paper-api.alpaca.markets. This module never places, cancels,
or closes orders, and never uses a live endpoint.
"""

from __future__ import annotations

import csv
import json
import os
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

PAPER_TRADE_BASE = "https://paper-api.alpaca.markets"
MANILA = ZoneInfo("Asia/Manila")
ROOT = Path(__file__).resolve().parent
STATE_DIR = ROOT / "state"

# NYSE full-day closures, weekday observances. Enough years for the 30-day rule.
US_MARKET_HOLIDAYS = {
    date(2025, 1, 1),
    date(2025, 1, 20),
    date(2025, 2, 17),
    date(2025, 4, 18),
    date(2025, 5, 26),
    date(2025, 6, 19),
    date(2025, 7, 4),
    date(2025, 9, 1),
    date(2025, 11, 27),
    date(2025, 12, 25),
    date(2026, 1, 1),
    date(2026, 1, 19),
    date(2026, 2, 16),
    date(2026, 4, 3),
    date(2026, 5, 25),
    date(2026, 6, 19),
    date(2026, 7, 3),
    date(2026, 9, 7),
    date(2026, 11, 26),
    date(2026, 12, 25),
    date(2027, 1, 1),
    date(2027, 1, 18),
    date(2027, 2, 15),
    date(2027, 3, 26),
    date(2027, 5, 31),
    date(2027, 6, 18),
    date(2027, 7, 5),
    date(2027, 9, 6),
    date(2027, 11, 25),
    date(2027, 12, 24),
}

DEAD_STATUSES = {
    "canceled",
    "cancelled",
    "expired",
    "rejected",
    "replaced_away",
    "stopped",
}
FILLED_STATUSES = {"filled", "partially_filled"}
OPEN_STATUSES = {
    "new",
    "accepted",
    "pending_new",
    "pending",
    "held",
    "accepted_for_bidding",
    "queued",
}

_cache: dict[str, Any] = {"t": 0.0, "positions": None, "clock": None, "error": None}
_CACHE_SEC = 15.0


def _money(value: float) -> float:
    return round(float(value) + 0.0, 2)


def _to_float(value: Any) -> float | None:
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


def is_filled(trade: dict) -> bool:
    if _status(trade) in DEAD_STATUSES:
        return False
    if _status(trade) in FILLED_STATUSES:
        return True
    if trade.get("entry_date") and _to_float(trade.get("fill_price")):
        return True
    if _to_float(trade.get("qty")) and _to_float(trade.get("fill_price")):
        return True
    return False


def is_pending(trade: dict) -> bool:
    return not is_dead(trade) and not is_filled(trade)


def is_trading_day(day: date) -> bool:
    return day.weekday() < 5 and day not in US_MARKET_HOLIDAYS


def trading_days_since(entry: str, today: date | None = None) -> int | None:
    """Count NYSE sessions strictly after entry_date, through today if a session."""
    if not entry:
        return None
    try:
        start = date.fromisoformat(str(entry)[:10])
    except ValueError:
        return None
    today = today or datetime.now(MANILA).date()
    days = 0
    d = start + timedelta(days=1)
    while d <= today:
        if is_trading_day(d):
            days += 1
        d += timedelta(days=1)
    return days


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text())


def load_open_trades(path: Path | None = None) -> list[dict]:
    path = path or (STATE_DIR / "open_trades.csv")
    if not path.exists():
        return []
    with path.open(newline="") as fh:
        return [{k: (v if v is not None else "") for k, v in row.items()} for row in csv.DictReader(fh)]


def _headers() -> dict[str, str]:
    key = os.environ.get("ALPACA_API_KEY") or ""
    secret = os.environ.get("ALPACA_SECRET_KEY") or ""
    if not key or not secret:
        raise RuntimeError("Alpaca paper keys are not configured on the server.")
    return {
        "APCA-API-KEY-ID": key,
        "APCA-API-SECRET-KEY": secret,
    }


def paper_get(path: str, params: dict | None = None) -> Any:
    """GET only, and only from the Alpaca paper trading API."""
    if not path.startswith("/") or ".." in path or path.startswith("//"):
        raise ValueError("invalid paper API path")
    url = PAPER_TRADE_BASE + path
    if not url.startswith(PAPER_TRADE_BASE + "/"):
        raise RuntimeError("refusing to call a non-paper Alpaca URL")
    response = requests.get(url, headers=_headers(), params=params, timeout=20)
    response.raise_for_status()
    if response.status_code == 204 or not response.content:
        return None
    return response.json()


def _live_snapshot() -> tuple[dict[str, dict], dict | None, str | None]:
    now = time.time()
    if _cache["positions"] is not None and now - _cache["t"] < _CACHE_SEC:
        return _cache["positions"], _cache["clock"], _cache["error"]
    positions: dict[str, dict] = {}
    clock = None
    error = None
    try:
        rows = paper_get("/v2/positions") or []
        if isinstance(rows, dict):
            rows = [rows]
        for row in rows:
            symbol = (row.get("symbol") or "").upper()
            if symbol:
                positions[symbol] = row
        try:
            clock = paper_get("/v2/clock")
        except Exception:
            clock = None
    except Exception as exc:
        error = "Live prices are unavailable right now."
        # Do not include exception details that might leak request info.
        _ = str(exc)
    _cache.update({"t": now, "positions": positions, "clock": clock, "error": error})
    return positions, clock, error


def _realized_pnl(ledger: dict) -> float:
    total = 0.0
    for event in ledger.get("events") or []:
        if event.get("type") in {"realized", "realized_pnl", "close"}:
            amount = _to_float(event.get("amount")) or _to_float(event.get("pnl")) or 0.0
            total += amount
    return _money(total)


def build_desk() -> dict:
    rules = load_json(STATE_DIR / "rules.json", {})
    ledger = load_json(STATE_DIR / "bankroll.json", {})
    closed = load_json(STATE_DIR / "closed_trades.json", [])
    trades = load_open_trades()
    starting = _money(
        rules.get("bankroll_usd")
        if rules.get("bankroll_usd") is not None
        else ledger.get("starting_usd") or 100.0
    )
    size_usd = _money(rules.get("size_usd") or 50.0)
    time_limit = int(rules.get("time_limit_trading_days") or 30)
    realized = _realized_pnl(ledger)

    positions, clock, price_error = _live_snapshot()
    now = datetime.now(MANILA)
    today = now.date()

    filled_rows: list[dict] = []
    pending_rows: list[dict] = []
    cost_basis = 0.0
    reserved = 0.0
    positions_value = 0.0

    for trade in trades:
        symbol = (trade.get("symbol") or "").upper()
        notional = _to_float(trade.get("notional")) or size_usd
        if is_dead(trade):
            continue
        if is_filled(trade):
            qty = _to_float(trade.get("qty"))
            fill = _to_float(trade.get("fill_price"))
            pos = positions.get(symbol) or {}
            last = _to_float(pos.get("current_price") or pos.get("lastday_price"))
            alpaca_qty = _to_float(pos.get("qty"))
            if qty is None and alpaca_qty is not None:
                qty = alpaca_qty
            if qty is None and last and notional:
                qty = notional / last
            if last is not None and qty is not None:
                value = _money(qty * last)
            else:
                value = _money(notional)
            cost_basis += notional
            positions_value += value
            stop = _to_float(trade.get("stop"))
            target = _to_float(trade.get("target"))
            entry_date = (trade.get("entry_date") or "")[:10]
            days_held = trading_days_since(entry_date, today)
            days_left = None if days_held is None else max(0, time_limit - days_held)
            to_stop = _money(last - stop) if last is not None and stop is not None else None
            to_target = _money(target - last) if last is not None and target is not None else None
            filled_rows.append(
                {
                    "symbol": symbol,
                    "side": trade.get("side") or "buy",
                    "notional": _money(notional),
                    "qty": qty,
                    "entry_price": fill,
                    "entry_date": entry_date,
                    "live_price": last,
                    "value": value,
                    "unrealized_pnl": _money(value - notional),
                    "stop": stop,
                    "target": target,
                    "distance_to_stop": to_stop,
                    "distance_to_target": to_target,
                    "days_held": days_held,
                    "time_limit_trading_days": time_limit,
                    "days_left": days_left,
                    "order_status": _status(trade) or "filled",
                    "in_alpaca_positions": bool(pos),
                    "price_source": "alpaca_paper_positions" if last is not None else "cost",
                }
            )
            continue
        if is_pending(trade):
            reserved += notional
            pending_rows.append(
                {
                    "symbol": symbol,
                    "notional": _money(notional),
                    "order_status": _status(trade) or "pending",
                    "stop": _to_float(trade.get("stop")),
                    "target": _to_float(trade.get("target")),
                    "submitted_at": trade.get("submitted_at") or "",
                }
            )

    cost_basis = _money(cost_basis)
    reserved = _money(reserved)
    positions_value = _money(positions_value)
    cash = _money(starting + realized - cost_basis - reserved)
    total = _money(cash + reserved + positions_value)
    pnl = _money(total - starting)
    pnl_pct = (pnl / starting * 100.0) if starting else 0.0
    max_positions = int(rules.get("max_positions") or 5)
    bankroll_capacity = int(starting // size_usd) if size_usd else max_positions
    effective_max = min(max_positions, bankroll_capacity) if max_positions else bankroll_capacity
    slots_used = len(filled_rows) + len(pending_rows)
    cash_slots = int(cash // size_usd) if size_usd and cash >= size_usd else 0
    free_slots = max(0, min(effective_max - slots_used, cash_slots))

    log_path = STATE_DIR / "log_excerpt.md"
    log_excerpt = log_path.read_text() if log_path.exists() else ""

    market = None
    if isinstance(clock, dict):
        market = {
            "is_open": bool(clock.get("is_open")),
            "next_open": clock.get("next_open"),
            "next_close": clock.get("next_close"),
        }

    return {
        "paper_only": True,
        "read_only": True,
        "endpoint": PAPER_TRADE_BASE,
        "updated_at": now.strftime("%Y-%m-%d %H:%M Asia/Manila (UTC+8)"),
        "updated_at_iso": now.isoformat(timespec="minutes"),
        "price_error": price_error,
        "market": market,
        "rules": {
            "bankroll_usd": starting,
            "size_usd": size_usd,
            "max_positions": int(rules.get("max_positions") or 5),
            "stop": rules.get("stop"),
            "target": rules.get("target"),
            "time_limit_trading_days": time_limit,
            "mode": rules.get("mode") or "auto",
            "note": rules.get("note"),
        },
        "bankroll": {
            "starting": starting,
            "cash": cash,
            "reserved": reserved,
            "positions_value": positions_value,
            "total": total,
            "pnl": pnl,
            "pnl_pct": round(pnl_pct, 2),
            "realized": realized,
            "size_usd": size_usd,
            "slots_used": slots_used,
            "effective_max": effective_max,
            "free_slots": free_slots,
        },
        "open_trades": filled_rows,
        "pending_trades": pending_rows,
        "closed_trades": closed if isinstance(closed, list) else [],
        "log_excerpt": log_excerpt,
    }
