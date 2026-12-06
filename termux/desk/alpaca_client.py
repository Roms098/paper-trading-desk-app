"""Read-only helpers for Alpaca's paper trading API and market data API.

This module never places, cancels, or closes orders. It only allows GET
requests, and it refuses any trading base URL other than the paper API.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PAPER_TRADE_BASE = "https://paper-api.alpaca.markets"
DATA_BASE = "https://data.alpaca.markets"
LIVE_TRADE_BASE = "https://api.alpaca.markets"

DESK_DIR = Path(__file__).resolve().parent


def load_keys() -> tuple[str, str]:
    """Read keys from the environment first, then from a local .env file."""
    key = os.environ.get("ALPACA_API_KEY")
    secret = os.environ.get("ALPACA_SECRET_KEY")
    if not key or not secret:
        env_path = DESK_DIR / ".env"
        if env_path.exists():
            for raw in env_path.read_text().splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                name, _, value = line.partition("=")
                name = name.strip()
                value = value.strip().strip("'").strip('"')
                if name == "ALPACA_API_KEY" and not key:
                    key = value
                elif name == "ALPACA_SECRET_KEY" and not secret:
                    secret = value
    placeholder = "paste-your"
    if (
        not key
        or not secret
        or placeholder in key
        or placeholder in secret
    ):
        raise SystemExit(
            "Missing Alpaca keys. Set ALPACA_API_KEY and ALPACA_SECRET_KEY "
            "in the environment (or fill them into the local .env file). "
            "This desk uses the paper API only and will not print the keys."
        )
    if key.upper().startswith("AK"):
        raise SystemExit(
            "Refusing a live-looking key (starts with AK) in the paper client. "
            "Live keys belong only in ALPACA_LIVE_* / .env.live."
        )
    return key, secret


def _assert_base(base: str) -> str:
    base = base.rstrip("/")
    if base == LIVE_TRADE_BASE:
        raise SystemExit(
            "Refusing the live Alpaca trading API. This desk is paper only "
            f"({PAPER_TRADE_BASE})."
        )
    if base not in (PAPER_TRADE_BASE, DATA_BASE):
        raise SystemExit(
            f"Refusing unexpected Alpaca URL {base}. "
            f"Trading must be {PAPER_TRADE_BASE}; data must be {DATA_BASE}."
        )
    return base


def get_json(base: str, path: str, params: dict | None = None):
    """GET a JSON endpoint. Trading calls must use the paper base URL."""
    base = _assert_base(base)
    key, secret = load_keys()
    url = base + path
    if params:
        url += "?" + urllib.parse.urlencode(params, safe=",")
    request = urllib.request.Request(
        url,
        headers={
            "APCA-API-KEY-ID": key,
            "APCA-API-SECRET-KEY": secret,
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = response.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        # Never include request headers (they hold the keys) in the message.
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise SystemExit(
            f"Alpaca GET {path} failed with HTTP {exc.code}. {detail}"
        ) from None
    except urllib.error.URLError as exc:
        raise SystemExit(f"Alpaca GET {path} failed: {exc.reason}") from None


def paper_get(path: str, params: dict | None = None):
    return get_json(PAPER_TRADE_BASE, path, params)


def data_get(path: str, params: dict | None = None):
    return get_json(DATA_BASE, path, params)
