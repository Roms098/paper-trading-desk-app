# Romz Paper Desk

A read-only, installable web app for the virtual **$100** Alpaca **paper** trading desk. It shows bankroll, open trades, live paper prices, stops and targets, and a recent log. It cannot place, cancel, or close orders.

Live prices come from server-side **GET** calls to `https://paper-api.alpaca.markets` only. Alpaca keys stay in Render environment variables and are never sent to the browser or committed to this repository.

This is not the $100k Alpaca paper account balance. The desk tracks its own $100 bankroll.

## Access gate

The page is public by URL, so the app is served only at a long random path:

`https://<service>.onrender.com/d/<token>/`

The token is stored as the Render env var `DESK_ACCESS_TOKEN` and in a file on the trading box:

`/workspace/trading-desk/.app_access_token`

Do not commit that file or put the token in this README. `/healthz` and `/` are public but they do not include desk data.

## Install on a Pixel (Chrome)

1. Open the private desk link in Chrome (not an in-app browser).
2. Tap Chrome’s **⋮** menu.
3. Tap **Install app**, or **Add to Home screen** if you do not see Install app.
4. Open the new home-screen icon. It should launch full screen.

The first load can be slow: Render’s free tier spins the server down after idle time, and the first request wakes it.

## How state stays current after night trades

The ledger (`state/open_trades.csv`, `state/bankroll.json`, `state/closed_trades.json`, `state/log_excerpt.md`) is committed in this repo. Live prices are fetched from Alpaca on each refresh; stops, targets, entries, and the virtual bankroll come from those files.

After each real (not dry-run) `python3 run_job.py auto` run, the desk copies the latest ledger into this repo and pushes to `main`. Render auto-deploys that commit, so later fills, exits, and new trades show up in the app. The hook is best-effort: a failed push does not change how the desk trades.

To push by hand from `/workspace/trading-desk`:

```bash
python3 push_desk_app_state.py
```

Set `DESK_APP_DIR` if the app checkout is not at `/workspace/paper-trading-desk`.

## Repository

The app repo is **https://github.com/Roms098/paper-trading-desk-app**.

It contains no Alpaca keys and no access token. Render’s connected GitHub account is `roasaetn2-crypto`, and this checkout could not create a private repository under that user, so the service is deployed from a public repo Render can clone. The live page is still gated by the access token. If the repo is later transferred to the Render-connected GitHub account, it can be made private without changing the app.

## Render

Free Python web service.

- Build: `pip install -r requirements.txt`
- Start: `gunicorn -b 0.0.0.0:$PORT app:app`
- Required env vars (Dashboard or MCP, never in git):
  - `ALPACA_API_KEY`
  - `ALPACA_SECRET_KEY`
  - `DESK_ACCESS_TOKEN`
- Health check: `/healthz`

## Local run

```bash
export DESK_ACCESS_TOKEN="$(cat /workspace/trading-desk/.app_access_token)"
# Also set ALPACA_API_KEY and ALPACA_SECRET_KEY from the box environment.
pip install -r requirements.txt
PORT=10000 gunicorn -b 0.0.0.0:$PORT app:app
```

Then open `/d/<token>/`. Do not print the token into logs or tickets.
