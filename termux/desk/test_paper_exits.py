"""Offline tests for paper exit booking, realized P&L, and sell idempotency.
No network: Alpaca GETs and POSTs are not used when alpaca snapshots are provided.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bankroll
import desk_cycle
import place_orders


def trade(symbol="DIS", **kw):
    row = {
        "symbol": symbol,
        "order_id": kw.pop("order_id", "buy-dis"),
        "side": "buy",
        "notional": "50",
        "qty": kw.pop("qty", "0.4"),
        "order_status": "filled",
        "submitted_at": "2026-11-25T22:38:24Z",
        "entry_date": "2026-11-27",
        "fill_price": kw.pop("fill_price", "125.00"),
        "stop": "119.00",
        "target": "137.00",
        "time_limit_trading_days": "30",
        "time_limit_note": "",
        "error": "",
        "exit_order_id": "",
        "exit_status": "",
        "exit_reason": "",
    }
    row.update(kw)
    return row


class Paths(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._saved = {
            "b_dir": bankroll.DESK_DIR,
            "ledger": bankroll.LEDGER_PATH,
            "trades": bankroll.TRADES_PATH,
            "closed": bankroll.CLOSED_TRADES_PATH,
            "prices": bankroll.PRICES_PATH,
            "d_dir": desk_cycle.DESK_DIR,
        }
        bankroll.DESK_DIR = desk_cycle.DESK_DIR = self.tmp
        bankroll.LEDGER_PATH = self.tmp / "bankroll.json"
        bankroll.TRADES_PATH = self.tmp / "open_trades.csv"
        bankroll.CLOSED_TRADES_PATH = self.tmp / "closed_trades.csv"
        bankroll.PRICES_PATH = self.tmp / "prices.csv"
        bankroll.initialize_ledger(starting_usd=100.0)
        bankroll.write_open_trades([trade(), trade("HD", order_id="buy-hd", qty="0.1", fill_price="500.00", stop="450.00", target="600.00")])

    def tearDown(self):
        bankroll.DESK_DIR = self._saved["b_dir"]
        bankroll.LEDGER_PATH = self._saved["ledger"]
        bankroll.TRADES_PATH = self._saved["trades"]
        bankroll.CLOSED_TRADES_PATH = self._saved["closed"]
        bankroll.PRICES_PATH = self._saved["prices"]
        desk_cycle.DESK_DIR = self._saved["d_dir"]

    def state(self):
        return bankroll.compute_state(rules={"size_usd": 50, "max_positions": 5, "bankroll_usd": 100.0},
                                      prices={"DIS": 130.0, "HD": 500.0})

    def test_realized_matches_unrealized_basis_and_is_idempotent(self):
        # qty 0.4 * 130 = 52, notional 50, pnl +2.00
        before = self.state()
        self.assertEqual(before["cash"], 0.0)
        self.assertEqual(before["slots_used"], 2)
        ledger, pnl, already = bankroll.record_realized_close(
            trade(), exit_price=130.0, exit_date="2026-12-07", reason="target hit", exit_order_id="sell-1"
        )
        self.assertFalse(already)
        self.assertEqual(pnl, 2.0)
        ledger, pnl2, already2 = bankroll.record_realized_close(
            trade(), exit_price=999.0, exit_date="2026-12-07", reason="target hit", exit_order_id="sell-1"
        )
        self.assertTrue(already2)
        self.assertEqual(pnl2, 2.0)
        self.assertEqual(sum(1 for e in ledger["events"] if e["type"] == "realized"), 1)
        # Drop DIS from the open book the way reconcile does.
        bankroll.write_open_trades([t for t in bankroll.load_open_trades() if t["symbol"] != "DIS"])
        after = self.state()
        self.assertEqual(after["realized"], 2.0)
        self.assertEqual(after["cash"], 52.0)  # recovered $50 cost + $2 pnl
        self.assertEqual(after["slots_used"], 1)
        self.assertEqual(after["filled"][0]["symbol"], "HD")
        # closed_trades.csv has one row
        self.assertTrue((self.tmp / "closed_trades.csv").exists())
        self.assertEqual(sum(1 for _ in (self.tmp / "closed_trades.csv").read_text().splitlines() if _.startswith("DIS")), 1)

    def test_is_closed_trade_does_not_count_as_open(self):
        rows = bankroll.load_open_trades()
        rows[0]["order_status"] = "closed"
        rows[0]["exit_price"] = "130.00"
        rows[0]["exit_date"] = "2026-12-07"
        self.assertTrue(bankroll.is_closed(rows[0]))
        self.assertFalse(bankroll.is_filled(rows[0]))
        st = bankroll.compute_state(rules={"size_usd": 50, "max_positions": 5, "bankroll_usd": 100.0},
                                    trades=rows, prices={"DIS": 130.0, "HD": 500.0},
                                    ledger=bankroll.load_ledger())
        self.assertEqual(st["slots_used"], 1)

    def test_reconcile_closes_on_filled_exit_order(self):
        rows = bankroll.load_open_trades()
        rows[0]["exit_order_id"] = "sell-dis"
        bankroll.write_open_trades(rows)
        sell = {"id": "sell-dis", "symbol": "DIS", "side": "sell", "status": "filled",
                "filled_avg_price": "130.00", "filled_qty": "0.4", "filled_at": "2026-12-07T15:00:00Z"}
        alpaca = {"positions": [{"symbol": "HD", "qty": "0.1"}], "orders": [], "closed_orders": [sell]}
        notes = desk_cycle.reconcile_exits({}, alpaca, {"DIS": 130.0, "HD": 500.0}, dry_run=False)
        self.assertTrue(any("DIS: closed at 130.00" in n for n in notes))
        open_syms = [t["symbol"] for t in bankroll.load_open_trades() if bankroll.is_filled(t)]
        self.assertEqual(open_syms, ["HD"])
        self.assertEqual(self.state()["realized"], 2.0)
        # Second run is a no-op: no duplicate event, HD stays.
        notes2 = desk_cycle.reconcile_exits({}, alpaca, {"DIS": 130.0, "HD": 500.0}, dry_run=False)
        self.assertFalse(any("DIS: closed" in n and "already" not in n for n in notes2))
        self.assertEqual(sum(1 for e in bankroll.load_ledger()["events"] if e["type"] == "realized"), 1)

    def test_reconcile_closes_when_position_gone_and_sell_is_in_closed_orders(self):
        sell = {"id": "sell-dis-2", "symbol": "DIS", "side": "sell", "status": "filled",
                "filled_avg_price": "120.00", "filled_qty": "0.4", "filled_at": "2026-12-07T15:00:00Z"}
        alpaca = {"positions": [{"symbol": "HD", "qty": "0.1"}], "orders": [], "closed_orders": [sell]}
        notes = desk_cycle.reconcile_exits({}, alpaca, {"DIS": 119.0, "HD": 500.0}, dry_run=False)
        self.assertTrue(any("DIS: closed at 120.00" in n for n in notes))
        self.assertEqual(self.state()["realized"], -2.0)  # 0.4*120 - 50

    def test_reconcile_dry_run_does_not_write(self):
        rows = bankroll.load_open_trades()
        rows[0]["exit_order_id"] = "sell-dis"
        bankroll.write_open_trades(rows)
        before_ledger = (self.tmp / "bankroll.json").read_bytes()
        before_trades = (self.tmp / "open_trades.csv").read_bytes()
        sell = {"id": "sell-dis", "symbol": "DIS", "side": "sell", "status": "filled",
                "filled_avg_price": "130.00", "filled_qty": "0.4", "filled_at": "2026-12-07T15:00:00Z"}
        alpaca = {"positions": [{"symbol": "HD", "qty": "0.1"}], "orders": [], "closed_orders": [sell]}
        notes = desk_cycle.reconcile_exits({}, alpaca, {"DIS": 130.0, "HD": 500.0}, dry_run=True)
        self.assertTrue(any("would close" in n for n in notes))
        self.assertEqual((self.tmp / "bankroll.json").read_bytes(), before_ledger)
        self.assertEqual((self.tmp / "open_trades.csv").read_bytes(), before_trades)
        self.assertFalse((self.tmp / "closed_trades.csv").exists())

    def test_reconcile_stamps_open_sell_and_planned_exits_skip_it(self):
        open_sell = {"id": "sell-open", "symbol": "DIS", "side": "sell", "status": "accepted"}
        alpaca = {
            "positions": [{"symbol": "DIS", "qty": "0.4"}, {"symbol": "HD", "qty": "0.1"}],
            "orders": [open_sell],
            "closed_orders": [],
        }
        notes = desk_cycle.reconcile_exits({}, alpaca, {"DIS": 119.0, "HD": 500.0}, dry_run=False)
        self.assertTrue(any("open paper sell sell-open" in n for n in notes))
        dis = next(t for t in bankroll.load_open_trades() if t["symbol"] == "DIS")
        self.assertEqual(dis["exit_order_id"], "sell-open")
        self.assertTrue(bankroll.is_exit_pending(dis))
        # planned_exits must not propose another DIS sell even if last <= stop
        with mock.patch.object(desk_cycle, "session_dates", return_value=["2026-11-27", "2026-12-07"]), \
             mock.patch.object(desk_cycle, "load_open_trades", return_value=bankroll.load_open_trades()):
            exits = desk_cycle.planned_exits({"time_limit_days": 30, "atr_period": 14}, {"DIS": 118.0, "HD": 500.0})
        self.assertEqual([e["symbol"] for e in exits], [])

    def test_reconcile_clears_dead_exit_order(self):
        rows = bankroll.load_open_trades()
        rows[0]["exit_order_id"] = "sell-dead"
        bankroll.write_open_trades(rows)
        dead = {"id": "sell-dead", "symbol": "DIS", "side": "sell", "status": "canceled"}
        alpaca = {
            "positions": [{"symbol": "DIS", "qty": "0.4"}, {"symbol": "HD", "qty": "0.1"}],
            "orders": [],
            "closed_orders": [dead],
        }
        notes = desk_cycle.reconcile_exits({}, alpaca, {"DIS": 130.0, "HD": 500.0}, dry_run=False)
        self.assertTrue(any("exit order canceled" in n for n in notes))
        dis = next(t for t in bankroll.load_open_trades() if t["symbol"] == "DIS")
        self.assertEqual(dis.get("exit_order_id") or "", "")
        self.assertFalse(bankroll.is_exit_pending(dis))
        self.assertEqual([e for e in bankroll.load_ledger()["events"] if e["type"] == "realized"], [])

    def test_place_qty_sell_skips_open_sell_and_missing_position(self):
        open_sell = {"id": "s1", "symbol": "DIS", "side": "sell", "status": "accepted"}
        r = place_orders.place_qty_sell("DIS", 0.4, dry_run=False, open_orders=[open_sell], positions=[{"symbol": "DIS", "qty": "0.4"}])
        self.assertEqual(r["status"], "skipped")
        self.assertEqual(r["reason"], "open sell already exists")
        self.assertEqual(r["order_id"], "s1")
        r2 = place_orders.place_qty_sell("DIS", 0.4, dry_run=True, open_orders=[], positions=[{"symbol": "HD", "qty": "0.1"}])
        self.assertEqual(r2["status"], "skipped")
        self.assertEqual(r2["reason"], "no paper position to sell")
        # With a position and no open sell, dry-run would post (and must not skip)
        r3 = place_orders.place_qty_sell("DIS", 0.4, dry_run=True, open_orders=[], positions=[{"symbol": "DIS", "qty": "0.4"}])
        self.assertEqual(r3["status"], "dry_run")

    def test_positions_intact_when_nothing_to_reconcile(self):
        alpaca = {
            "positions": [{"symbol": "DIS", "qty": "0.4"}, {"symbol": "HD", "qty": "0.1"}],
            "orders": [],
            "closed_orders": [],
        }
        notes = desk_cycle.reconcile_exits({}, alpaca, {"DIS": 130.0, "HD": 500.0}, dry_run=False)
        self.assertEqual(notes, [])
        self.assertEqual([t["symbol"] for t in bankroll.load_open_trades() if bankroll.is_filled(t)], ["DIS", "HD"])
        self.assertEqual(self.state()["realized"], 0.0)
        self.assertEqual(self.state()["cash"], 0.0)


if __name__ == "__main__":
    unittest.main()
