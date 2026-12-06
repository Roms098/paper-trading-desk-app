"""Freqtrade-style add-ons for the desk. Every flag is OFF by default.

Config lives in desk_features.json. With every flag off (or the file missing or
unreadable) the desk behaves exactly as before: none of the functions below change
a signal, an exit or an order.

  protections.stoploss_guard  pause NEW buys for `cooldown_sessions` after `stop_limit`
                              stop-outs inside `lookback_sessions` (Freqtrade StoplossGuard)
  protections.max_drawdown    pause NEW buys for `pause_sessions` when realized virtual
                              equity falls `max_drawdown_pct` from its peak (Freqtrade
                              MaxDrawdown). After the pause the peak is re-based.
  trailing_stop               once a position's highest close is `activate_atr` x ATR above
                              the fill, sell if the close drops `trail_atr` x ATR below that
                              highest close (Freqtrade trailing_stop_positive/offset).

These functions are pure (no network, no orders). The same functions are used by the
backtest in /workspace/backtests/freqtrade-style-2026-12-06/ and by the live path:
  desk_cycle.run_auto / desk_cycle.planned_exits   (paper, auto)
  live_desk.propose   / live_desk.planned_exits    (live, approval-gated)
All "sessions" are trading-day indexes; an exit executed at the open of session T and an
entry filled at the open of session F are blocked together when 0 <= F - T < cooldown.
"""

from __future__ import annotations

import json
import os
from bisect import bisect_right
from datetime import date, timedelta
from pathlib import Path

DESK_DIR = Path(__file__).resolve().parent
STOP_KINDS = ("stop", "trail")

DEFAULTS: dict = {
    "stoploss_guard": {"enabled": False, "lookback_sessions": 20, "stop_limit": 2, "cooldown_sessions": 5},
    "max_drawdown": {"enabled": False, "max_drawdown_pct": 10.0, "lookback_sessions": None, "pause_sessions": 10},
    "trailing_stop": {"enabled": False, "activate_atr": 2.0, "trail_atr": 2.0},
}


def config_path() -> Path:
    return Path(os.environ.get("DESK_FEATURES_PATH") or (DESK_DIR / "desk_features.json"))


def state_path() -> Path:
    return Path(os.environ.get("DESK_FEATURES_STATE") or (DESK_DIR / "desk_features_state.json"))


def _merge(raw: dict | None) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    raw = raw or {}
    prot = raw.get("protections") if isinstance(raw.get("protections"), dict) else raw
    sources = {
        "stoploss_guard": prot.get("stoploss_guard"),
        "max_drawdown": prot.get("max_drawdown"),
        "trailing_stop": raw.get("trailing_stop"),
    }
    for name, sub in sources.items():
        if not isinstance(sub, dict):
            continue
        for key in cfg[name]:
            if key in sub:
                cfg[name][key] = sub[key]
        cfg[name]["enabled"] = sub.get("enabled") is True  # only a literal true turns a flag on
    return cfg


def load_features(path: Path | None = None) -> dict:
    """Merged config. Any problem -> everything OFF (the desk keeps its baseline rules)."""
    p = path or config_path()
    try:
        raw = json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return _merge(None)
    return _merge(raw if isinstance(raw, dict) else None)


def any_enabled(cfg: dict) -> bool:
    return any(cfg[k]["enabled"] for k in ("stoploss_guard", "max_drawdown", "trailing_stop"))


def protections_enabled(cfg: dict) -> bool:
    return bool(cfg["stoploss_guard"]["enabled"] or cfg["max_drawdown"]["enabled"])


def describe(cfg: dict) -> str:
    on = []
    g, m, t = cfg["stoploss_guard"], cfg["max_drawdown"], cfg["trailing_stop"]
    if g["enabled"]:
        on.append(f"stoploss_guard({g['stop_limit']} stops/{g['lookback_sessions']}d -> pause {g['cooldown_sessions']}d)")
    if m["enabled"]:
        on.append(f"max_drawdown({m['max_drawdown_pct']}% -> pause {m['pause_sessions']}d)")
    if t["enabled"]:
        on.append(f"trailing_stop(on at +{t['activate_atr']} ATR, trail {t['trail_atr']} ATR)")
    return ", ".join(on) if on else "all off"


# ------------------------------------------------------------------ session indexes
def sess_idx(day: str, sessions: list[str]) -> int:
    """Index of the session `day` falls on. Dates past the last bar extend by weekdays."""
    pos = bisect_right(sessions, day) - 1
    if pos < len(sessions) - 1 or (sessions and sessions[pos] == day):
        return max(pos, 0)
    if not sessions:
        return 0
    last = date.fromisoformat(sessions[-1])
    target = date.fromisoformat(day)
    idx, cur = len(sessions) - 1, last
    while cur < target:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            idx += 1
    return idx


def next_fill_idx(sessions: list[str]) -> int:
    """The next session after the last bar: where tonight's entries would fill."""
    return len(sessions)


# ------------------------------------------------------------------ protections
def block_intervals(events: list[dict], cfg: dict, starting_usd: float = 100.0) -> list[tuple[int, int, str]]:
    """Session ranges [lo, hi) in which NEW entries are paused, given closed-trade events.

    events: closed trades, each {"idx": session index of the exit, "pnl": dollars,
    "kind": stop|trail|target|time|other}. A block only depends on events at or before its start,
    so recomputing after each new exit is causal (the backtest does exactly that).
    """
    evs = sorted(events, key=lambda e: (e["idx"], e.get("pnl", 0.0)))
    out: list[tuple[int, int, str]] = []

    g = cfg["stoploss_guard"]
    if g["enabled"]:
        look, limit, cool = int(g["lookback_sessions"]), int(g["stop_limit"]), int(g["cooldown_sessions"])
        stops = [e for e in evs if e["kind"] in STOP_KINDS and e["pnl"] <= 0]
        for e in stops:
            n = sum(1 for x in stops if e["idx"] - look < x["idx"] <= e["idx"])
            if n >= limit:
                out.append((e["idx"], e["idx"] + cool,
                            f"StoplossGuard: {n} stop-outs within {look} sessions, buys paused until session {e['idx'] + cool}"))

    m = cfg["max_drawdown"]
    if m["enabled"]:
        pct, pause = float(m["max_drawdown_pct"]), int(m["pause_sessions"])
        look = m["lookback_sessions"]
        equity = float(starting_usd)
        pts = [(-10**9, equity)]
        for e in evs:
            equity += e["pnl"]
            pts.append((e["idx"], equity))
            window = [v for i, v in pts if look is None or i > e["idx"] - int(look)]
            peak = max(window + [equity])
            dd = (peak - equity) / peak * 100.0 if peak > 0 else 0.0
            if dd >= pct:
                out.append((e["idx"], e["idx"] + pause,
                            f"MaxDrawdown: realized equity {dd:.1f}% below its peak (limit {pct}%), buys paused until session {e['idx'] + pause}"))
                pts = [(e["idx"], equity)]  # re-base the peak after a trigger
    return out


def protection_status(events: list[dict], fill_idx: int, cfg: dict, starting_usd: float = 100.0) -> dict:
    """Would a NEW entry filled at session `fill_idx` be blocked?
    Returns {"blocked": bool, "reasons": [str], "until_idx": int|None}."""
    hits = [(lo, hi, why) for lo, hi, why in block_intervals(events, cfg, starting_usd) if lo <= fill_idx < hi]
    return {"blocked": bool(hits), "reasons": [h[2] for h in hits],
            "until_idx": max((h[1] for h in hits), default=None)}


def classify_reason(text: str) -> str:
    t = (text or "").lower()
    if "trailing" in t:
        return "trail"
    if t.startswith("stop"):
        return "stop"
    if t.startswith("target"):
        return "target"
    if t.startswith("time"):
        return "time"
    return "other"


# ------------------------------------------------------------------ trailing stop
def trail_level(fill_px: float, atr: float, highest_close: float, cfg: dict) -> float | None:
    """Trailing stop price, or None while the position has not earned the activation gain."""
    t = cfg["trailing_stop"]
    if not t["enabled"] or not atr or atr <= 0:
        return None
    if highest_close < fill_px + float(t["activate_atr"]) * atr:
        return None
    return highest_close - float(t["trail_atr"]) * atr


def trailing_for_position(series: list[dict], entry_date: str, fill_px: float, atr_period: int, cfg: dict) -> dict | None:
    """Trailing level from prices.csv rows. ATR is the one at the signal close (the session before
    the fill), the same value the backtest uses. Highest close counts from the entry session on."""
    if not cfg["trailing_stop"]["enabled"] or not series or not entry_date:
        return None
    from signals import wilder_atr

    dates = [r["date"] for r in series]
    sig_i = bisect_right(dates, entry_date) - 1
    if dates[sig_i] >= entry_date:
        sig_i -= 1
    if sig_i < 0:
        return None
    highs = [r["high"] for r in series]
    lows = [r["low"] for r in series]
    closes = [r["close"] for r in series]
    atr = wilder_atr(highs, lows, closes, atr_period, sig_i)
    if atr is None:
        return None
    start = sig_i + 1
    if start >= len(closes):
        return None
    hwm = max(closes[start:])
    level = trail_level(fill_px, atr, hwm, cfg)
    return {"atr": atr, "highest_close": hwm, "level": level}


# ------------------------------------------------------------------ event history
def events_from_state(sessions: list[str]) -> list[dict]:
    """Paper exits recorded by record_paper_exit (only written while a protection flag is on)."""
    try:
        doc = json.loads(state_path().read_text())
    except (OSError, ValueError):
        return []
    out = []
    for x in doc.get("exits", []):
        out.append({"idx": sess_idx(x["exit_date"], sessions), "pnl": float(x["pnl"]), "kind": x["kind"],
                    "key": (x["symbol"], x["entry_date"])})
    return out


def record_paper_exit(symbol: str, entry_date: str, exit_date: str, reason: str, qty: float,
                      fill_px: float, last_px: float) -> bool:
    """Remember a paper exit that was just placed (estimated pnl = last close vs fill). Idempotent per
    (symbol, entry_date). The paper desk keeps no closed-trade log of its own, so the protections need this."""
    p = state_path()
    try:
        doc = json.loads(p.read_text())
    except (OSError, ValueError):
        doc = {"exits": []}
    key = (symbol, entry_date)
    if any((x["symbol"], x["entry_date"]) == key for x in doc["exits"]):
        return False
    doc["exits"].append({
        "symbol": symbol, "entry_date": entry_date, "exit_date": exit_date,
        "kind": classify_reason(reason), "reason": reason,
        "pnl": round(qty * (last_px - fill_px), 4), "estimated": True,
    })
    p.write_text(json.dumps(doc, indent=1) + "\n")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return True


def events_from_live(closed: list[dict], proposals: list[dict], sessions: list[str]) -> list[dict]:
    """Live closed trades (live_trades.json 'closed'), reason looked up from the approved sell proposal."""
    reasons = {p.get("id"): p.get("reason", "") for p in proposals}
    out = []
    for t in closed:
        if t.get("status") != "closed" or not t.get("closed_at"):
            continue
        pnl = float(t.get("pnl") or 0.0)
        kind = classify_reason(reasons.get(t.get("exit_proposal_id"), ""))
        if kind == "other" and pnl < 0:
            kind = "stop"  # unknown reason with a loss: count it (conservative)
        out.append({"idx": sess_idx(str(t["closed_at"])[:10], sessions), "pnl": pnl, "kind": kind})
    return out


def merge_events(history: list[dict], extra: list[dict]) -> list[dict]:
    """History plus in-run events; an event with a key already in history is not counted twice."""
    seen = {e["key"] for e in history if e.get("key")}
    return list(history) + [e for e in extra if not (e.get("key") and e["key"] in seen)]


def gate_text(status: dict) -> str:
    return "; ".join(status["reasons"])
