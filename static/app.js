const money = (n, digits = 2) => {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return "—";
  const v = Number(n);
  const sign = v < 0 ? "−" : "";
  return sign + "$" + Math.abs(v).toFixed(digits);
};
const px = (n) => (n === null || n === undefined || Number.isNaN(Number(n)) ? "—" : Number(n).toFixed(2));
const cls = (n) => (Number(n) > 0.004 ? "up" : Number(n) < -0.004 ? "down" : "");
const API = location.pathname.startsWith("/d/") ? "api/desk" : "/api/desk";
const CHECK = location.pathname.startsWith("/d/") ? "api/alpaca-check" : "/api/alpaca-check";
const LS_KEY = "paperdesk.alpaca.keyId";
const LS_SECRET = "paperdesk.alpaca.secret";
let autoOpenedConnect = false;

function storedKeys() {
  return {
    key: (localStorage.getItem(LS_KEY) || "").trim(),
    secret: (localStorage.getItem(LS_SECRET) || "").trim(),
  };
}

function alpacaHeaders(key, secret) {
  const headers = {};
  if (key && secret) {
    headers["X-Alpaca-Key"] = key;
    headers["X-Alpaca-Secret"] = secret;
  }
  return headers;
}

function openConnect() {
  const panel = document.getElementById("connect");
  if (!panel) return;
  const saved = storedKeys();
  const keyInput = document.getElementById("alpaca-key");
  const secretInput = document.getElementById("alpaca-secret");
  if (keyInput && !keyInput.value) keyInput.value = saved.key;
  if (secretInput && !secretInput.value) secretInput.value = saved.secret;
  setConnectStatus(saved.key ? "Keys are saved on this phone." : "", false);
  panel.hidden = false;
}

function closeConnect() {
  const panel = document.getElementById("connect");
  if (panel) panel.hidden = true;
}

function setConnectStatus(text, bad) {
  const el = document.getElementById("connect-status");
  if (!el) return;
  el.textContent = text || "";
  el.classList.toggle("ok", !!text && !bad);
  el.classList.toggle("bad", !!text && !!bad);
}

function currentConnectFields() {
  return {
    key: (document.getElementById("alpaca-key")?.value || "").trim(),
    secret: (document.getElementById("alpaca-secret")?.value || "").trim(),
  };
}

async function testConnection() {
  const { key, secret } = currentConnectFields();
  if (!key || !secret) {
    setConnectStatus("Enter both the paper Key ID and Secret Key.", true);
    return;
  }
  if (!key.startsWith("PK")) {
    setConnectStatus("Use paper keys only. The Key ID should start with PK.", true);
    return;
  }
  setConnectStatus("Testing…", false);
  try {
    const res = await fetch(CHECK, {
      cache: "no-store",
      credentials: "same-origin",
      headers: alpacaHeaders(key, secret),
    });
    if (res.status === 401 || res.status === 404) {
      setConnectStatus("Sign in required.", true);
      return;
    }
    const data = await res.json();
    if (data.ok && data.alpaca_status === 200) {
      setConnectStatus("OK — paper connection works.", false);
    } else if (data.alpaca_status === 401 || data.alpaca_status === 403) {
      setConnectStatus("Unauthorized (" + data.alpaca_status + "). Check the paper Key ID and Secret Key.", true);
    } else {
      setConnectStatus(data.error || "Connection failed.", true);
    }
  } catch (err) {
    setConnectStatus("Could not reach the desk. Try again in a moment.", true);
  }
}

function saveKeys() {
  const { key, secret } = currentConnectFields();
  if (!key || !secret) {
    setConnectStatus("Enter both the paper Key ID and Secret Key.", true);
    return;
  }
  if (!key.startsWith("PK")) {
    setConnectStatus("Use paper keys only. The Key ID should start with PK.", true);
    return;
  }
  localStorage.setItem(LS_KEY, key);
  localStorage.setItem(LS_SECRET, secret);
  setConnectStatus("Saved on this phone.", false);
  closeConnect();
  load().catch(showLoadError);
}

function forgetKeys() {
  if (!window.confirm("Remove the Alpaca keys saved on this phone?")) return;
  localStorage.removeItem(LS_KEY);
  localStorage.removeItem(LS_SECRET);
  const keyInput = document.getElementById("alpaca-key");
  const secretInput = document.getElementById("alpaca-secret");
  if (keyInput) keyInput.value = "";
  if (secretInput) secretInput.value = "";
  setConnectStatus("Keys removed from this phone.", false);
  closeConnect();
  load().catch(showLoadError);
}

function rangeBar(t) {
  const stop = Number(t.stop);
  const target = Number(t.target);
  const live = Number(t.live_price);
  if (![stop, target, live].every(Number.isFinite) || target === stop) return "";
  const pct = Math.min(100, Math.max(0, ((live - stop) / (target - stop)) * 100));
  const mark = cls(t.unrealized_pnl);
  return `
    <div class="range">
      <div class="range-labels">
        <span>Stop ${px(stop)}</span>
        <span class="live">Live ${px(live)}</span>
        <span>Target ${px(target)}</span>
      </div>
      <div class="track" aria-hidden="true">
        <div class="track-fill"></div>
        <div class="marker ${mark}" style="left:${pct}%"></div>
      </div>
    </div>`;
}

function render(data) {
  const b = data.bankroll || {};
  const updated = document.getElementById("updated");
  const banner = document.getElementById("banner");
  const market = data.market && data.market.is_open ? "US market open" : "US market closed";
  updated.textContent = data.updated_at ? "Updated " + data.updated_at + " · " + market : "";
  if (data.price_error) {
    banner.hidden = false;
    banner.textContent = "";
    const note = document.createElement("span");
    note.textContent = data.price_error + " ";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "banner-connect";
    btn.textContent = "Connect Alpaca";
    btn.addEventListener("click", openConnect);
    banner.append(note, btn);
    if (!autoOpenedConnect) {
      autoOpenedConnect = true;
      openConnect();
    }
  } else {
    banner.hidden = true;
    banner.textContent = "";
  }

  const pnlSign = Number(b.pnl) > 0.004 ? "+" : "";
  document.getElementById("bankroll").innerHTML = `
    <p class="total">${money(b.total)}</p>
    <p class="pnl ${cls(b.pnl)}">${pnlSign}${money(b.pnl)} <span class="pct">(${pnlSign}${Number(b.pnl_pct || 0).toFixed(2)}%)</span></p>`;

  document.getElementById("stats").innerHTML = `
    <div class="stat"><span>Cash</span><b>${money(b.cash)}</b></div>
    <div class="stat"><span>Positions</span><b>${money(b.positions_value)}</b></div>
    <div class="stat"><span>Free slots</span><b>${b.free_slots == null ? "—" : b.free_slots + " / " + (b.effective_max ?? "—")}</b></div>`;

  const trades = data.open_trades || [];
  document.getElementById("trades").innerHTML = trades.length
    ? trades.map((t) => {
        const held = t.days_held == null ? 0 : Number(t.days_held);
        const limit = Number(t.time_limit_trading_days || 30);
        const dayPct = Math.min(100, Math.max(0, (held / limit) * 100));
        const plSign = Number(t.unrealized_pnl) > 0.004 ? "+" : "";
        return `
      <article class="card">
        <h3><span>${t.symbol}</span><span class="${cls(t.unrealized_pnl)}">${plSign}${money(t.unrealized_pnl)}</span></h3>
        <p class="qty">${t.qty != null ? Number(t.qty).toFixed(6) : "—"} sh · Entry ${px(t.entry_price)} · Value ${money(t.value)}</p>
        ${rangeBar(t)}
        <div class="meta">
          <div><span>To stop</span>${t.distance_to_stop == null ? "—" : (t.distance_to_stop >= 0 ? "+" : "") + px(t.distance_to_stop)}</div>
          <div><span>To target</span>${t.distance_to_target == null ? "—" : px(t.distance_to_target)}</div>
          <div class="days">
            <span>Days held</span>
            ${t.days_held == null ? "—" : held + " / " + limit}
            <div class="days-bar"><i style="width:${dayPct}%"></i></div>
          </div>
        </div>
      </article>`;
      }).join("")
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
  const saved = storedKeys();
  const res = await fetch(API, {
    cache: "no-store",
    credentials: "same-origin",
    headers: alpacaHeaders(saved.key, saved.secret),
  });
  if (res.status === 401 || res.status === 404) {
    if (!location.pathname.startsWith("/d/")) location.href = "/";
    throw new Error("auth required");
  }
  if (!res.ok) throw new Error("desk request failed");
  render(await res.json());
}

function showLoadError() {
  const banner = document.getElementById("banner");
  banner.hidden = false;
  banner.textContent = "Could not refresh the desk. If this is the first open after a while, wait a few seconds — the free server may be waking up.";
}

const refreshBtn = document.getElementById("refresh");
if (refreshBtn) {
  refreshBtn.addEventListener("click", () => {
    load().catch(showLoadError);
  });
}

if (document.getElementById("bankroll")) {
  load().catch(showLoadError);
  setInterval(() => { load().catch(() => {}); }, 45000);
}

(function pullToRefresh() {
  const pull = document.getElementById("pull");
  if (!pull) return;
  let startY = 0;
  let pulling = false;
  const threshold = 64;
  window.addEventListener("touchstart", (event) => {
    if (window.scrollY <= 0) {
      startY = event.touches[0].clientY;
      pulling = true;
    }
  }, { passive: true });
  window.addEventListener("touchmove", (event) => {
    if (!pulling) return;
    if (event.touches[0].clientY - startY > threshold) pull.hidden = false;
  }, { passive: true });
  window.addEventListener("touchend", () => {
    if (!pulling) return;
    const should = !pull.hidden;
    pulling = false;
    if (should) {
      load().catch(showLoadError).finally(() => { pull.hidden = true; });
    } else {
      pull.hidden = true;
    }
  }, { passive: true });
})();

const connectOpen = document.getElementById("connect-open");
if (connectOpen) connectOpen.addEventListener("click", openConnect);
const connectClose = document.getElementById("connect-close");
if (connectClose) connectClose.addEventListener("click", closeConnect);
const connectSave = document.getElementById("connect-save");
if (connectSave) connectSave.addEventListener("click", saveKeys);
const connectTest = document.getElementById("connect-test");
if (connectTest) connectTest.addEventListener("click", testConnection);
const connectForget = document.getElementById("connect-forget");
if (connectForget) connectForget.addEventListener("click", forgetKeys);
const connect = document.getElementById("connect");
if (connect) {
  connect.addEventListener("click", (event) => {
    if (event.target === connect) closeConnect();
  });
}

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
}
