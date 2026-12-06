"""Read-only check of the Alpaca paper account: cash, positions, open orders.

Never places, cancels, or closes anything. Confirms the paper endpoint.
"""

from __future__ import annotations

from alpaca_client import PAPER_TRADE_BASE, paper_get


def main() -> None:
    account = paper_get("/v2/account")
    positions = paper_get("/v2/positions")
    orders = paper_get("/v2/orders", {"status": "open", "limit": 100})

    status = account.get("status", "unknown")
    currency = account.get("currency", "USD")
    cash = account.get("cash")
    equity = account.get("equity") or account.get("portfolio_value")
    buying_power = account.get("buying_power")
    pdt = account.get("pattern_day_trader")
    blocked = account.get("trading_blocked") or account.get("account_blocked")

    print("Alpaca paper account (not used for sizing)")
    print(f"Endpoint:     {PAPER_TRADE_BASE}")
    print("Confirmed:    paper account (keys were accepted by the paper API)")
    print(f"Status:       {status}")
    print(f"Currency:     {currency}")
    print(f"Cash:         {cash}")
    print(f"Equity:       {equity}")
    print(f"Buying power: {buying_power}")
    print(f"PDT flag:     {pdt}")
    print(f"Blocked:      {blocked}")
    print()

    if not positions:
        print("Open positions: none")
    else:
        print(f"Open positions: {len(positions)}")
        for pos in positions:
            print(
                "  {sym:6} qty={qty}  avg={avg}  last={price}  "
                "value={value}  unrealized={pl}".format(
                    sym=pos.get("symbol"),
                    qty=pos.get("qty"),
                    avg=pos.get("avg_entry_price"),
                    price=pos.get("current_price"),
                    value=pos.get("market_value"),
                    pl=pos.get("unrealized_pl"),
                )
            )
    print()

    if not orders:
        print("Open orders: none")
    else:
        print(f"Open orders: {len(orders)}")
        for order in orders:
            print(
                "  {sym:6} {side} {typ} qty={qty} status={status} "
                "limit={limit} stop={stop} tif={tif}".format(
                    sym=order.get("symbol"),
                    side=order.get("side"),
                    typ=order.get("type") or order.get("order_type"),
                    qty=order.get("qty"),
                    status=order.get("status"),
                    limit=order.get("limit_price"),
                    stop=order.get("stop_price"),
                    tif=order.get("time_in_force"),
                )
            )

    if blocked:
        print("\nWarning: the account reports it is blocked. Place nothing.")

    print()
    from bankroll import (
        compute_state,
        format_report,
        initialize_ledger,
        load_open_trades,
    )
    from rules_loader import load_rules
    rules = load_rules()
    starting = rules.get("bankroll_usd") if rules.get("bankroll_usd") is not None else 100.0
    state = compute_state(
        rules=rules,
        trades=load_open_trades(),
        ledger=initialize_ledger(starting_usd=starting),
    )
    # First section of format_report is the desk bankroll, before the Alpaca block.
    report = format_report(state, alpaca=None)
    desk_only, _, _ = report.partition("\nALPACA PAPER ACCOUNT")
    print(desk_only.rstrip())


if __name__ == "__main__":
    main()
