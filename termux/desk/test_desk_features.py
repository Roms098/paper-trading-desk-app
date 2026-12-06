"""Offline tests for desk_features (paper add-ons only; live wiring omitted).
Run: python3 -m unittest test_desk_features test_get_prices test_paper_exits -v
"""
from __future__ import annotations

import json
import os
import unittest

import desk_features as df

OFF = df.load_features(__import__("pathlib").Path("/nonexistent/desk_features.json"))


def cfg(**kw):
    raw = {"protections": {}, "trailing_stop": {}}
    if "guard" in kw:
        raw["protections"]["stoploss_guard"] = dict(enabled=True, **kw["guard"])
    if "dd" in kw:
        raw["protections"]["max_drawdown"] = dict(enabled=True, **kw["dd"])
    if "trail" in kw:
        raw["trailing_stop"] = dict(enabled=True, **kw["trail"])
    return df._merge(raw)


def ev(idx, pnl, kind="stop"):
    return {"idx": idx, "pnl": pnl, "kind": kind}


class Config(unittest.TestCase):
    def test_shipped_file_trailing_stop_on_protections_off(self):
        c = df.load_features(df.DESK_DIR / "desk_features.json")
        self.assertTrue(c["trailing_stop"]["enabled"])
        self.assertFalse(c["stoploss_guard"]["enabled"])
        self.assertFalse(c["max_drawdown"]["enabled"])
        self.assertFalse(df.protections_enabled(c))

    def test_missing_or_garbage_file_means_off(self):
        import tempfile, pathlib
        self.assertFalse(df.any_enabled(OFF))
        p = pathlib.Path(tempfile.mkdtemp()) / "x.json"
        p.write_text("{not json")
        self.assertFalse(df.any_enabled(df.load_features(p)))

    def test_only_literal_true_enables(self):
        for bad in ("true", "yes", 1, "on"):
            c = df._merge({"trailing_stop": {"enabled": bad}})
            self.assertFalse(c["trailing_stop"]["enabled"])


class Protections(unittest.TestCase):
    def test_off_never_blocks(self):
        self.assertFalse(df.protection_status([ev(1, -3), ev(2, -3), ev(3, -3)], 4, OFF)["blocked"])

    def test_stoploss_guard_blocks_then_releases(self):
        c = cfg(guard=dict(lookback_sessions=20, stop_limit=2, cooldown_sessions=5))
        evs = [ev(10, -2.5), ev(14, -2.5)]
        self.assertTrue(df.protection_status(evs, 14, c)["blocked"])      # same session as the 2nd stop
        self.assertTrue(df.protection_status(evs, 18, c)["blocked"])      # 4 sessions later
        self.assertFalse(df.protection_status(evs, 19, c)["blocked"])     # cooldown over
        self.assertFalse(df.protection_status(evs, 9, c)["blocked"])      # before the stop-outs

    def test_guard_needs_k_stops_inside_window_and_ignores_wins(self):
        c = cfg(guard=dict(lookback_sessions=10, stop_limit=2, cooldown_sessions=5))
        self.assertFalse(df.protection_status([ev(1, -2), ev(20, -2)], 21, c)["blocked"])     # too far apart
        self.assertFalse(df.protection_status([ev(1, -2), ev(2, 3.0, "target")], 3, c)["blocked"])
        self.assertFalse(df.protection_status([ev(1, -2), ev(2, 1.0, "trail")], 3, c)["blocked"])  # profitable trail exit

    def test_max_drawdown_pause_and_rebase(self):
        c = cfg(dd=dict(max_drawdown_pct=10.0, lookback_sessions=None, pause_sessions=10))
        evs = [ev(1, 5.0, "target"), ev(5, -7.0, "time"), ev(6, -5.0)]   # 100 -> 105 -> 98 -> 93
        st = df.protection_status(evs, 7, c, 100.0)
        self.assertTrue(st["blocked"])
        self.assertIn("MaxDrawdown", st["reasons"][0])
        self.assertFalse(df.protection_status(evs, 16, c, 100.0)["blocked"])  # pause over
        # after the trigger the peak is re-based, so one more small loss does not re-trigger
        evs2 = evs + [ev(20, -1.0)]
        self.assertFalse(df.protection_status(evs2, 21, c, 100.0)["blocked"])

    def test_classify_reason(self):
        self.assertEqual(df.classify_reason("stop hit (last 1 <= stop 2)"), "stop")
        self.assertEqual(df.classify_reason("trailing stop hit (...)"), "trail")
        self.assertEqual(df.classify_reason("target hit (...)"), "target")
        self.assertEqual(df.classify_reason("time limit (...)"), "time")

    def test_sess_idx_extends_past_last_bar(self):
        s = ["2026-12-03", "2026-12-04"]
        self.assertEqual(df.sess_idx("2026-12-04", s), 1)
        self.assertEqual(df.sess_idx("2026-12-07", s), 2)   # Monday
        self.assertEqual(df.next_fill_idx(s), 2)


class Trailing(unittest.TestCase):
    def test_level_only_after_activation(self):
        c = cfg(trail=dict(activate_atr=2.0, trail_atr=1.0))
        self.assertIsNone(df.trail_level(100, 2.0, 103.9, c))
        self.assertAlmostEqual(df.trail_level(100, 2.0, 105.0, c), 103.0)
        self.assertIsNone(df.trail_level(100, 2.0, 120.0, OFF))

    def test_position_helper_uses_signal_atr_and_highest_close_since_entry(self):
        rows = []
        for i in range(40):
            c = 100.0 + (i - 30 if i > 30 else 0)  # flat then rising after day 30
            rows.append({"date": f"2026-01-{i + 1:02d}" if i < 31 else f"2026-02-{i - 30:02d}",
                         "open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1})
        c = cfg(trail=dict(activate_atr=1.0, trail_atr=1.0))
        info = df.trailing_for_position(rows, "2026-01-31", 100.0, 14, c)
        self.assertIsNotNone(info)
        self.assertAlmostEqual(info["highest_close"], 109.0)
        self.assertAlmostEqual(info["level"], 109.0 - info["atr"])
        self.assertIsNone(df.trailing_for_position(rows, "2026-01-31", 100.0, 14, OFF))
