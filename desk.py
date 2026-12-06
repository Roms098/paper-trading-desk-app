"""Load the committed desk ledger and attach live paper prices.

Read-only: the only Alpaca calls are GET requests to
https://paper-api.alpaca.markets. This module never places, cancels,
or closes orders, and never uses a live Alpaca endpoint.
If paper prices fail, it may read public Nasdaq quotes as a fallback.
"""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import time
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

PAPER_TRADE_BASE = "https://paper-api.alpaca.markets"
DATA_ALPACA_BASE = "https://data.alpaca.markets"
MANILA = ZoneInfo("Asia/Manila")
ROOT = Path(__file__).resolve().parent


def state_dir() -> Path:
    """Ledger folder. Defaults to ./state (Render). Termux may set PAPER_DESK_STATE_DIR."""
    override = (os.environ.get("PAPER_DESK_STATE_DIR") or "").strip()
    if override:
        return Path(override)
    return ROOT / "state"


STATE_DIR = ROOT / "state"  # default path; prefer state_dir() so an override is honored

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
    path = path or (state_dir() / "open_trades.csv")
    if not path.exists():
        return []
    with path.open(newline="") as fh:
        return [{k: (v if v is not None else "") for k, v in row.items()} for row in csv.DictReader(fh)]


log = logging.getLogger("paper-desk")

NASDAQ_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
}

_health: dict[str, Any] = {
    "t": 0.0,
    "alpaca_ok": False,
    "alpaca_status": None,
    "alpaca_keys_present": False,
    "price_source": None,
}


# Per-request keys from the signed-in browser. Never logged or cached.
_request_alpaca: ContextVar[tuple[str, str] | None] = ContextVar("request_alpaca", default=None)
_request_key_error: ContextVar[str | None] = ContextVar("request_key_error", default=None)


class AlpacaError(RuntimeError):

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _clean_secret(value: str | None) -> str:
    # Strip quotes, spaces, and newlines that often sneak in when pasting keys.
    text = (value or "").strip().strip('"').strip("'")
    return re.sub(r"\s+", "", text)


def alpaca_keys_present() -> bool:
    """True when server env keys are set. Does not inspect request headers."""
    key = _clean_secret(os.environ.get("ALPACA_API_KEY"))
    secret = _clean_secret(os.environ.get("ALPACA_SECRET_KEY"))
    return bool(key and secret)


def using_device_keys() -> bool:
    return _request_alpaca.get() is not None


def client_key_error() -> str | None:
    return _request_key_error.get()


def clear_request_keys() -> None:
    _request_alpaca.set(None)
    _request_key_error.set(None)


def bind_request_keys(key_header: str | None, secret_header: str | None) -> None:
    """Use browser-supplied paper keys for this request only. Never stores them."""
    clear_request_keys()
    key = _clean_secret(key_header)
    secret = _clean_secret(secret_header)
    if not key and not secret:
        return
    if not key or not secret:
        _request_key_error.set("Enter both the paper Key ID and Secret Key.")
        return
    if not key.startswith("PK"):
        _request_key_error.set("Use paper keys only. The Key ID should start with PK.")
        return
    _request_alpaca.set((key, secret))


def _headers() -> dict[str, str]:
    pair = _request_alpaca.get()
    if pair is not None:
        return {
            "APCA-API-KEY-ID": pair[0],
            "APCA-API-SECRET-KEY": pair[1],
        }
    key = _clean_secret(os.environ.get("ALPACA_API_KEY"))
    secret = _clean_secret(os.environ.get("ALPACA_SECRET_KEY"))
    if not key or not secret:
        raise AlpacaError(
            "Alpaca keys are not connected. Tap Connect Alpaca and paste your paper Key ID (starts with PK) and Secret Key.",
            status=None,
        )
    return {
        "APCA-API-KEY-ID": key,
        "APCA-API-SECRET-KEY": secret,
    }


def _alpaca_message(status: int | None, missing: bool = False) -> str:
    if missing or (status is None and not alpaca_keys_present() and not using_device_keys()):
        return (
            "Alpaca keys are not connected. Tap Connect Alpaca and paste your "
            "paper Key ID (starts with PK) and Secret Key."
        )
    if status == 401:
        return "Alpaca keys rejected (401). Use paper keys from the Alpaca paper dashboard."
    if status == 403:
        return "Alpaca keys rejected (403). Use paper keys from the Alpaca paper dashboard."
    if status:
        return f"Alpaca paper API returned {status}."
    return "Alpaca paper prices are unavailable."


def _alpaca_get(base: str, path: str, params: dict | None = None) -> Any:
    """GET only, and only to the paper trade API or the Alpaca data API."""
    if base not in {PAPER_TRADE_BASE, DATA_ALPACA_BASE}:
        raise RuntimeError("refusing to call an unknown Alpaca host")
    if not path.startswith("/") or ".." in path or path.startswith("//"):
        raise ValueError("invalid Alpaca API path")
    url = base + path
    if not url.startswith(base + "/"):
        raise RuntimeError("refusing to call a non-Alpaca URL")
    try:
        response = requests.get(url, headers=_headers(), params=params, timeout=20)
    except AlpacaError:
        raise
    except requests.RequestException as exc:
        log.warning("Alpaca GET %s failed: %s", path, type(exc).__name__)
        raise AlpacaError("Alpaca paper API request failed.", status=None) from exc
    if response.status_code >= 400:
        log.warning("Alpaca GET %s returned %s", path, response.status_code)
        raise AlpacaError(_alpaca_message(response.status_code), status=response.status_code)
    log.info("Alpaca GET %s returned %s", path, response.status_code)
    if response.status_code == 204 or not response.content:
        return None
    return response.json()


def paper_get(path: str, params: dict | None = None) -> Any:
    """GET only, and only from the Alpaca paper trading API."""
    return _alpaca_get(PAPER_TRADE_BASE, path, params)


def data_get(path: str, params: dict | None = None) -> Any:
    """GET only, and only from the Alpaca market data API."""
    return _alpaca_get(DATA_ALPACA_BASE, path, params)


def _parse_money(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def fetch_nasdaq_last(symbols: list[str]) -> dict[str, float]:
    """Public last sale from Nasdaq's quote API. No keys, not Alpaca."""
    prices: dict[str, float] = {}
    for i, raw in enumerate(symbols):
        symbol = (raw or "").upper().strip()
        if not symbol or symbol in prices:
            continue
        classes = ("etf", "stocks") if symbol == "SPY" else ("stocks", "etf")
        found = None
        for asset in classes:
            url = f"https://api.nasdaq.com/api/quote/{symbol}/info?assetclass={asset}"
            try:
                response = requests.get(url, headers=NASDAQ_HEADERS, timeout=15)
                if response.status_code != 200:
                    log.warning("Nasdaq info %s (%s) returned %s", symbol, asset, response.status_code)
                    continue
                payload = response.json()
            except (requests.RequestException, ValueError) as exc:
                log.warning("Nasdaq info %s failed: %s", symbol, type(exc).__name__)
                continue
            primary = ((payload.get("data") or {}).get("primaryData") or {})
            price = _parse_money(primary.get("lastSalePrice") or primary.get("previousClose"))
            if price and price > 0:
                found = price
                break
        if found is None:
            # Last daily close from the same public feed the desk uses.
            for asset in classes:
                url = (
                    f"https://api.nasdaq.com/api/quote/{symbol}/historical"
                    f"?assetclass={asset}&limit=5"
                )
                try:
                    response = requests.get(url, headers=NASDAQ_HEADERS, timeout=20)
                    if response.status_code != 200:
                        continue
                    payload = response.json()
                except (requests.RequestException, ValueError):
                    continue
                rows = ((payload.get("data") or {}).get("tradesTable") or {}).get("rows") or []
                if not rows:
                    continue
                close = _parse_money((rows[0] or {}).get("close"))
                if close and close > 0:
                    found = close
                    break
        if found is not None:
            prices[symbol] = found
            log.info("Nasdaq last sale for %s ok", symbol)
        else:
            log.warning("Nasdaq had no last sale for %s", symbol)
        if i + 1 < len(symbols):
            time.sleep(0.15)
    return prices


def _record_health(*, ok: bool, status: int | None, source: str | None) -> None:
    _health.update(
        {
            "t": time.time(),
            "alpaca_ok": ok,
            "alpaca_status": status,
            "alpaca_keys_present": alpaca_keys_present(),
            "price_source": source,
        }
    )


def price_health() -> dict[str, Any]:
    """Sanitized probe for /healthz. No secrets, no desk balances."""
    now = time.time()
    if now - _health["t"] < _CACHE_SEC and _health["t"]:
        return {
            "alpaca_keys_present": alpaca_keys_present(),
            "alpaca_ok": bool(_health["alpaca_ok"]),
            "alpaca_status": _health["alpaca_status"],
            "price_source": _health["price_source"],
        }
    status = None
    ok = False
    source = None
    if not alpaca_keys_present():
        log.warning("Alpaca paper keys are not set (ALPACA_API_KEY and/or ALPACA_SECRET_KEY).")
        _record_health(ok=False, status=None, source=None)
        return {
            "alpaca_keys_present": False,
            "alpaca_ok": False,
            "alpaca_status": None,
            "price_source": None,
        }
    try:
        paper_get("/v2/clock")
        ok = True
        status = 200
        source = "alpaca_paper"
    except AlpacaError as exc:
        status = exc.status
        ok = False
    _record_health(ok=ok, status=status, source=source)
    return {
        "alpaca_keys_present": True,
        "alpaca_ok": ok,
        "alpaca_status": status,
        "price_source": source,
    }


def check_alpaca() -> dict[str, Any]:
    """Logged-in probe. Returns only status, never keys."""
    err = client_key_error()
    if err:
        return {"ok": False, "alpaca_status": None, "error": err, "source": "device"}
    if using_device_keys():
        source = "device"
    elif alpaca_keys_present():
        source = "server"
    else:
        return {
            "ok": False,
            "alpaca_status": None,
            "error": _alpaca_message(None, missing=True),
            "source": "none",
        }
    try:
        paper_get("/v2/clock")
        return {"ok": True, "alpaca_status": 200, "source": source}
    except AlpacaError as exc:
        return {
            "ok": False,
            "alpaca_status": exc.status,
            "error": _alpaca_message(exc.status),
            "source": source,
        }


def _live_snapshot(symbols: list[str] | None = None) -> tuple[dict[str, dict], dict | None, str | None, dict[str, float], str]:

    now = time.time()
    device = using_device_keys()
    key_err = client_key_error()
    # Never reuse the process cache for device-supplied keys.
    if not device and not key_err and _cache["positions"] is not None and now - _cache["t"] < _CACHE_SEC:
        return (
            _cache["positions"],
            _cache["clock"],
            _cache["error"],
            _cache.get("prices") or {},
            _cache.get("source") or "cost",
        )
    positions: dict[str, dict] = {}
    clock = None
    error = None
    prices: dict[str, float] = {}
    source = "cost"
    missing = not device and not alpaca_keys_present()
    if key_err:
        error = key_err
        log.warning("Alpaca device keys were rejected before the request.")
    else:
        try:
            rows = paper_get("/v2/positions") or []
            if isinstance(rows, dict):
                rows = [rows]
            for row in rows:
                symbol = (row.get("symbol") or "").upper()
                if symbol:
                    positions[symbol] = row
                    last = _to_float(row.get("current_price") or row.get("lastday_price"))
                    if last:
                        prices[symbol] = last
            source = "alpaca_paper"
            try:
                clock = paper_get("/v2/clock")
            except AlpacaError as exc:
                log.warning("Alpaca GET /v2/clock failed with %s", exc.status or "an error")
            if not device:
                _record_health(ok=True, status=200, source="alpaca_paper")
        except AlpacaError as exc:
            error = _alpaca_message(exc.status, missing=missing)
            log.warning("Alpaca positions failed: %s", error)
            if not device:
                _record_health(ok=False, status=exc.status, source=None)
        except Exception:
            error = "Alpaca paper prices are unavailable."
            log.warning("Alpaca positions failed with an unexpected error.")
            if not device:
                _record_health(ok=False, status=None, source=None)

    needed = [(s or "").upper() for s in (symbols or []) if s]
    missing_px = [s for s in needed if s not in prices]
    if error or missing_px:
        try:
            nasdaq = fetch_nasdaq_last(missing_px or needed)
        except Exception:
            nasdaq = {}
            log.warning("Nasdaq public price fallback failed.")
        for symbol, last in nasdaq.items():
            prices[symbol] = last
        if nasdaq:
            if error:
                error = error + " Showing Nasdaq public prices."
                source = "nasdaq"
            elif missing_px and any(s in nasdaq for s in missing_px):
                source = "alpaca_paper+nasdaq"
            _health["price_source"] = source
        elif error:
            error = error + " Nasdaq public prices were also unavailable."

    if not device and not key_err:
        _cache.update(
            {
                "t": now,
                "positions": positions,
                "clock": clock,
                "error": error,
                "prices": prices,
                "source": source,
            }
        )
    return positions, clock, error, prices, source


def _realized_pnl(ledger: dict) -> float:
    total = 0.0
    for event in ledger.get("events") or []:
        if event.get("type") in {"realized", "realized_pnl", "close"}:
            amount = _to_float(event.get("amount")) or _to_float(event.get("pnl")) or 0.0
            total += amount
    return _money(total)


def build_desk() -> dict:
    rules = load_json(state_dir() / "rules.json", {})
    ledger = load_json(state_dir() / "bankroll.json", {})
    closed = load_json(state_dir() / "closed_trades.json", [])
    trades = load_open_trades()
    wanted = [(t.get("symbol") or "").upper() for t in trades if not is_dead(t)]
    positions, clock, price_error, live_prices, price_source = _live_snapshot(wanted)
    starting = _money(
        rules.get("bankroll_usd")
        if rules.get("bankroll_usd") is not None
        else ledger.get("starting_usd") or 100.0
    )
    size_usd = _money(rules.get("size_usd") or 50.0)
    time_limit = int(rules.get("time_limit_trading_days") or 30)
    realized = _realized_pnl(ledger)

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
            if last is None:
                last = live_prices.get(symbol)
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
                    "price_source": (
                        "alpaca_paper_positions"
                        if pos and _to_float(pos.get("current_price") or pos.get("lastday_price")) is not None
                        else ("nasdaq" if live_prices.get(symbol) is not None else "cost")
                    ),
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

    log_path = state_dir() / "log_excerpt.md"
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
        "price_source": price_source,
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
