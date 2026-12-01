"use client";
import { confirmDialog } from "@/components/ConfirmDialog";
import { useEffect, useState } from "react";
import { api, money, post, signed, tone, usePoll } from "@/lib/api";
import { Empty, SideBadge } from "@/components/ui";

type Status = {
  broker: string; configured: boolean; connected: boolean; user_id: string | null; user_name: string | null;
  connected_at: string | null; expires_at: string | null; static_ip_confirmed: boolean; algo_rules_read: boolean;
  redirect_url: string; last_error: string | null; api_key_hint: string | null;
  live: { allowed: boolean; checks: Record<string, boolean> };
};

const fmt = (iso: string | null) => (iso ? new Date(iso).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short" }) + " IST" : "—");

export default function Broker() {
  const { data: s, refresh } = usePoll<Status>("/api/broker/status", 5000);
  const [acct, setAcct] = useState<any>(null);
  const [acctErr, setAcctErr] = useState<string | null>(null);
  const [flash, setFlash] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const q = new URLSearchParams(window.location.search);
    if (q.get("connected")) setFlash({ ok: true, text: "Connected to Zerodha. The session lasts until 6:00 AM tomorrow." });
    if (q.get("error")) setFlash({ ok: false, text: q.get("error")! });
    if (q.toString()) window.history.replaceState(null, "", "/broker");
  }, []);
  useEffect(() => {
    if (!s?.connected) { setAcct(null); return; }
    api("/api/broker/account").then((a) => { setAcct(a); setAcctErr(null); }).catch((e) => setAcctErr(e.message));
  }, [s?.connected]);

  async function login() {
    setBusy(true);
    try { const { url } = await api<{ url: string }>("/api/broker/zerodha/login"); window.location.href = url; }
    catch (e: any) { setFlash({ ok: false, text: e.message }); setBusy(false); }
  }
  async function disconnect() {
    if (!(await confirmDialog({ title: "Log out of Zerodha?", tone: "warn", confirmLabel: "Log out", body: "The saved session in this app is deleted." }))) return;
    await post("/api/broker/disconnect"); refresh();
  }
  async function confirmItem(field: "static_ip_confirmed" | "algo_rules_read", value: boolean) {
    await post("/api/broker/checklist", { [field]: value }); refresh();
  }

  if (!s) return <Empty>Loading…</Empty>;
  return (
    <div className="space-y-4 max-w-5xl">
      <h1 className="text-xl font-semibold">Broker connection · Zerodha Kite</h1>
      <div className="card border-l-4 border-l-warn text-sm space-y-1">
        <b>Live trading is locked.</b> Connecting lets the app read your funds, positions and orders. It cannot place real orders until the live checklist below is complete, and placing live orders (with your approval for each one) is the next phase.
        <div className="text-muted">The app never asks for your Zerodha password, PIN or OTP: you log in on Zerodha's own page.</div>
      </div>
      {flash && <div className={`card text-sm ${flash.ok ? "text-gain" : "text-loss"}`}>{flash.text}</div>}

      <div className="card space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="font-medium">Status</div>
          <span className={`text-xs font-semibold rounded-full px-2 py-0.5 ${s.connected ? "bg-gain/15 text-gain" : s.configured ? "bg-warn/15 text-warn" : "bg-panel2 text-muted"}`}>
            {s.connected ? `Connected as ${s.user_name ?? s.user_id}` : s.configured ? "Ready: log in to connect" : "Not set up"}
          </span>
          {s.connected && <span className="text-xs text-muted">Session ends {fmt(s.expires_at)}</span>}
          <div className="ml-auto flex gap-2">
            {s.configured && !s.connected && <button className="btn-primary" disabled={busy} onClick={login}>Log in with Zerodha</button>}
            {s.connected && <button className="btn-ghost" onClick={disconnect}>Disconnect</button>}
          </div>
        </div>
        {s.last_error && <div className="text-sm text-loss">{s.last_error}</div>}

        {!s.configured && (
          <ol className="list-decimal pl-5 text-sm text-muted space-y-2">
            <li><b className="text-slate-200">Open a Zerodha account</b> (demat + trading, online KYC with PAN, Aadhaar and a bank account). Enable intraday (MIS). You don't need F&O.</li>
            <li><b className="text-slate-200">Create a Kite Connect app</b> at <code>developers.kite.trade</code>. The free Personal plan places orders; the paid Connect plan (about ₹500/month) adds live prices.</li>
            <li>In that app, set the <b className="text-slate-200">Redirect URL</b> to:
              <div className="mt-1 flex items-center gap-2"><code className="bg-bg rounded px-2 py-1 text-slate-200 break-all">{s.redirect_url}</code>
                <button className="btn-ghost text-xs" onClick={() => navigator.clipboard?.writeText(s.redirect_url)}>Copy</button></div>
            </li>
            <li>Copy the app's <b className="text-slate-200">API key</b> and <b className="text-slate-200">API secret</b> into <code>backend/.env</code> after <code>KITE_API_KEY=</code> and <code>KITE_API_SECRET=</code>. Don't paste them into chat or the frontend.</li>
            <li>Restart the backend, then come back here and click <b className="text-slate-200">Log in with Zerodha</b>. You'll need to log in once each trading day.</li>
          </ol>
        )}
      </div>

      {s.connected && (
        <div className="grid lg:grid-cols-3 gap-4">
          <div className="card space-y-1 text-sm">
            <div className="label">Funds (equity)</div>
            {acct ? (<>
              <div>Available now: <b className="num">{money(acct.funds.live_balance)}</b></div>
              <div className="text-muted">Cash {money(acct.funds.cash)} · net {money(acct.funds.net)} · used {money(acct.funds.used)}</div>
            </>) : <div className="text-muted">{acctErr ?? "Loading…"}</div>}
          </div>
          <div className="card lg:col-span-2 overflow-x-auto">
            <div className="label mb-2">Positions at Zerodha (read-only)</div>
            {acct?.positions?.length ? (
              <table className="tbl"><thead><tr><th>Stock</th><th>Product</th><th className="text-right">Qty</th><th className="text-right">Avg</th><th className="text-right">LTP</th><th className="text-right">P&L</th></tr></thead>
                <tbody>{acct.positions.map((p: any) => (
                  <tr key={p.tradingsymbol + p.product}><td>{p.tradingsymbol}</td><td>{p.product}</td><td className="num text-right">{p.quantity}</td>
                    <td className="num text-right">{p.average_price}</td><td className="num text-right">{p.last_price}</td><td className={`num text-right ${tone(p.pnl)}`}>{signed(p.pnl)}</td></tr>
                ))}</tbody></table>
            ) : <Empty>No open positions at Zerodha.</Empty>}
          </div>
          <div className="card lg:col-span-3 overflow-x-auto">
            <div className="label mb-2">Today's orders at Zerodha (read-only)</div>
            {acct?.orders?.length ? (
              <table className="tbl"><thead><tr><th>Time</th><th>Stock</th><th>Side</th><th>Type</th><th className="text-right">Qty</th><th className="text-right">Filled</th><th className="text-right">Avg</th><th>Status</th><th>Placed by</th></tr></thead>
                <tbody>{acct.orders.slice().reverse().map((o: any) => (
                  <tr key={o.order_id}><td className="text-muted">{o.order_timestamp}</td><td>{o.tradingsymbol}</td><td><SideBadge side={o.transaction_type} /></td>
                    <td>{o.order_type} {o.product}</td><td className="num text-right">{o.quantity}</td><td className="num text-right">{o.filled_quantity}</td>
                    <td className="num text-right">{o.average_price || "—"}</td><td>{o.status}{o.status_message ? ` · ${o.status_message}` : ""}</td>
                    <td className="text-xs text-muted">{o.tag?.startsWith("TG") ? "TradeGuard" : "you / other"}</td></tr>
                ))}</tbody></table>
            ) : <Empty>No orders today.</Empty>}
          </div>
        </div>
      )}

      <div className="card space-y-3">
        <div className="flex items-center gap-2">
          <div className="font-medium">Live-trading checklist</div>
          <span className={`ml-auto text-xs font-semibold rounded-full px-2 py-0.5 ${s.live.allowed ? "bg-gain/15 text-gain" : "bg-loss/15 text-loss"}`}>{s.live.allowed ? "Unlocked" : "Locked"}</span>
        </div>
        <div className="space-y-1.5 text-sm">
          {Object.entries(s.live.checks).map(([k, ok]) => (
            <div key={k} className="flex gap-2"><span className={ok ? "text-gain" : "text-muted"}>{ok ? "✓" : "○"}</span><span className={ok ? "" : "text-muted"}>{k}</span></div>
          ))}
        </div>
        <div className="border-t border-line pt-3 space-y-2 text-sm">
          <div className="label">Your confirmations</div>
          <label className="flex items-start gap-2">
            <input type="checkbox" className="mt-1" checked={s.static_ip_confirmed} onChange={(e) => confirmItem("static_ip_confirmed", e.target.checked)} />
            <span>The server running this app has a <b>static IP</b>, and I registered it in my Kite Connect app. SEBI's retail algo rules require API orders to come from a registered static IP; a home laptop usually won't qualify.</span>
          </label>
          <label className="flex items-start gap-2">
            <input type="checkbox" className="mt-1" checked={s.algo_rules_read} onChange={(e) => confirmItem("algo_rules_read", e.target.checked)} />
            <span>I've read Zerodha's Kite Connect terms and SEBI's rules for retail algorithmic trading. This app is for <b>my own account only</b>, and I won't share or sell its signals.</span>
          </label>
          <p className="text-xs text-muted">These confirmations alone never unlock live trading: the strategy, paper record and Phase 8 items must pass too.</p>
        </div>
      </div>
    </div>
  );
}
