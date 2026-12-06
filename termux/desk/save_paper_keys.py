#!/usr/bin/env python3
"""Write ~/paper-desk/.env from two hidden stdin lines: Key ID, then Secret.

Paper Key IDs must start with PK. Live-looking keys (AK) are refused.
Never prints the values.
"""
from __future__ import annotations

import sys
from pathlib import Path


def main() -> int:
    dest = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    raw = sys.stdin.read()
    key, sep, secret = raw.partition("\n")
    if not sep:
        print("Could not read the key and secret.", file=sys.stderr)
        return 1
    key, secret = key.strip(), secret.strip()
    if key.upper().startswith("AK"):
        print(
            "Refusing a live-looking key (starts with AK). "
            "This phone copy is paper only. Paper Key IDs start with PK.",
            file=sys.stderr,
        )
        return 1
    if not key.startswith("PK"):
        print(
            "That Key ID does not start with PK. Paper keys start with PK. "
            "Live keys (AK) are not accepted here.",
            file=sys.stderr,
        )
        return 1
    if not secret:
        print("Secret Key is empty.", file=sys.stderr)
        return 1
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / ".env"
    path.write_text(f"ALPACA_API_KEY={key}\nALPACA_SECRET_KEY={secret}\n")
    path.chmod(0o600)
    print(f"Saved paper keys to {path} (mode 600). The values were not printed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
