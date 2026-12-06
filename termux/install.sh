#!/usr/bin/env bash
# Install Romz's PAPER Alpaca desk into ~/paper-desk for Termux.
# Paper only. Never writes live keys. Does not touch any other desk folder.
set -euo pipefail

REPO_URL="${PAPER_DESK_REPO:-https://github.com/Roms098/paper-trading-desk-app.git}"
SRC_DIR="${PAPER_DESK_SRC:-$HOME/.paper-desk-src}"
DEST="${PAPER_DESK_HOME:-$HOME/paper-desk}"
PREFIX="${PREFIX:-$HOME/.local}"
BRANCH="${PAPER_DESK_BRANCH:-main}"

# Reopen the keyboard when this script was piped (curl | bash).
# Skip when there is no terminal (install tests, or SKIP_KEYS).
if [ "${PAPER_DESK_SKIP_KEYS:-}" != "1" ] && [ ! -t 0 ]; then
  exec </dev/tty 2>/dev/null || true
fi

need_cmd() {
  command -v "$1" >/dev/null 2>&1
}

if need_cmd pkg; then
  pkg install -y python git
fi

if ! need_cmd python3; then
  echo "python3 is required. In Termux run: pkg install -y python git" >&2
  exit 1
fi
if ! need_cmd git; then
  echo "git is required. In Termux run: pkg install -y python git" >&2
  exit 1
fi

pyver="$(python3 -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' \
  || { echo "Python 3.10+ is required (found $pyver)." >&2; exit 1; }

# Termux has no system time zone database; the desk needs Asia/Manila and America/New_York.
if ! python3 -c 'from zoneinfo import ZoneInfo; ZoneInfo("Asia/Manila"); ZoneInfo("America/New_York")' 2>/dev/null; then
  echo "Installing time zone data (tzdata)..."
  python3 -m pip install --disable-pip-version-check -q tzdata 2>/dev/null \
    || python3 -m pip install --disable-pip-version-check -q --break-system-packages tzdata \
    || echo "Warning: could not install tzdata. Try: pip install tzdata" >&2
fi

mkdir -p "$SRC_DIR" "$DEST" "$PREFIX/bin"

if [ -d "$SRC_DIR/.git" ]; then
  git -C "$SRC_DIR" remote set-url origin "$REPO_URL"
  git -C "$SRC_DIR" fetch --depth 1 origin "$BRANCH"
  git -C "$SRC_DIR" checkout -f "origin/$BRANCH"
else
  rm -rf "$SRC_DIR"
  git clone --depth 1 --branch "$BRANCH" "$REPO_URL" "$SRC_DIR"
fi

DESK_SRC="$SRC_DIR/termux/desk"
if [ ! -f "$DESK_SRC/desk_status.py" ]; then
  echo "Install failed: termux/desk is missing from $REPO_URL ($BRANCH)." >&2
  exit 1
fi

# Copy code and the ledger mirror, but never overwrite an existing .env.
python3 - "$DESK_SRC" "$DEST" "$SRC_DIR" << 'PY'
import shutil
import sys
from pathlib import Path

src, dest, repo = map(Path, sys.argv[1:4])
dest.mkdir(parents=True, exist_ok=True)
env_path = dest / ".env"
saved = env_path.read_bytes() if env_path.exists() else None
for item in src.iterdir():
    if item.name in {".env", ".env.live"}:
        continue
    target = dest / item.name
    if item.is_dir():
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(item, target)
    else:
        shutil.copy2(item, target)

# Prefer the app repo's pushed ledger when present (kept current by the box night run).
state = repo / "state"
for name in ("open_trades.csv", "bankroll.json"):
    candidate = state / name
    if candidate.exists():
        shutil.copy2(candidate, dest / name)

if saved is not None:
    env_path.write_bytes(saved)
    env_path.chmod(0o600)
PY

SCRIPT_PATH="${BASH_SOURCE[0]:-}"
if [ -n "$SCRIPT_PATH" ] && [ -f "$SCRIPT_PATH" ]; then
  SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd)"
else
  SCRIPT_DIR="$SRC_DIR/termux"
fi
LAUNCHER_SRC=""
for candidate in \
  "$SCRIPT_DIR/bin/desk" \
  "$SRC_DIR/termux/bin/desk" \
  "$DEST/../bin/desk"
do
  if [ -f "$candidate" ]; then
    LAUNCHER_SRC="$candidate"
    break
  fi
done
if [ -z "$LAUNCHER_SRC" ]; then
  echo "Install failed: termux/bin/desk launcher is missing." >&2
  exit 1
fi

install_launcher() {
  local name="$1"
  local path="$PREFIX/bin/$name"
  if [ -e "$path" ] && ! grep -q "paper-desk-termux-launcher" "$path" 2>/dev/null; then
    echo "Leaving existing $path in place (not this desk's launcher)."
    return 1
  fi
  cp "$LAUNCHER_SRC" "$path"
  chmod 755 "$path"
  return 0
}

installed_desk=0
installed_alias=0
if install_launcher desk; then
  installed_desk=1
fi
if install_launcher paper-desk; then
  installed_alias=1
fi
if [ "$installed_desk" -eq 0 ] && [ "$installed_alias" -eq 0 ]; then
  echo "Could not install a launcher into $PREFIX/bin (both desk and paper-desk already exist)." >&2
  exit 1
fi

if [ ! -f "$DEST/.env" ]; then
  if [ "${PAPER_DESK_SKIP_KEYS:-}" = "1" ]; then
    echo "Skipped key prompt. Keys are optional. Run 'desk keys' later if you want live prices."
  else
    if [ "$installed_desk" -eq 1 ]; then
      "$PREFIX/bin/desk" keys
    else
      "$PREFIX/bin/paper-desk" keys
    fi
  fi
fi

echo
echo "Paper desk is in $DEST (this folder only; other desks were not changed)."
if [ "$installed_desk" -eq 1 ]; then
  echo "Commands: desk status | desk preview | desk update | desk keys | desk server"
  echo "Orders:     desk run --i-understand-box-also-trades"
  echo "  The box already trades this same paper account at 9:30 PM Manila on weekdays."
  echo "  Prefer desk preview here so you do not double-order."
else
  echo "The name 'desk' was already taken, so the launcher is 'paper-desk'."
  echo "Commands: paper-desk status | paper-desk preview | paper-desk update | paper-desk keys | paper-desk server"
fi
echo "Live mode is not available on the phone."
