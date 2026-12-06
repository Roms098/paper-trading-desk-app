# Paper desk for Termux

A self-contained **paper-only** copy of Romz's Alpaca stock desk, meant to live in `~/paper-desk` on a phone running Termux. It does not touch any other desk folder.

This folder is ignored by the Render web app (`pip install -r requirements.txt` and `gunicorn ... app:app` are unchanged). Adding or updating these files does not change how the site deploys.

## Install (on the Pixel, in Termux)

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Roms098/paper-trading-desk-app/main/termux/install.sh)"
```

The script installs Python and git if needed and copies the desk into `~/paper-desk`. Keys are optional: you can skip the prompt with an empty Key ID. If you do enter them, the Key ID must start with `PK`. Live keys (`AK`) are refused. Keys are stored only in `~/paper-desk/.env` with mode 600.

## Commands

```bash
desk status     # GET-only account and bankroll check (works without keys)
desk preview    # dry-run of the auto job; restores local files; places nothing
desk update     # pull the latest desk and app code, keep .env, refresh the ledger
desk keys       # optional paper keys (empty Key ID skips)
desk server     # open the Paper Desk web app at http://127.0.0.1:8787
```

`desk server` installs Flask on first run, serves the app on localhost only, and opens Chrome with `termux-open-url` when that command exists. There is no password to type. Ctrl+C stops it. Closing Termux also stops the server. To keep the phone awake while it runs, you can optionally run `termux-wake-lock` first.

```bash
desk run --i-understand-box-also-trades
```

That last command places **paper** orders on the **same** Alpaca paper account the box already trades at **9:30 PM Manila** on weekdays. Running both can double-order. Prefer `desk status` and `desk preview` on the phone.

If a command named `desk` already exists on the phone, the installer leaves it alone and uses `paper-desk` instead.

Live mode is not included and cannot be turned on from this copy.

## What this copy is

The ledger (`bankroll.json`, `open_trades.csv`) is a **mirror** of the box desk, so `desk status` works immediately. The official auto-trader is still the box night run. `desk update` refreshes that mirror from the app repo's `state/` folder when the box has pushed it.

Trailing stop is on for paper in the shipped `desk_features.json`, matching the box.
