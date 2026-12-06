"""Indicators and entry rules shared by the backtest and the scan.

Uses only the standard library, and closing prices, so scan.py can import
it with nothing installed. The highest close of the last N days means the
N days before today, not including today. Averages, ATR and RSI include
today's close. ATR and RSI use Wilder's method.
"""

from __future__ import annotations

from rules_loader import load_rules

RULE_NAMES = ("breakout", "pullback", "oversold")


def sma(closes: list[float], period: int, end: int) -> float | None:
    """Simple average of `period` closes up to and including `end`."""
    start = end - period + 1
    if start < 0 or end >= len(closes):
        return None
    window = closes[start : end + 1]
    return sum(window) / period


def highest_prior_close(closes: list[float], period: int, end: int) -> float | None:
    """Highest close of the `period` days before `end`, not including `end`."""
    start = end - period
    if start < 0 or end <= 0:
        return None
    return max(closes[start:end])


def six_month_gain(closes: list[float], end: int, lookback: int = 126) -> float | None:
    """Percent gain from `lookback` trading days ago to today (about six months)."""
    start = end - lookback
    if start < 0 or closes[start] == 0:
        return None
    return closes[end] / closes[start] - 1.0


def _true_ranges(highs: list[float], lows: list[float], closes: list[float]) -> list[float | None]:
    trs: list[float | None] = [None] * len(closes)
    for i in range(1, len(closes)):
        trs[i] = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
    return trs


def wilder_atr(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    period: int,
    end: int,
) -> float | None:
    """Wilder ATR at index `end`, or None if there isn't enough history."""
    if end < period or end >= len(closes):
        return None
    trs = _true_ranges(highs, lows, closes)
    first = trs[1 : period + 1]
    if any(x is None for x in first):
        return None
    atr = sum(first) / period  # type: ignore[arg-type]
    for i in range(period + 1, end + 1):
        if trs[i] is None:
            return None
        atr = (atr * (period - 1) + trs[i]) / period
    return atr


def wilder_rsi(closes: list[float], period: int, end: int) -> float | None:
    """Wilder RSI at index `end`, or None if there isn't enough history."""
    if end < period or end >= len(closes):
        return None
    gains = []
    losses = []
    for i in range(1, end + 1):
        change = closes[i] - closes[i - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    # gains[0] is the change from close 0 to close 1, which belongs to bar 1.
    if len(gains) < period:
        return None
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0 and avg_gain == 0:
        return 50.0
    if avg_loss == 0:
        return 100.0
    if avg_gain == 0:
        return 0.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def evaluate(
    rule: str,
    highs: list[float],
    lows: list[float],
    closes: list[float],
    index: int,
    rules: dict | None = None,
) -> dict | None:
    """If `rule` triggers on the close at `index`, return signal details."""
    rules = rules or load_rules()
    if index < 0 or index >= len(closes):
        return None
    close = closes[index]
    sma_period = int(rules["sma_period"])
    atr_period = int(rules["atr_period"])
    avg = sma(closes, sma_period, index)
    atr = wilder_atr(highs, lows, closes, atr_period, index)
    if atr is None:
        return None
    rank = six_month_gain(closes, index, int(rules["rank_lookback"]))
    levels: dict = {"close": close, "sma": avg, "atr": atr, "rank": rank}

    triggered = False
    if rule == "breakout":
        lookback = int(rules["breakout_lookback"])
        prior_high = highest_prior_close(closes, lookback, index)
        levels["prior_high"] = prior_high
        triggered = (
            prior_high is not None
            and avg is not None
            and close > prior_high
            and close > avg
        )
    elif rule == "pullback":
        rsi2 = wilder_rsi(closes, 2, index)
        levels["rsi2"] = rsi2
        triggered = avg is not None and rsi2 is not None and close > avg and rsi2 < 10
    elif rule == "oversold":
        rsi14 = wilder_rsi(closes, 14, index)
        levels["rsi14"] = rsi14
        triggered = rsi14 is not None and rsi14 < 30
    else:
        raise ValueError(f"Unknown rule: {rule}")

    if not triggered:
        return None
    return {
        "rule": rule,
        "close": close,
        "atr": atr,
        "rank": rank if rank is not None else float("-inf"),
        "levels": levels,
        "stop_mult": float(rules["stop_atr_mult"]),
        "target_mult": float(rules["target_atr_mult"]),
    }


def rank_key(signal: dict) -> float:
    """Higher is better: biggest gain over the last six months."""
    return float(signal.get("rank") or float("-inf"))
