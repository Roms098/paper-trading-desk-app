# Paper desk for Termux

A self-contained **paper-only** copy of Romz's Alpaca stock desk, meant to live in `~/paper-desk` on a phone running Termux. It does not touch any other desk folder.

This folder is ignored by the Render web app (`pip install -r requirements.txt` and `gunicorn ... app:app` are unchanged). Adding or updating these files does not change how the site deploys.

## Install (on the Pixel, in Termux)

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Roms098/paper-trading-desk-app/main/termux/install.sh)"
```

The script installs Python and git if needed, copies the desk into `~/paper-desk`, and prompts (hidden input) for your paper Key ID and Secret. The Key ID must start with `PK`. Live keys (`AK`) are refused. Keys are stored only in `~/paper-desk/.env` with mode 600.

Use `bash -c "$(curl ...)"` rather than `curl | bash`, so the key prompt can read from the keyboard.

## Commands

```bash
desk status     # GET-only account and bankroll check
desk preview    # dry-run of the auto job; restores local files; places nothing
desk update     # pull the latest code, keep .env, refresh the ledger mirror
desk keys       # re-enter paper keys
```

```bash
desk run --i-understand-box-also-trades
```

That last command places **paper** orders on the **same** Alpaca paper account the box already trades at **9:30 PM Manila** on weekdays. Running both can double-order. Prefer `desk status` and `desk preview` on the phone.

If a command named `desk` already exists on the phone, the installer leaves it alone and uses `paper-desk` instead.

Live mode is not included and cannot be turned on from this copy.

## What this copy is

The ledger (`bankroll.json`, `open_trades.csv`) is a **mirror** of the box desk, so `desk status` works immediately. The official auto-trader is still the box night run. `desk update` refreshes that mirror from the app repo's `state/` folder when the box has pushed it.

Trailing stop is on for paper in the shipped `desk_features.json`, matching the box.
