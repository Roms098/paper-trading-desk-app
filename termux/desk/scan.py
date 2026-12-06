"""Check every stock in stocks.txt against the entry rule in rules.md.

Uses only the standard library (and signals.py / rules_loader.py).

  python3 scan.py --live              fetch the last 300 daily bars from Alpaca
  python3 scan.py --date YYYY-MM-DD   scan as of that date from prices.csv

Prints a ranked table of the stocks that qualify, with the close, the
levels the rule uses, the ATR, and the stop and target each trade would
get (estimated from that day's close). Does not check holdings or limits.
"""

from __future__ import annotations

import argparse
import csv
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from rules_loader import DESK_DIR, load_rules, load_tickers
from signals import RULE_NAMES, evaluate, rank_key

NY = ZoneInfo("America/New_York")


def load_prices_csv(path: Path) -> dict[str, list[dict]]:
    by_symbol: dict[str, list[dict]] = defaultdict(list)
    with path.open() as handle:
        for row in csv.DictReader(handle):
            by_symbol[row["symbol"]].append(
                {
                    "date": row["date"],
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": float(row["volume"] or 0),
                }
            )
    for series in by_symbol.values():
        series.sort(key=lambda r: r["date"])
    return by_symbol


def bars_to_arrays(series: list[dict]) -> tuple[list[str], list[float], list[float], list[float]]:
    dates = [r["date"] for r in series]
    highs = [r["high"] for r in series]
    lows = [r["low"] for r in series]
    closes = [r["close"] for r in series]
    return dates, highs, lows, closes


def fetch_live_bars(symbols: list[str], limit: int = 300) -> dict[str, list[dict]]:
    from alpaca_client import data_get, load_keys

    load_keys()
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=16)
    start = (cutoff.date() - timedelta(days=int(limit * 2.2))).isoformat() + "T00:00:00Z"
    end = cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")
    last_error = None
    payload = None
    for feed in ("sip", "iex"):
        try:
            payload = data_get(
                "/v2/stocks/bars",
                {
                    "symbols": ",".join(symbols),
                    "timeframe": "1Day",
                    "start": start,
                    "end": end,
                    "adjustment": "all",
                    "feed": feed,
                    "limit": 10000,
                },
            )
            if feed == "iex":
                print("Using Alpaca IEX feed; prices may differ slightly from the SIP feed.")
            break
        except SystemExit as exc:
            last_error = exc
            payload = None
    if payload is None:
        raise SystemExit(str(last_error) if last_error else "Alpaca market data failed.")

    bars = payload.get("bars") or {}
    if isinstance(bars, list):
        bars = {symbols[0]: bars}
    now_ny = datetime.now(NY)
    drop_today = now_ny.hour < 16
    today = now_ny.date().isoformat()
    by_symbol: dict[str, list[dict]] = {}
    for symbol, series in bars.items():
        rows = []
        for bar in series or []:
            day = str(bar.get("t") or bar.get("timestamp"))[:10]
            if drop_today and day == today:
                continue
            rows.append(
                {
                    "date": day,
                    "open": bar["o"] if "o" in bar else bar["open"],
                    "high": bar["h"] if "h" in bar else bar["high"],
                    "low": bar["l"] if "l" in bar else bar["low"],
                    "close": bar["c"] if "c" in bar else bar["close"],
                    "volume": bar["v"] if "v" in bar else bar.get("volume", 0),
                }
            )
        rows.sort(key=lambda r: r["date"])
        # Keep the last `limit` complete bars.
        by_symbol[symbol] = rows[-limit:]
    return by_symbol


def as_of_index(dates: list[str], as_of: str) -> int | None:
    if as_of in dates:
        return dates.index(as_of)
    # Use the last session on or before the requested date.
    earlier = [i for i, d in enumerate(dates) if d <= as_of]
    return earlier[-1] if earlier else None


def format_level(value) -> str:
    if value is None or value == float("-inf"):
        return "-"
    if isinstance(value, float):
        if abs(value) < 10 and abs(value) != 0:
            # RSI or a fraction
            if abs(value) <= 1.5 and not (1.5 < abs(value) < 10):
                pass
        return f"{value:.2f}"
    return str(value)


def print_table(rows: list[dict], rule: str) -> None:
    if not rows:
        print(f"No stocks qualify for the {rule} rule on this date.")
        return
    headers = [
        "rank",
        "symbol",
        "date",
        "close",
        "levels",
        "atr",
        "stop",
        "target",
        "6m_gain",
    ]
    print("  ".join(f"{h:>10}" if h != "levels" else f"{h:<40}" for h in headers))
    for i, row in enumerate(rows, start=1):
        gain = row["rank"]
        gain_s = "-" if gain == float("-inf") else f"{gain * 100:.1f}%"
        print(
            f"{i:>10}  {row['symbol']:>10}  {row['date']:>10}  {row['close']:>10.2f}  "
            f"{row['levels_text']:<40}  {row['atr']:>10.2f}  {row['stop']:>10.2f}  "
            f"{row['target']:>10.2f}  {gain_s:>10}"
        )


def levels_text(rule: str, levels: dict) -> str:
    parts = []
    if rule == "breakout":
        if levels.get("prior_high") is not None:
            parts.append(f"55d high {levels['prior_high']:.2f}")
        if levels.get("sma") is not None:
            parts.append(f"SMA200 {levels['sma']:.2f}")
    elif rule == "pullback":
        if levels.get("sma") is not None:
            parts.append(f"SMA200 {levels['sma']:.2f}")
        if levels.get("rsi2") is not None:
            parts.append(f"RSI2 {levels['rsi2']:.1f}")
    elif rule == "oversold":
        if levels.get("rsi14") is not None:
            parts.append(f"RSI14 {levels['rsi14']:.1f}")
    return ", ".join(parts) if parts else "-"


def scan(by_symbol: dict[str, list[dict]], rule: str, as_of: str | None, rules: dict) -> list[dict]:
    tickers = load_tickers()
    results = []
    for symbol in tickers:
        series = by_symbol.get(symbol)
        if not series:
            continue
        dates, highs, lows, closes = bars_to_arrays(series)
        if as_of:
            index = as_of_index(dates, as_of)
        else:
            index = len(dates) - 1
        if index is None:
            continue
        signal = evaluate(rule, highs, lows, closes, index, rules)
        if not signal:
            continue
        entry = signal["close"]
        stop = entry - signal["stop_mult"] * signal["atr"]
        target = entry + signal["target_mult"] * signal["atr"]
        results.append(
            {
                "symbol": symbol,
                "date": dates[index],
                "close": signal["close"],
                "atr": signal["atr"],
                "stop": stop,
                "target": target,
                "rank": signal["rank"],
                "levels": signal["levels"],
                "levels_text": levels_text(rule, signal["levels"]),
                "rule": rule,
            }
        )
    results.sort(key=rank_key, reverse=True)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Scan stocks against the entry rule.")
    parser.add_argument("--live", action="store_true", help="Fetch the last 300 daily bars from Alpaca.")
    parser.add_argument("--date", help="Scan as of this date (YYYY-MM-DD) from prices.csv.")
    parser.add_argument(
        "--rule",
        default=None,
        help="Rule to scan: breakout, pullback, oversold, or all. Default: the rule in rules.md.",
    )
    args = parser.parse_args()
    if args.live and args.date:
        raise SystemExit("Use either --live or --date, not both.")

    rules = load_rules()
    rule_arg = (args.rule or rules["entry_rule"]).lower()
    if rule_arg == "all":
        to_run = list(RULE_NAMES)
    elif rule_arg in RULE_NAMES:
        to_run = [rule_arg]
    else:
        raise SystemExit(f"Unknown rule {rule_arg}. Use breakout, pullback, oversold, or all.")

    if args.live:
        symbols = load_tickers()
        by_symbol = fetch_live_bars(symbols)
        as_of = None
    else:
        path = DESK_DIR / "prices.csv"
        if not path.exists():
            raise SystemExit("prices.csv is missing. Run python3 get_prices.py first, or use --live.")
        by_symbol = load_prices_csv(path)
        as_of = args.date

    for rule in to_run:
        if len(to_run) > 1:
            print(f"\n=== {rule} ===")
        rows = scan(by_symbol, rule, as_of, rules)
        print_table(rows, rule)


if __name__ == "__main__":
    main()
