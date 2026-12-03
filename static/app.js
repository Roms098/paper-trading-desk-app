const money = (n, digits = 2) => {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
  const v = Number(n);
  const sign = v < 0 ? "−" : "";
  return sign + "$" + Math.abs(v).toFixed(digits);
};
const px = (n) => (n === null || n === undefined || Number.isNaN(Number(n)) ? "—" : Number(n).toFixed(2));
const cls = (n) => (Number(n) > 0.004 ? "up" : Number(n) < -0.004 ? "down" : "");

function render(data) {
  const b = data.bankroll || {};
  const updated = document.getElementById("updated");
  const banner = document.getElementById("banner");
  updated.textContent = data.updated_at ? "Updated " + data.updated_at : "";
  if (data.market) {
    updated.textContent += data.market.is_open ? " · US market open" : " · US market closed";
  }
  if (data.price_error) {
    banner.hidden = false;
    banner.textContent = data.price_error;
  } else {
    banner.hidden = true;
    banner.textContent = "";
  }

  document.getElementById("bankroll").innerHTML = `
    <p class="total">${money(b.total)}</p>
    <p class="pnl ${cls(b.pnl)}">${b.pnl >= 0 ? "+" : ""}${money(b.pnl)} (${Number(b.pnl_pct || 0).toFixed(2)}%)</p>
    <div class="grid">
      <div><span>Start</span><b>${money(b.starting)}</b></div>
      <div><span>Cash</span><b>${money(b.cash)}</b></div>
      <div><span>Positions</span><b>${money(b.positions_value)}</b></div>
      <div><span>Reserved</span><b>${money(b.reserved)}</b></div>
    </div>`;

  const trades = data.open_trades || [];
  document.getElementById("trades").innerHTML = trades.length
    ? trades.map((t) => `
      <article class="card">
        <h3><span>${t.symbol}</span><span class="${cls(t.unrealized_pnl)}">${t.unrealized_pnl >= 0 ? "+" : ""}${money(t.unrealized_pnl)}</span></h3>
        <div class="meta">
          <div><span>Entry</span>${px(t.entry_price)}</div>
          <div><span>Live</span>${px(t.live_price)}</div>
          <div><span>Qty</span>${t.qty != null ? Number(t.qty).toFixed(6) : "—"}</div>
          <div><span>Value</span>${money(t.value)}</div>
          <div><span>Stop</span>${px(t.stop)}</div>
          <div><span>To stop</span><span class="${t.distance_to_stop != null && t.distance_to_stop < 0 ? "down" : ""}">${t.distance_to_stop == null ? "—" : (t.distance_to_stop >= 0 ? "+" : "") + px(t.distance_to_stop)}</span></div>
          <div><span>Target</span>${px(t.target)}</div>
          <div><span>To target</span>${t.distance_to_target == null ? "—" : px(t.distance_to_target)}</div>
          <div><span>Days held</span>${t.days_held == null ? "—" : t.days_held + " / " + t.time_limit_trading_days}</div>
          <div><span>Days left</span>${t.days_left == null ? "—" : t.days_left}</div>
        </div>
      </article>`).join("")
    : '<p class="empty">No open desk trades.</p>';

  const pending = data.pending_trades || [];
  document.getElementById("pending").innerHTML = pending.length
    ? pending.map((t) => `
      <article class="card">
        <h3><span>${t.symbol}</span><span>${t.order_status || "pending"}</span></h3>
        <div class="meta">
          <div><span>Notional</span>${money(t.notional)}</div>
          <div><span>Stop / target</span>${px(t.stop)} / ${px(t.target)}</div>
        </div>
      </article>`).join("")
    : '<p class="empty">No pending desk orders.</p>';

  const closed = data.closed_trades || [];
  document.getElementById("closed").innerHTML = closed.length
    ? closed.map((t) => `
      <article class="card">
        <h3><span>${t.symbol}</span><span>${t.status || ""}</span></h3>
        <p class="empty" style="color:inherit">${t.note || (t.realized_pnl != null ? "P&L " + money(t.realized_pnl) : "")}</p>
        <div class="meta">
          <div><span>When</span>${t.closed_at || "—"}</div>
          <div><span>Notional</span>${money(t.notional)}</div>
        </div>
      </article>`).join("")
    : '<p class="empty">No closed trades yet.</p>';

  document.getElementById("log").textContent = (data.log_excerpt || "").trim() || "No log excerpt yet.";
}

async function load() {
  const res = await fetch("api/desk", { cache: "no-store" });
  if (!res.ok) throw new Error("desk request failed");
  render(await res.json());
}

document.getElementById("refresh").addEventListener("click", () => {
  load().catch(() => {
    const banner = document.getElementById("banner");
    banner.hidden = false;
    banner.textContent = "Could not refresh the desk. If this is the first open after a while, wait a few seconds — the free server may be waking up.";
  });
});

load().catch(() => {
  document.getElementById("updated").textContent = "Could not load the desk.";
});
setInterval(() => { load().catch(() => {}); }, 45000);

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("sw.js").catch(() => {});
}
