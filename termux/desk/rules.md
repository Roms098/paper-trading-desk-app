# rules.md
Account:     Alpaca paper
Stocks:      only the ones in stocks.txt
Size:        $50 per trade (fixed dollar amount, fractional shares)
Stop:        2 x ATR(14) below the entry price
Target:      4 x ATR(14) above the entry price
Time limit:  sell at the open after 30 trading days
Limits:      5 positions max. No daily loss limit.
Bankroll:    $100 (virtual, desk-tracked; Alpaca paper account balance ignored)
Entry:       Buy when the stock closes above its highest close of the last 55 trading days and is above its 200-day simple average. If more stocks qualify than there are free slots, pick the one with the biggest gain over the last 126 trading days (about six months).
Mode:        auto. Auto on PAPER only, per Romz 2026-11-26; desk places/cancels/closes paper orders per these rules and reports every trade after. Never a live account.

All values above confirmed by Romz on 2026-11-26. Paper trading only, never a live account. Bankroll changed 2026-11-26: the desk tracks a virtual $100 bankroll; the Alpaca paper account was left untouched. Mode switched to auto 2026-11-26 per Romz (t19u): the desk acts on paper and reports each trade after.

## Open questions

1. Which stocks am I allowed to trade?
   ROMZ'S CHOICE (2026-11-26, kept default): the 30 large US companies in stocks.txt (AAPL, ABBV, AMZN, AVGO, BAC, CAT, COST, CRM, CSCO, CVX, DIS, GOOGL, HD, JNJ, JPM, KO, MA, MCD, META, MRK, MSFT, NVDA, ORCL, PEP, PG, TSLA, UNH, V, WMT, XOM).
   Why this is a sensible start: they are easy to buy and sell, and they have lots of price history.

2. How much of the account goes into each trade?
   ROMZ'S CHOICE (2026-11-26): $50 per trade, fixed dollar amount, fractional shares.
   Why: working backwards from losing about 1% of the account on a bad trade. With the stop about 5% below the price, a 20% position loses about 1%.

3. How many positions can I hold at once?
   ROMZ'S CHOICE (2026-11-26, kept default): 5 at most.
   Why: five trades at 20% is the whole account, so the desk can never spend more than it has. (Size × max positions = 100%.)
   With the virtual $100 bankroll and $50 per trade, cash only covers 2 positions at a time (min of 5 and bankroll capacity). The 5-position cap is unchanged.

4. How much can the account lose in a day before the desk stops opening trades?
   ROMZ'S CHOICE (2026-11-26): no daily loss limit.

5. Where does the stop go on each trade, and where does the target go?
   ROMZ'S CHOICE (2026-11-26, kept default): stop 2 × ATR(14) below the entry price, target 4 × ATR(14) above it.
   Why: ATR is the stock's average daily move over 14 days. On these stocks 2 ATR is usually around 5%, and a win makes about twice what a loss costs. One losing trade therefore costs roughly 20% × 5% = about 1% of the account.

6. How long do I hold a trade that isn't going anywhere?
   ROMZ'S CHOICE (2026-11-26, kept default): sell at the open after 30 trading days.
   Why: a trade that's gone nowhere gets closed instead of sitting open.

7. Which entry rule should go into the rulebook?
   ROMZ'S CHOICE (2026-11-26, kept default): the 55-day breakout described in Entry above (buy a close above the highest close of the prior 55 trading days, only if the close is also above the 200-day average; if more stocks qualify than there are free slots, pick the biggest 126-day gain).
   Why: of Miles's three well-known candidates (breakout, Connors 2-day RSI pullback, 14-day RSI oversold bounce), the breakout made the most over five years in his test. The backtest in this folder is the number to look at for this list and these dates.

8. Stay on alert, or switch to auto?
   ROMZ'S CHOICE (2026-11-26, t19u): auto on the PAPER account only.
   Why: Romz said the desk can act on its own recommendations and just report the trade afterward. Auto on PAPER only, per Romz 2026-11-26; desk places/cancels/closes paper orders per these rules and reports every trade after. Never a live account.

This desk places, cancels, and closes paper orders under these rules when mode is auto, then reports every trade in log.md. It never uses a live Alpaca account.
