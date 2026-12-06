"""Offline tests for Alpaca bar-window formatting and the Nasdaq fallback warning."""
from __future__ import annotations

import io
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from zoneinfo import ZoneInfo
from unittest import mock

import get_prices

RFC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$")
NY = ZoneInfo("America/New_York")


class Rfc3339(unittest.TestCase):
    def test_colon_in_offset_winter_and_summer(self):
        winter = datetime(2026, 12, 6, 4, 47, 1, tzinfo=NY)
        self.assertEqual(get_prices.rfc3339(winter), "2026-12-06T04:47:01-05:00")
        summer = datetime(2026, 7, 6, 9, 30, 0, tzinfo=NY)
        self.assertEqual(get_prices.rfc3339(summer), "2026-07-06T09:30:00-04:00")

    def test_naive_datetime_is_rejected(self):
        with self.assertRaises(ValueError):
            get_prices.rfc3339(datetime(2026, 12, 6, 4, 47, 1))

    def test_inserts_colon_if_offset_has_none(self):
        class Weird(datetime):
            def isoformat(self, timespec="seconds"):
                return "2026-12-06T04:47:01-0500"

        dt = Weird(2026, 12, 6, 4, 47, 1, tzinfo=NY)
        self.assertEqual(get_prices.rfc3339(dt), "2026-12-06T04:47:01-05:00")

    def test_window_is_rfc3339_not_strftime_z(self):
        start, end = get_prices.alpaca_time_window()
        self.assertRegex(start, RFC)
        self.assertRegex(end, RFC)
        self.assertFalse(re.search(r"[+-]\d{4}$", start))
        self.assertFalse(re.search(r"[+-]\d{4}$", end))
        # start is midnight New York on the window start date
        self.assertTrue(start.endswith("T00:00:00-05:00") or start.endswith("T00:00:00-04:00"))


class Fallback(unittest.TestCase):
    def test_nasdaq_fallback_prints_warning_on_stdout_and_stderr(self):
        fake_rows = [
            {"date": "2026-12-04", "symbol": "SPY", "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}
        ]
        buf_out, buf_err = io.StringIO(), io.StringIO()
        with mock.patch.object(get_prices, "load_tickers", return_value=["SPY"]), \
             mock.patch.object(get_prices, "fetch_alpaca", side_effect=SystemExit("HTTP 400. bad end")), \
             mock.patch.object(get_prices, "fetch_nasdaq", return_value=list(fake_rows)), \
             mock.patch.object(get_prices, "save"), \
             mock.patch.object(get_prices, "summarize"), \
             mock.patch.object(get_prices, "_drop_today_if_open", side_effect=lambda rows, now_ny=None: rows), \
             redirect_stdout(buf_out), redirect_stderr(buf_err):
            get_prices.main()
        out, err = buf_out.getvalue(), buf_err.getvalue()
        for text in (out, err):
            self.assertIn("WARNING: Alpaca market data failed", text)
            self.assertIn("HTTP 400. bad end", text)
            self.assertIn("Falling back to public Nasdaq", text)
        self.assertIn("Source: nasdaq", out)


if __name__ == "__main__":
    unittest.main()
