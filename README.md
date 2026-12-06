# Romz Paper Desk

A read-only, installable web app for the virtual **$100** Alpaca **paper** trading desk. It shows bankroll, open trades, live paper prices, stops and targets, and a recent log. It cannot place, cancel, or close orders.

Live prices come from server-side **GET** calls to `https://paper-api.alpaca.markets` only. Alpaca keys stay in Render environment variables and are never sent to the browser or committed to this repository.

This is not the $100k Alpaca paper account balance. The desk tracks its own $100 bankroll.

## Open the desk

Open **https://paper-trading-desk-mwwm.onrender.com/** and enter the desk password (the `DESK_ACCESS_TOKEN` value you set on Render). A successful sign-in stores an HttpOnly session cookie for 90 days. The cookie holds an HMAC of the password, never the password itself.

The older token path `/d/<token>/` still works.

Do not commit the password or put it in this README. It lives as the Render env var `DESK_ACCESS_TOKEN`. A box copy may also exist at `/workspace/trading-desk/.app_access_token`, but the value on Render is the one that matters and may be different.

`/healthz`, `/manifest.json`, and `/sw.js` are public and do not include desk data.


## Connect Alpaca keys

After you sign in, tap **Connect Alpaca**. Paste the paper Key ID (it starts with `PK`) and Secret Key from the Alpaca paper dashboard. The keys stay in this phone's browser storage and are sent to the desk over HTTPS only while you are signed in. They are never stored on the server. You can test the connection or forget the keys at any time. If no keys are connected, the desk still shows Nasdaq public prices and the ledger.

## Install on a Pixel (Chrome)

1. Open the plain desk URL in Chrome (not an in-app browser).
2. Enter the desk password if asked.
3. Tap Chrome’s **⋮** menu.
4. Tap **Install app**, or **Add to Home screen** if you do not see Install app.
5. Open the new home-screen icon. It should launch at `/`, then show the login screen or the desk.

If an older home-screen icon still opens a `/d/…` path, remove it and install again from the plain URL.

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

It contains no Alpaca keys and no access token. Render’s connected GitHub account is `roasaetn2-crypto`, and this checkout could not create a private repository under that user, so the service is deployed from a public repo Render can clone. The live page is still password-gated. If the repo is later transferred to the Render-connected GitHub account, it can be made private without changing the app.

## Render

Free Python web service.

- Build: `pip install -r requirements.txt`
- Start: `gunicorn -c gunicorn.conf.py app:app`
- Required env vars (Dashboard or MCP, never in git; do not change them here unless asked):
  - `ALPACA_API_KEY`
  - `ALPACA_SECRET_KEY`
  - `DESK_ACCESS_TOKEN`
- Health check: `/healthz`

## Local run

```bash
export DESK_ACCESS_TOKEN="$(cat /workspace/trading-desk/.app_access_token)"
# Also set ALPACA_API_KEY and ALPACA_SECRET_KEY from the box environment.
pip install -r requirements.txt
PORT=10000 gunicorn -c gunicorn.conf.py app:app
```

Then open `/` and sign in. Do not print the password into logs or tickets.

## Termux (phone copy)

To install a paper-only copy of the desk in Termux on your phone (its own folder, `~/paper-desk`, so it will not collide with other desks):

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Roms098/paper-trading-desk-app/main/termux/install.sh)"
```

Then use `desk status`, `desk update`, and `desk server` to open the same Paper Desk app at `http://127.0.0.1:8787` (localhost only, no password to type). This does not change the Render web app. Live mode is not available on the phone. Details are in [`termux/README.md`](termux/README.md).

