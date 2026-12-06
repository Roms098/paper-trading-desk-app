"""Load the rulebook from rules.md and the ticker list from stocks.txt."""

from __future__ import annotations

import re
from pathlib import Path

DESK_DIR = Path(__file__).resolve().parent

DEFAULTS = {
    "size_pct": 20.0,
    "size_usd": None,
    "stop_atr_mult": 2.0,
    "target_atr_mult": 4.0,
    "atr_period": 14,
    "time_limit_days": 30,
    "max_positions": 5,
    "daily_limit_pct": 3.0,
    "entry_rule": "breakout",
    "breakout_lookback": 55,
    "sma_period": 200,
    "rank_lookback": 126,
    "mode": "alert",
    "cost_pct": 0.05,
    "bankroll_usd": None,
}


def _header_lines(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if line.startswith("## "):
            break
        if ":" not in line or line.startswith("#"):
            continue
        name, _, value = line.partition(":")
        name = name.strip().lower()
        value = value.strip()
        if name and value:
            fields[name] = value
    return fields


def load_rules(path: Path | None = None) -> dict:
    path = path or (DESK_DIR / "rules.md")
    fields = _header_lines(path.read_text())
    rules = dict(DEFAULTS)

    size = fields.get("size", "")
    mu = re.search(r"\$\s*([0-9]+(?:\.[0-9]+)?)", size)
    if mu:
        rules["size_usd"] = float(mu.group(1))
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*%", size)
    if m:
        rules["size_pct"] = float(m.group(1))

    stop = fields.get("stop", "")
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*x\s*ATR\s*\(\s*([0-9]+)\s*\)", stop, re.I)
    if m:
        rules["stop_atr_mult"] = float(m.group(1))
        rules["atr_period"] = int(m.group(2))

    target = fields.get("target", "")
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*x\s*ATR\s*\(\s*([0-9]+)\s*\)", target, re.I)
    if m:
        rules["target_atr_mult"] = float(m.group(1))
        rules["atr_period"] = int(m.group(2))

    time_limit = fields.get("time limit", "")
    m = re.search(r"after\s+([0-9]+)\s+trading days", time_limit, re.I)
    if m:
        rules["time_limit_days"] = int(m.group(1))

    limits = fields.get("limits", "")
    m = re.search(r"([0-9]+)\s+positions", limits, re.I)
    if m:
        rules["max_positions"] = int(m.group(1))
    m = re.search(r"down\s+([0-9]+(?:\.[0-9]+)?)\s*%", limits, re.I)
    if m:
        rules["daily_limit_pct"] = float(m.group(1))
    elif re.search(r"no daily (loss )?limit", limits, re.I):
        rules["daily_limit_pct"] = None

    entry = fields.get("entry", "")
    if re.search(r"2-day RSI|2-day rsi", entry):
        rules["entry_rule"] = "pullback"
    elif re.search(r"14-day RSI|oversold", entry, re.I):
        rules["entry_rule"] = "oversold"
    elif re.search(r"highest close|breakout", entry, re.I):
        rules["entry_rule"] = "breakout"
    m = re.search(r"last\s+([0-9]+)\s+trading days", entry, re.I)
    if m and rules["entry_rule"] == "breakout":
        rules["breakout_lookback"] = int(m.group(1))
    m = re.search(r"([0-9]+)-day simple average|([0-9]+)-day average", entry, re.I)
    if m:
        rules["sma_period"] = int(m.group(1) or m.group(2))
    m = re.search(r"last\s+([0-9]+)\s+trading days \(about six months\)", entry, re.I)
    if m:
        rules["rank_lookback"] = int(m.group(1))

    mode = fields.get("mode", "alert").lower()
    rules["mode"] = "auto" if mode.startswith("auto") else "alert"

    bankroll = fields.get("bankroll", "")
    mu = re.search(r"\$\s*([0-9]+(?:\.[0-9]+)?)", bankroll)
    if mu:
        rules["bankroll_usd"] = float(mu.group(1))
    return rules


def load_tickers(path: Path | None = None) -> list[str]:
    path = path or (DESK_DIR / "stocks.txt")
    tickers = []
    for line in path.read_text().splitlines():
        symbol = line.strip().upper()
        if symbol and not symbol.startswith("#"):
            tickers.append(symbol)
    return tickers
