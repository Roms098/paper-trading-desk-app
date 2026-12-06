#!/usr/bin/env python3
"""Run the paper desk Flask app on 127.0.0.1 only.

This script is used by `desk server` in Termux. It refuses to start unless
PAPER_DESK_LOCAL=1 and PAPER_DESK_BIND=127.0.0.1. It never binds 0.0.0.0.
Render does not run this file.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path


def _die(message: str) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(1)


def _clean(value: str) -> str:
    text = (value or "").strip().strip('"').strip("'")
    return re.sub(r"\s+", "", text)


def load_optional_env(path: Path) -> bool:
    """Load paper keys from ~/paper-desk/.env if present. Never prints them."""
    if not path.is_file():
        return False
    key = ""
    secret = ""
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip()
        value = _clean(value)
        if name == "ALPACA_API_KEY" and not os.environ.get("ALPACA_API_KEY"):
            key = value
        elif name == "ALPACA_SECRET_KEY" and not os.environ.get("ALPACA_SECRET_KEY"):
            secret = value
    if not key and not secret:
        return False
    if key.upper().startswith("AK") or (key and not key.startswith("PK")):
        _die("Refusing a live-looking or non-paper key in .env. This server is paper only.")
    if not key or not secret:
        _die("The local .env is incomplete. Leave it out, or put both the PK Key ID and Secret in it.")
    os.environ["ALPACA_API_KEY"] = key
    os.environ["ALPACA_SECRET_KEY"] = secret
    return True


def prepare_app_state(repo: Path, desk_home: Path, state_dir: Path) -> None:
    """Build the web app's state folder from the repo mirror plus the phone ledger."""
    state_dir.mkdir(parents=True, exist_ok=True)
    src = repo / "state"
    if src.is_dir():
        for item in src.iterdir():
            if item.is_file() and item.name.endswith((".json", ".csv", ".md")):
                target = state_dir / item.name
                target.write_bytes(item.read_bytes())
    for name in ("open_trades.csv", "bankroll.json"):
        candidate = desk_home / name
        if candidate.is_file():
            (state_dir / name).write_bytes(candidate.read_bytes())
    log_src = desk_home / "log.md"
    excerpt = state_dir / "log_excerpt.md"
    if log_src.is_file() and not excerpt.exists():
        lines = log_src.read_text(errors="replace").splitlines()
        excerpt.write_text("\n".join(lines[:80]) + ("\n" if lines else ""))


def main() -> None:
    if (os.environ.get("PAPER_DESK_LOCAL") or "").strip() != "1":
        _die("Refusing to start: PAPER_DESK_LOCAL=1 is required. Use `desk server`.")
    bind = (os.environ.get("PAPER_DESK_BIND") or "").strip()
    if bind != "127.0.0.1":
        _die("Refusing to start: PAPER_DESK_BIND must be 127.0.0.1. This server is localhost only.")

    repo = Path(os.environ.get("PAPER_DESK_SRC") or Path.home() / ".paper-desk-src").resolve()
    desk_home = Path(os.environ.get("PAPER_DESK_HOME") or Path.home() / "paper-desk").resolve()
    state_dir = Path(os.environ.get("PAPER_DESK_STATE_DIR") or (desk_home / "app-state")).resolve()
    port = int(os.environ.get("PAPER_DESK_PORT") or "8787")
    if port < 1 or port > 65535:
        _die("Invalid PAPER_DESK_PORT.")

    if not (repo / "app.py").is_file() or not (repo / "desk.py").is_file():
        _die(f"App code is missing at {repo}. Run `desk update` first.")

    prepare_app_state(repo, desk_home, state_dir)
    os.environ["PAPER_DESK_STATE_DIR"] = str(state_dir)

    env_path = desk_home / ".env"
    loaded = load_optional_env(env_path)
    if loaded:
        print("Using paper keys from the local .env (values not printed).")
    else:
        print("No local .env keys. Live prices will use Connect Alpaca in the app, or Nasdaq.")

    sys.path.insert(0, str(repo))
    os.chdir(repo)
    from app import app  # noqa: WPS433

    print(f"Paper desk (local, paper only) at http://127.0.0.1:{port}")
    print("GET-only. Bound to 127.0.0.1 — not reachable from other devices.")
    app.run(host="127.0.0.1", port=port, use_reloader=False, threaded=True)


if __name__ == "__main__":
    main()
