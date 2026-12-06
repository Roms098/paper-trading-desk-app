"""Read-only paper trading desk PWA.

Serves a cookie-gated installable app, with the token path still supported.
Alpaca access is GET-only to https://paper-api.alpaca.markets. Keys and the
desk password stay in process environment and are never sent to the client
or written to logs.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import threading
import time
from collections import defaultdict
from pathlib import Path

from flask import (
    Flask,
    Response,
    abort,
    jsonify,
    redirect,
    request,
    send_from_directory,
)

from desk import PAPER_TRADE_BASE, bind_request_keys, build_desk, check_alpaca, clear_request_keys, price_health

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
COOKIE_NAME = "desk_session"
COOKIE_MAX_AGE = 90 * 24 * 60 * 60
SESSION_MAC_MSG = b"paper-desk-session-v1"
LOGIN_WINDOW_SEC = 10 * 60
LOGIN_MAX_FAILS = 8
LOGIN_FAIL_DELAY_SEC = 0.45
LOGIN_LOCK_DELAY_SEC = 1.5

# Access-token paths must not appear in process logs.
_TOKEN_PATH = re.compile(r"/d/[A-Za-z0-9_\-]+")
_login_failures: dict[str, list[float]] = defaultdict(list)
_login_lock = threading.Lock()
_STATIC_FILES = {
    "app.css",
    "app.js",
    "icon-192.png",
    "icon-512.png",
    "apple-touch-icon.png",
    "favicon.ico",
}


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


def _bind_device_alpaca() -> None:
    """Read client paper keys only after the caller has authorized the request."""
    bind_request_keys(
        request.headers.get("X-Alpaca-Key"),
        request.headers.get("X-Alpaca-Secret"),
    )


@app.teardown_request
def _clear_device_alpaca(_exc: BaseException | None = None):
    clear_request_keys()



def _access_token() -> str:
    return (os.environ.get("DESK_ACCESS_TOKEN") or "").strip()


def _token_ok(candidate: str) -> bool:
    expected = _access_token()
    if not expected or not candidate:
        return False
    return hmac.compare_digest(candidate, expected)


def _session_mac() -> str:
    token = _access_token()
    if not token:
        return ""
    return hmac.new(token.encode("utf-8"), SESSION_MAC_MSG, hashlib.sha256).hexdigest()


def _cookie_ok() -> bool:
    expected = _session_mac()
    cookie = (request.cookies.get(COOKIE_NAME) or "").strip()
    if not expected or not cookie:
        return False
    return hmac.compare_digest(cookie, expected)


def _authorized() -> bool:
    return _cookie_ok() or False


def _path_token() -> str | None:
    parts = request.path.strip("/").split("/")
    if len(parts) >= 2 and parts[0] == "d" and parts[1]:
        return parts[1]
    return None


def _token_path_ok() -> bool:
    token = _path_token()
    return bool(token) and _token_ok(token)


def _can_view_desk() -> bool:
    return _cookie_ok() or _token_path_ok() or _local_loopback_request()


def _local_mode_configured() -> bool:
    """True only when the Termux launcher opted into localhost-only mode.

    Both PAPER_DESK_LOCAL=1 and PAPER_DESK_BIND=127.0.0.1 must be set.
    The Render service does not set these, and gunicorn binds 0.0.0.0, so
    this never turns on in the deployed app.
    """
    if (os.environ.get("PAPER_DESK_LOCAL") or "").strip() != "1":
        return False
    return (os.environ.get("PAPER_DESK_BIND") or "").strip() == "127.0.0.1"


def _is_loopback_host(value: str) -> bool:
    host = (value or "").strip().lower()
    if host.startswith("["):
        end = host.find("]")
        host = host[1:end] if end > 0 else host.strip("[]")
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host in {"127.0.0.1", "localhost", "::1"}


def _local_loopback_request() -> bool:
    """Skip login only for a real loopback request in local mode.

    A public proxy (including Render) sends X-Forwarded-* headers and a
    non-loopback Host, so this stays false there even if the env vars
    were set by mistake.
    """
    if not _local_mode_configured():
        return False
    if request.headers.get("X-Forwarded-For") or request.headers.get("X-Forwarded-Proto"):
        return False
    if not _is_loopback_host(request.remote_addr or ""):
        return False
    if not _is_loopback_host(request.host or ""):
        return False
    return True


def _cookie_secure() -> bool:
    proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip()
    return request.is_secure or proto == "https"


def _set_session_cookie(response: Response) -> Response:
    value = _session_mac()
    if not value:
        return response
    response.set_cookie(
        COOKIE_NAME,
        value=value,
        max_age=COOKIE_MAX_AGE,
        httponly=True,
        samesite="Lax",
        secure=_cookie_secure(),
        path="/",
    )
    return response


def _clear_session_cookie(response: Response) -> Response:
    response.set_cookie(
        COOKIE_NAME,
        value="",
        max_age=0,
        httponly=True,
        samesite="Lax",
        secure=_cookie_secure(),
        path="/",
    )
    return response


def _client_ip() -> str:
    forwarded = request.headers.get("X-Forwarded-For") or ""
    if forwarded:
        return forwarded.split(",")[0].strip() or "unknown"
    return request.remote_addr or "unknown"


def _login_locked(ip: str) -> bool:
    now = time.time()
    with _login_lock:
        hits = [t for t in _login_failures.get(ip, []) if now - t < LOGIN_WINDOW_SEC]
        _login_failures[ip] = hits
        return len(hits) >= LOGIN_MAX_FAILS


def _record_login_failure(ip: str) -> None:
    with _login_lock:
        _login_failures[ip].append(time.time())


def _client_error(status: int, message: str):
    return jsonify({"error": message}), status


def _no_store(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    return response


def _login_page(wrong: bool = False, status: int = 200) -> Response:
    html = (STATIC / "login.html").read_text()
    error = '<p class="error" role="alert">Wrong password</p>' if wrong else ""
    html = html.replace("<!--ERROR-->", error)
    resp = Response(html, status=status, mimetype="text/html")
    return _no_store(resp)


def _desk_payload_response():
    _bind_device_alpaca()
    try:
        payload = build_desk()
    except RuntimeError:
        return _client_error(503, "Live prices are unavailable right now.")
    except Exception:
        return _client_error(500, "The desk could not be loaded.")
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store"
    return response


def _alpaca_check_response():
    _bind_device_alpaca()
    result = check_alpaca()
    response = jsonify(result)
    response.headers["Cache-Control"] = "no-store"
    return response


def _manifest_body() -> dict:
    return {
        "name": "Romz Paper Desk",
        "short_name": "Paper Desk",
        "description": "Read-only virtual $100 paper trading desk.",
        "start_url": "/",
        "scope": "/",
        "id": "/",
        "display": "standalone",
        "orientation": "portrait",
        "background_color": "#070b11",
        "theme_color": "#070b11",
        "icons": [
            {
                "src": "/icon-192.png",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": "/icon-512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": "/icon-192.png",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "maskable",
            },
            {
                "src": "/icon-512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ],
    }


@app.before_request
def _method_guard():
    if request.method in {"PUT", "PATCH", "DELETE"}:
        return _client_error(405, "This app is read-only.")
    if request.method == "POST" and request.path.rstrip("/") not in {"/login", "/logout"}:
        return _client_error(405, "This app is read-only.")
    return None


@app.get("/healthz")
def healthz():
    """Unauthenticated liveness probe. No desk data, no secrets."""
    health = {"ok": True, "service": "paper-trading-desk", "paper_only": True}
    try:
        health.update(price_health())
    except Exception:
        health.update(
            {
                "alpaca_keys_present": False,
                "alpaca_ok": False,
                "alpaca_status": None,
                "price_source": None,
            }
        )
    return jsonify(health)


@app.get("/")
def root():
    if _cookie_ok() or _local_loopback_request():
        resp = send_from_directory(STATIC, "index.html")
        return _no_store(resp)
    return _login_page()


@app.post("/login")
def login():
    ip = _client_ip()
    locked = _login_locked(ip)
    password = (request.form.get("password") or request.form.get("desk_password") or "").strip()
    ok = _token_ok(password)
    if ok:
        resp = redirect("/", code=303)
        return _no_store(_set_session_cookie(resp))
    _record_login_failure(ip)
    time.sleep(LOGIN_LOCK_DELAY_SEC if locked else LOGIN_FAIL_DELAY_SEC)
    return _login_page(wrong=True, status=401)


@app.post("/logout")
def logout():
    resp = redirect("/", code=303)
    return _no_store(_clear_session_cookie(resp))


@app.get("/api/desk")
def api_desk():
    if not (_cookie_ok() or _local_loopback_request()):
        return _client_error(401, "Sign in required.")
    return _desk_payload_response()


@app.get("/api/alpaca-check")
def api_alpaca_check():
    if not (_cookie_ok() or _local_loopback_request()):
        return _client_error(401, "Sign in required.")
    return _alpaca_check_response()


@app.get("/manifest.json")
def manifest():
    resp = jsonify(_manifest_body())
    resp.headers["Content-Type"] = "application/manifest+json"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/sw.js")
def service_worker():
    resp = send_from_directory(STATIC, "sw.js", mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/d/<token>/")
@app.get("/d/<token>")
def desk_page(token: str):
    if not _token_ok(token):
        abort(404)
    resp = send_from_directory(STATIC, "index.html")
    return _no_store(resp)


@app.get("/d/<token>/api/desk")
def desk_api(token: str):
    if not _token_ok(token):
        abort(404)
    return _desk_payload_response()


@app.get("/d/<token>/api/alpaca-check")
def token_alpaca_check(token: str):
    if not _token_ok(token):
        abort(404)
    return _alpaca_check_response()


@app.get("/d/<token>/manifest.json")
def token_manifest(token: str):
    if not _token_ok(token):
        abort(404)
    return manifest()


@app.get("/d/<token>/sw.js")
def token_service_worker(token: str):
    if not _token_ok(token):
        abort(404)
    return service_worker()


@app.get("/d/<token>/<path:filename>")
def token_static_file(token: str, filename: str):
    if not _token_ok(token):
        abort(404)
    name = Path(filename).name
    if name not in _STATIC_FILES:
        abort(404)
    return send_from_directory(STATIC, name)


@app.get("/<path:filename>")
def public_static(filename: str):
    name = Path(filename).name
    if name not in _STATIC_FILES:
        abort(404)
    return send_from_directory(STATIC, name)


assert PAPER_TRADE_BASE == "https://paper-api.alpaca.markets"


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "10000"))
    app.run(host="0.0.0.0", port=port)
