# ~/paper-desk

Phone copy of the paper Alpaca desk. Paper only. Live mode is not available here.

Keys in `.env` are optional (mode 600, never committed). `desk status` and `desk server` work from the ledger mirror without them.

```bash
desk update
desk server
```

That starts the Paper Desk web app at http://127.0.0.1:8787 (localhost only). Ctrl+C stops it. Closing Termux also stops the server.

Do not run `desk run --i-understand-box-also-trades` unless you are sure the box is not also placing paper orders. The box night job is 9:30 PM Manila, weekdays, on this same paper account.
