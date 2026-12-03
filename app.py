"""Read-only paper trading desk PWA.

Serves a gated installable app. Alpaca access is GET-only to
https://paper-api.alpaca.markets. Keys stay in process environment and
are never sent to the client or written to logs.
"""

from __future__ import annotations

import hmac
import logging
import os
import re
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, send_from_directory

from desk import PAPER_TRADE_BASE, build_desk

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"

# Access-token paths must not appear in process logs.
_TOKEN_PATH = re.compile(r"/d/[A-Za-z0-9_\-]+")


class _RedactTokenFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        redacted = _TOKEN_PATH.sub("/d/<token>", msg)
        if redacted != msg:
            record.msg = redacted
            record.args = ()
        return True


def _install_log_redaction() -> None:
    filt = _RedactTokenFilter()
    for name in ("", "werkzeug", "gunicorn", "gunicorn.access", "gunicorn.error"):
        logging.getLogger(name if name else None).addFilter(filt)
    logging.getLogger().addFilter(filt)


_install_log_redaction()

app = Flask(__name__)


def _access_token() -> str:
    return (os.environ.get("DESK_ACCESS_TOKEN") or "").strip()


def _token_ok(candidate: str) -> bool:
    expected = _access_token()
    if not expected or not candidate:
        return False
    return hmac.compare_digest(candidate, expected)


def _client_error(status: int, message: str):
    return jsonify({"error": message}), status


@app.get("/healthz")
def healthz():
    """Unauthenticated liveness probe. No desk data, no secrets."""
    return jsonify({"ok": True, "service": "paper-trading-desk", "paper_only": True})


@app.get("/")
def root():
    return Response(
        (
            "<!doctype html><html lang='en'><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'>"
            "<title>Private app</title>"
            "<body style='font-family:system-ui,sans-serif;background:#0c1118;"
            "color:#e8eef5;display:grid;place-items:center;min-height:100vh;margin:0'>"
            "<p>This paper trading desk is private. Open the saved link to view it.</p>"
            "</body></html>"
        ),
        status=200,
        mimetype="text/html",
    )


@app.get("/d/<token>/")
@app.get("/d/<token>")
def desk_page(token: str):
    if not _token_ok(token):
        abort(404)
    return send_from_directory(STATIC, "index.html")


@app.get("/d/<token>/api/desk")
def desk_api(token: str):
    if not _token_ok(token):
        abort(404)
    try:
        payload = build_desk()
    except RuntimeError:
        return _client_error(503, "Live prices are unavailable right now.")
    except Exception:
        return _client_error(500, "The desk could not be loaded.")
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/d/<token>/manifest.json")
def manifest(token: str):
    if not _token_ok(token):
        abort(404)
    # Scope and start_url include the token so Chrome installs the gated URL.
    prefix = f"/d/{token}/"
    body = {
        "name": "Romz Paper Desk",
        "short_name": "Paper Desk",
        "description": "Read-only virtual $100 paper trading desk.",
        "start_url": prefix,
        "scope": prefix,
        "display": "standalone",
        "orientation": "portrait",
        "background_color": "#0c1118",
        "theme_color": "#0c1118",
        "icons": [
            {
                "src": prefix + "icon-192.png",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": prefix + "icon-512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": prefix + "icon-192.png",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "maskable",
            },
            {
                "src": prefix + "icon-512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ],
    }
    resp = jsonify(body)
    resp.headers["Content-Type"] = "application/manifest+json"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/d/<token>/sw.js")
def service_worker(token: str):
    if not _token_ok(token):
        abort(404)
    resp = send_from_directory(STATIC, "sw.js", mimetype="application/javascript")
    # Limit the worker to this gated path.
    resp.headers["Service-Worker-Allowed"] = f"/d/{token}/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/d/<token>/<path:filename>")
def static_file(token: str, filename: str):
    if not _token_ok(token):
        abort(404)
    allowed = {
        "app.css",
        "app.js",
        "icon-192.png",
        "icon-512.png",
        "apple-touch-icon.png",
        "favicon.ico",
    }
    name = Path(filename).name
    if name not in allowed:
        abort(404)
    return send_from_directory(STATIC, name)


# Belt and suspenders: this app has no order routes, but refuse accidental posts
# to anything that is not a static form (there are none).
@app.before_request
def _block_write_methods():
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        return _client_error(405, "This app is read-only.")
    return None


# Imported so tests and grep can see the paper-only constraint.
assert PAPER_TRADE_BASE == "https://paper-api.alpaca.markets"


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "10000"))
    app.run(host="0.0.0.0", port=port)
