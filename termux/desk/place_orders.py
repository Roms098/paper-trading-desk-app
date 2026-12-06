#!/usr/bin/env python3
"""Place, cancel, or sell on the Alpaca PAPER API only.

Hard guard: every trading POST/DELETE uses https://paper-api.alpaca.markets
and refuses the live API or any other base URL. Dedupes buys against open
orders and open positions so a rerun will not double-buy. Never prints keys.
"""

from __future__ import annotations

import argparse
import json
import urllib.error
import urllib.request

from alpaca_client import PAPER_TRADE_BASE, load_keys, paper_get
from bankroll import TRADE_FIELDS, write_open_trades

LIVE_TRADE_BASE = "https://api.alpaca.markets"


def assert_paper_base(base: str | None = None) -> str:
    base = (base or PAPER_TRADE_BASE).rstrip("/")
    if base == LIVE_TRADE_BASE or base == "https://api.alpaca.markets":
        raise SystemExit(
            "Refusing the live Alpaca trading API. This desk is paper only "
            f"({PAPER_TRADE_BASE})."
        )
    if base != PAPER_TRADE_BASE or base != "https://paper-api.alpaca.markets":
        raise SystemExit(
            f"Refusing unexpected trading URL {base}. "
            "This script posts only to https://paper-api.alpaca.markets."
        )
    return base


def _request(method: str, path: str, payload: dict | None = None) -> tuple[dict | None, str | None, int]:
    """POST or DELETE on the paper API. Returns (json_or_none, error, http_status)."""
    if method not in ("POST", "DELETE"):
        raise SystemExit(f"Refusing unexpected HTTP method {method}.")
    if not path.startswith("/v2/"):
        raise SystemExit(f"Refusing unexpected path {path}.")
    base = assert_paper_base(PAPER_TRADE_BASE)
    key, secret = load_keys()
    url = base + path
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "APCA-API-KEY-ID": key,
        "APCA-API-SECRET-KEY": secret,
        "Accept": "application/json",
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read().decode("utf-8")
            data = json.loads(raw) if raw else {}
            return data, None, response.status
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:800]
        return None, f"HTTP {exc.code}. {detail}", exc.code
    except urllib.error.URLError as exc:
        return None, f"URL error: {exc.reason}", 0


def paper_post_order(payload: dict) -> tuple[dict | None, str | None, int]:
    assert_paper_base()
    side = (payload.get("side") or "").lower()
    typ = (payload.get("type") or "").lower()
    tif = (payload.get("time_in_force") or "").lower()
    symbol = (payload.get("symbol") or "").upper()
    if not symbol or side not in ("buy", "sell") or typ != "market" or tif != "day":
        raise SystemExit("Refusing an order that is not a paper market day buy or sell.")
    if side == "buy" and not payload.get("notional"):
        raise SystemExit("Buy orders must use a notional amount.")
    if side == "sell" and not payload.get("qty"):
        raise SystemExit("Sell orders must use qty (full fractional position).")
    return _request("POST", "/v2/orders", payload)


def paper_delete_order(order_id: str) -> tuple[dict | None, str | None, int]:
    assert_paper_base()
    if not order_id or "/" in order_id or ".." in order_id:
        raise SystemExit("Refusing to DELETE an order with an invalid id.")
    return _request("DELETE", f"/v2/orders/{order_id}")


def _same_buy(existing: dict, symbol: str, notional: float) -> bool:
    if (existing.get("symbol") or "").upper() != symbol.upper():
        return False
    if (existing.get("side") or "").lower() != "buy":
        return False
    typ = (existing.get("type") or existing.get("order_type") or "").lower()
    if typ and typ != "market":
        return False
    value = existing.get("notional")
    if value is None:
        return False
    try:
        return abs(float(value) - float(notional)) < 0.01
    except (TypeError, ValueError):
        return False


def _same_sell(existing: dict, symbol: str) -> bool:
    if (existing.get("symbol") or "").upper() != symbol.upper():
        return False
    return (existing.get("side") or "").lower() == "sell"


def _has_position(positions: list[dict], symbol: str) -> dict | None:
    symbol = symbol.upper()
    for pos in positions or []:
        if (pos.get("symbol") or "").upper() == symbol:
            try:
                if float(pos.get("qty") or 0) != 0:
                    return pos
            except (TypeError, ValueError):
                return pos
    return None


def load_book() -> tuple[list[dict], list[dict]]:
    assert_paper_base()
    orders = paper_get("/v2/orders", {"status": "open", "limit": 100}) or []
    positions = paper_get("/v2/positions") or []
    return orders, positions


def place_notional_buy(
    symbol: str,
    notional: float,
    *,
    dry_run: bool = False,
    open_orders: list[dict] | None = None,
    positions: list[dict] | None = None,
) -> dict:
    """Market day buy for a dollar amount. Dedupes vs open orders and positions."""
    assert_paper_base()
    symbol = symbol.upper()
    notional_str = f"{float(notional):.2f}"
    if open_orders is None or positions is None:
        fetched_orders, fetched_positions = load_book()
        if open_orders is None:
            open_orders = fetched_orders
        if positions is None:
            positions = fetched_positions
    existing = next((o for o in open_orders if _same_buy(o, symbol, float(notional))), None)
    if existing is not None:
        return {
            "action": "buy",
            "symbol": symbol,
            "notional": float(notional),
            "status": "skipped",
            "reason": "matching open buy already exists",
            "order_id": existing.get("id") or "",
            "order_status": existing.get("status") or "",
            "dry_run": dry_run,
        }
    held = _has_position(positions, symbol)
    if held is not None:
        return {
            "action": "buy",
            "symbol": symbol,
            "notional": float(notional),
            "status": "skipped",
            "reason": "already has a position",
            "order_id": "",
            "order_status": "",
            "qty": held.get("qty"),
            "dry_run": dry_run,
        }
    payload = {
        "symbol": symbol,
        "side": "buy",
        "type": "market",
        "time_in_force": "day",
        "notional": notional_str,
    }
    if dry_run:
        return {
            "action": "buy",
            "symbol": symbol,
            "notional": float(notional),
            "status": "dry_run",
            "reason": "would POST paper market day buy",
            "payload": payload,
            "order_id": "",
            "order_status": "",
            "dry_run": True,
        }
    order, error, code = paper_post_order(payload)
    if error:
        return {
            "action": "buy",
            "symbol": symbol,
            "notional": float(notional),
            "status": "error",
            "reason": error,
            "http_status": code,
            "order_id": "",
            "order_status": "rejected_or_failed",
            "dry_run": False,
        }
    return {
        "action": "buy",
        "symbol": symbol,
        "notional": float((order or {}).get("notional") or notional),
        "status": "placed",
        "reason": "",
        "order_id": (order or {}).get("id") or "",
        "order_status": (order or {}).get("status") or "",
        "submitted_at": (order or {}).get("submitted_at") or "",
        "dry_run": False,
        "order": order,
    }


def place_qty_sell(
    symbol: str,
    qty,
    *,
    dry_run: bool = False,
    open_orders: list[dict] | None = None,
    positions: list[dict] | None = None,
    reason: str = "",
) -> dict:
    """Market day sell of the full fractional qty. Dedupes vs open sells and missing positions."""
    assert_paper_base()
    symbol = symbol.upper()
    qty_str = str(qty)
    if open_orders is None or positions is None:
        fetched_orders, fetched_positions = load_book()
        if open_orders is None:
            open_orders = fetched_orders
        if positions is None:
            positions = fetched_positions
    existing = next((o for o in open_orders if _same_sell(o, symbol)), None)
    if existing is not None:
        return {
            "action": "sell",
            "symbol": symbol,
            "qty": qty_str,
            "status": "skipped",
            "reason": "open sell already exists",
            "order_id": existing.get("id") or "",
            "order_status": existing.get("status") or "",
            "exit_reason": reason,
            "dry_run": dry_run,
        }
    held = _has_position(positions, symbol)
    if held is None:
        return {
            "action": "sell",
            "symbol": symbol,
            "qty": qty_str,
            "status": "skipped",
            "reason": "no paper position to sell",
            "order_id": "",
            "order_status": "",
            "exit_reason": reason,
            "dry_run": dry_run,
        }
    payload = {
        "symbol": symbol,
        "side": "sell",
        "type": "market",
        "time_in_force": "day",
        "qty": qty_str,
    }
    if dry_run:
        return {
            "action": "sell",
            "symbol": symbol,
            "qty": qty_str,
            "status": "dry_run",
            "reason": "would POST paper market day sell of full fractional qty",
            "payload": payload,
            "order_id": "",
            "order_status": "",
            "exit_reason": reason,
            "dry_run": True,
        }
    order, error, code = paper_post_order(payload)
    if error:
        return {
            "action": "sell",
            "symbol": symbol,
            "qty": qty_str,
            "status": "error",
            "reason": error,
            "http_status": code,
            "order_id": "",
            "order_status": "rejected_or_failed",
            "exit_reason": reason,
            "dry_run": False,
        }
    return {
        "action": "sell",
        "symbol": symbol,
        "qty": qty_str,
        "status": "placed",
        "reason": "",
        "order_id": (order or {}).get("id") or "",
        "order_status": (order or {}).get("status") or "",
        "submitted_at": (order or {}).get("submitted_at") or "",
        "exit_reason": reason,
        "dry_run": False,
        "order": order,
    }


def cancel_order(order_id: str, *, dry_run: bool = False, symbol: str = "") -> dict:
    assert_paper_base()
    if dry_run:
        return {
            "action": "cancel",
            "symbol": symbol,
            "order_id": order_id,
            "status": "dry_run",
            "reason": "would DELETE the paper order",
            "dry_run": True,
        }
    _data, error, code = paper_delete_order(order_id)
    if error and code not in (204,):
        return {
            "action": "cancel",
            "symbol": symbol,
            "order_id": order_id,
            "status": "error",
            "reason": error,
            "http_status": code,
            "dry_run": False,
        }
    return {
        "action": "cancel",
        "symbol": symbol,
        "order_id": order_id,
        "status": "cancelled",
        "reason": "",
        "http_status": code or 204,
        "dry_run": False,
    }


def main() -> None:
    assert_paper_base()
    parser = argparse.ArgumentParser(description="Paper-only order helper.")
    parser.add_argument("action", choices=("buy", "sell", "cancel"))
    parser.add_argument("target", help="Symbol for buy/sell, or order id for cancel.")
    parser.add_argument("--notional", type=float, default=50.0)
    parser.add_argument("--qty", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.action == "buy":
        result = place_notional_buy(args.target, args.notional, dry_run=args.dry_run)
    elif args.action == "sell":
        if not args.qty:
            raise SystemExit("sell requires --qty")
        result = place_qty_sell(args.target, args.qty, dry_run=args.dry_run)
    else:
        result = cancel_order(args.target, dry_run=args.dry_run)
    # Never dump raw headers; result dict has no keys.
    print(json.dumps({k: v for k, v in result.items() if k != "order"}, indent=2))


if __name__ == "__main__":
    main()
