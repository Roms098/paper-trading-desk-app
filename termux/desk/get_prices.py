"""Download daily prices for every stock in stocks.txt, plus SPY.

Tries Alpaca market data first (split- and dividend-adjusted). If keys are
missing or Alpaca refuses, falls back to Stooq public daily prices so the
backtest can still run. Saves prices.csv with columns:
date, symbol, open, high, low, close, volume.

Uses only the standard library.
"""

from __future__ import annotations

import csv
import time
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from rules_loader import DESK_DIR, load_tickers

NY = ZoneInfo("America/New_York")
OUT = DESK_DIR / "prices.csv"


def _end_cutoff() -> datetime:
    """Free Alpaca data can't include the last 15 minutes; stay 16 minutes back."""
    return datetime.now(timezone.utc) - timedelta(minutes=16)


def _drop_today_if_open(rows: list[dict], now_ny: datetime | None = None) -> list[dict]:
    """Before the close, today's bar is unfinished, so drop it."""
    now_ny = now_ny or datetime.now(NY)
    today = now_ny.date().isoformat()
    # Regular US equity session closes at 16:00 America/New_York. Weekends are closed.
    market_closed = now_ny.weekday() >= 5 or now_ny.hour >= 16
    if market_closed:
        return rows
    return [row for row in rows if row["date"] != today]


def _date_window() -> tuple[date, date]:
    # Five years of test days, plus about 300 trading days of warmup (~430 calendar days).
    end = _end_cutoff().astimezone(NY).date()
    start = end - timedelta(days=365 * 5 + 430)
    return start, end



def rfc3339(dt: datetime) -> str:
    """RFC3339 with a colon in the UTC offset. Alpaca rejects strftime %z (-0500)."""
    if dt.tzinfo is None:
        raise ValueError("rfc3339() needs a timezone-aware datetime")
    text = dt.isoformat(timespec="seconds")
    # Guard: if a future Python/platform emits +0000, insert the missing colon.
    if len(text) >= 5 and text[-5] in "+-" and text[-3] != ":":
        text = text[:-2] + ":" + text[-2:]
    return text


def alpaca_time_window() -> tuple[str, str]:
    """Inclusive start and exclusive-enough end timestamps Alpaca will accept."""
    start, end = _date_window()
    cutoff = _end_cutoff().astimezone(NY)
    start_dt = datetime.combine(start, datetime.min.time(), tzinfo=NY)
    if cutoff.date() == end:
        end_dt = cutoff
    else:
        end_dt = datetime.combine(end, datetime.strptime("23:59:59", "%H:%M:%S").time(), tzinfo=NY)
    return rfc3339(start_dt), rfc3339(end_dt)


def _warn_fallback(reason: str, dest: str) -> None:
    msg = (
        f"WARNING: Alpaca market data failed ({reason}). "
        f"Falling back to public {dest} daily prices. "
        "These can differ from Alpaca (IEX/SIP) prints, so signals and marks "
        "may not match the paper account."
    )
    print(msg, flush=True)
    print(msg, file=sys.stderr, flush=True)


def fetch_alpaca(symbols: list[str]) -> tuple[list[dict], str]:
    from alpaca_client import DATA_BASE, data_get, load_keys

    load_keys()  # fail early with a clear message if keys are missing
    start_ts, end_ts = alpaca_time_window()

    last_error = None
    for feed in ("sip", "iex"):
        try:
            rows = _fetch_alpaca_feed(symbols, start_ts, end_ts, feed)
            return rows, feed
        except SystemExit as exc:
            last_error = exc
            print(f"Alpaca feed={feed} refused ({exc}). Trying the next source...", file=sys.stderr)
    raise SystemExit(str(last_error) if last_error else "Alpaca market data failed.")


def _fetch_alpaca_feed(symbols: list[str], start_ts: str, end_ts: str, feed: str) -> list[dict]:
    from alpaca_client import data_get

    rows: list[dict] = []
    page_token = None
    while True:
        params = {
            "symbols": ",".join(symbols),
            "timeframe": "1Day",
            "start": start_ts,
            "end": end_ts,
            "adjustment": "all",
            "feed": feed,
            "limit": 10000,
        }
        if page_token:
            params["page_token"] = page_token
        payload = data_get("/v2/stocks/bars", params)
        bars = payload.get("bars") or {}
        if isinstance(bars, list):
            # Single-symbol shape
            bars = {symbols[0]: bars}
        for symbol, series in bars.items():
            for bar in series or []:
                stamp = bar.get("t") or bar.get("timestamp")
                day = str(stamp)[:10]
                rows.append(
                    {
                        "date": day,
                        "symbol": symbol,
                        "open": bar["o"] if "o" in bar else bar["open"],
                        "high": bar["h"] if "h" in bar else bar["high"],
                        "low": bar["l"] if "l" in bar else bar["low"],
                        "close": bar["c"] if "c" in bar else bar["close"],
                        "volume": bar["v"] if "v" in bar else bar.get("volume", 0),
                    }
                )
        page_token = payload.get("next_page_token")
        if not page_token:
            break
    return rows



def _parse_money(value) -> float:
    return float(str(value).replace("$", "").replace(",", "").strip())


def fetch_nasdaq(symbols: list[str]) -> list[dict]:
    """Public daily prices from Nasdaq's historical quote API (often split-adjusted)."""
    start, end = _date_window()
    rows: list[dict] = []
    for i, symbol in enumerate(symbols):
        classes = ("etf", "stocks") if symbol == "SPY" else ("stocks", "etf")
        got = None
        last_err = None
        for asset in classes:
            url = (
                "https://api.nasdaq.com/api/quote/"
                + urllib.parse.quote(symbol)
                + "/historical?assetclass="
                + asset
                + "&fromdate="
                + start.isoformat()
                + "&todate="
                + end.isoformat()
                + "&limit=9999"
            )
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                    "Accept": "application/json",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    payload = json.loads(response.read().decode("utf-8"))
            except urllib.error.URLError as exc:
                last_err = exc
                continue
            table = ((payload.get("data") or {}).get("tradesTable") or {}).get("rows") or []
            if table:
                got = table
                break
        if not got:
            print(f"  Nasdaq {symbol}: 0 days ({last_err or 'no rows'})", file=sys.stderr)
            continue
        count = 0
        for rec in got:
            raw_date = rec.get("date") or ""
            try:
                month, day, year = raw_date.split("/")
                day_iso = f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
                d = date.fromisoformat(day_iso)
            except ValueError:
                continue
            if d < start or d > end:
                continue
            try:
                rows.append(
                    {
                        "date": day_iso,
                        "symbol": symbol,
                        "open": _parse_money(rec["open"]),
                        "high": _parse_money(rec["high"]),
                        "low": _parse_money(rec["low"]),
                        "close": _parse_money(rec["close"]),
                        "volume": int(_parse_money(rec.get("volume") or 0)),
                    }
                )
                count += 1
            except (KeyError, ValueError):
                continue
        print(f"  Nasdaq {symbol}: {count} days")
        if i + 1 < len(symbols):
            time.sleep(0.2)
    return rows


def fetch_stooq(symbols: list[str]) -> list[dict]:
    """Public daily prices from Stooq, used when Alpaca data isn't available."""
    start, end = _date_window()
    rows: list[dict] = []
    for symbol in symbols:
        url = "https://stooq.com/q/d/l/?s=" + urllib.parse.quote(symbol.lower() + ".us") + "&i=d"
        request = urllib.request.Request(url, headers={"User-Agent": "trading-desk/1.0"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                text = response.read().decode("utf-8", errors="replace")
        except urllib.error.URLError as exc:
            print(f"  Stooq failed for {symbol}: {exc.reason}", file=sys.stderr)
            continue
        reader = csv.DictReader(text.splitlines())
        count = 0
        for rec in reader:
            day = rec.get("Date") or rec.get("date")
            if not day:
                continue
            try:
                d = date.fromisoformat(day)
            except ValueError:
                continue
            if d < start or d > end:
                continue
            try:
                rows.append(
                    {
                        "date": day,
                        "symbol": symbol,
                        "open": float(rec["Open"]),
                        "high": float(rec["High"]),
                        "low": float(rec["Low"]),
                        "close": float(rec["Close"]),
                        "volume": int(float(rec.get("Volume") or 0)),
                    }
                )
                count += 1
            except (KeyError, ValueError):
                continue
        print(f"  Stooq {symbol}: {count} days")
    return rows


def summarize(rows: list[dict], symbols: list[str]) -> None:
    by_symbol: dict[str, list[str]] = {s: [] for s in symbols}
    for row in rows:
        by_symbol.setdefault(row["symbol"], []).append(row["date"])
    spy_dates = set(by_symbol.get("SPY", []))
    print("Days downloaded:")
    for symbol in symbols:
        days = sorted(set(by_symbol.get(symbol, [])))
        print(f"  {symbol:6} {len(days):5} days", end="")
        flags = []
        if not days:
            flags.append("NO DATA")
        else:
            print(f"  {days[0]} to {days[-1]}", end="")
            # Flag large calendar gaps and missing SPY days.
            gap_count = 0
            for i in range(1, len(days)):
                prev = date.fromisoformat(days[i - 1])
                cur = date.fromisoformat(days[i])
                if (cur - prev).days >= 8:
                    gap_count += 1
            if gap_count:
                flags.append(f"{gap_count} gap(s) of 8+ calendar days")
            if spy_dates:
                missing = len(spy_dates - set(days))
                if missing:
                    flags.append(f"missing {missing} SPY session(s)")
        if flags:
            print("  FLAGS: " + "; ".join(flags))
        else:
            print()


def save(rows: list[dict]) -> None:
    rows = sorted(rows, key=lambda r: (r["date"], r["symbol"]))
    with OUT.open("w", newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=["date", "symbol", "open", "high", "low", "close", "volume"]
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    print(f"Wrote {len(rows)} rows to {OUT}")


def main() -> None:
    symbols = load_tickers()
    if "SPY" not in symbols:
        symbols = symbols + ["SPY"]
    source = "unknown"
    rows: list[dict] = []
    try:
        rows, feed = fetch_alpaca(symbols)
        source = f"alpaca:{feed}"
        if feed == "iex":
            print("Using Alpaca IEX feed; prices may differ slightly from the SIP feed.")
    except SystemExit as exc:
        _warn_fallback(exc, "Nasdaq")
        rows = fetch_nasdaq(symbols)
        source = "nasdaq"
        if not rows:
            _warn_fallback("Nasdaq returned no rows", "Stooq")
            rows = fetch_stooq(symbols)
            source = "stooq"
        if not rows:
            raise SystemExit("Could not download prices from Alpaca, Nasdaq, or Stooq.") from None
    rows = _drop_today_if_open(rows)
    if not rows:
        raise SystemExit("No price rows after dropping an unfinished today's bar.")
    print(f"Source: {source}")
    summarize(rows, symbols)
    save(rows)


if __name__ == "__main__":
    main()
