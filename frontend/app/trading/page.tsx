"use client";
import { confirmDialog } from "@/components/ConfirmDialog";
import { useState } from "react";
import { money, post, qty, signed, tone, usePoll, type Order, type Position, type Signal, type Summary } from "@/lib/api";
import { Empty, SideBadge, SignalCard } from "@/components/ui";

const TABS = ["Proposals", "Positions", "Orders", "Trade history", "Audit log"] as const;

export default function Trading() {
  const [tab, setTab] = useState<(typeof TABS)[number]>("Proposals");
  const { data: s, refresh: rs } = usePoll<Summary>("/api/summary", 2000);
  const { data: sigs, refresh } = usePoll<Signal[]>("/api/signals", 2000);
  const { data: pos, refresh: rp } = usePoll<Position[]>("/api/positions", 2000);
  const { data: orders } = usePoll<Order[]>("/api/orders", 3000);
  const { data: trades } = usePoll<any[]>("/api/trades", 4000);
  const { data: audit } = usePoll<any[]>(tab === "Audit log" ? "/api/audit" : null, 4000);
  const [simMsg, setSimMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function toggleAuto() {
    const next = !s?.auto_execute_paper;
    if (next && !(await confirmDialog({ title: "Turn on auto-execute?", confirmLabel: "Turn on",
      body: "The engine places PAPER trades automatically, without asking you.\n\nAll risk limits still apply. This only affects virtual money." }))) return;
    await post("/api/settings/auto-execute", { enabled: next }); rs();
  }
  async function simulate(days: number) {
    setBusy(true); setSimMsg(null);
    try {
      const r = await post<any>("/api/simulate", { days });
      setSimMsg(`Simulated ${r.days} day(s): ${r.trades} trades, net ${signed(r.net_pnl)} after charges.`);
    } catch (e: any) { setSimMsg(e.message); } finally { setBusy(false); }
  }
  async function closePos(id: string) {
    if (!(await confirmDialog({ title: "Close this position?", tone: "warn", confirmLabel: "Close position", body: "It is closed at the current market price." }))) return;
    await post(`/api/positions/${id}/close`); rp();
  }

  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Trading</h1>
      <div className="grid md:grid-cols-2 gap-3">
        <div className="card space-y-2">
          <div className="label">Execution mode</div>
          <div className="text-sm">Paper trading · {s?.auto_execute_paper ? <b className="text-warn">auto-execute ON</b> : <b>manual approval</b>}</div>
          <p className="text-xs text-muted">Manual approval is how live trading will start, so practise it here. Auto-execute is for testing the strategy on virtual money only.</p>
          <button className="btn-ghost" onClick={toggleAuto} disabled={!s?.configured}>{s?.auto_execute_paper ? "Switch to manual approval" : "Enable paper auto-execute"}</button>
        </div>
        <div className="card space-y-2">
          <div className="label">Fast-forward simulation</div>
          <p className="text-xs text-muted">Runs the strategy and every risk rule through simulated sessions. On demo data this only tests the machinery. On real-data replay it is a rough backtest: past results don't predict future ones.</p>
          <div className="flex flex-wrap gap-2">
            {[1, 5, 20].map((d) => <button key={d} className="btn-ghost" disabled={busy || !s?.configured} onClick={() => simulate(d)}>{d} day{d > 1 && "s"}</button>)}
          </div>
          {simMsg && <div className="text-sm">{simMsg}</div>}
        </div>
      </div>

      <div className="flex gap-1 overflow-x-auto border-b border-line">
        {TABS.map((t) => <button key={t} onClick={() => setTab(t)} className={`px-3 py-2 text-sm whitespace-nowrap border-b-2 ${tab === t ? "border-brand text-white" : "border-transparent text-muted"}`}>{t}</button>)}
      </div>

      {tab === "Proposals" && (
        <div className="grid lg:grid-cols-2 gap-3">
          {(sigs || []).length ? sigs!.map((x) => <SignalCard key={x.id} s={x} onDone={refresh} />)
            : <div className="card lg:col-span-2"><Empty>{s?.status_message || "No suitable trading opportunity. No trade recommended."}</Empty></div>}
        </div>
      )}

      {tab === "Positions" && (
        <div className="card overflow-x-auto">
          {pos?.length ? (
            <table className="tbl">
              <thead><tr><th>Stock</th><th>Side</th><th>Qty</th><th>Avg</th><th>LTP</th><th>Stop-loss</th><th>Target</th><th>To stop</th><th>P&L</th><th></th></tr></thead>
              <tbody>{pos.map((p) => {
                const toStop = ((p.ltp - p.stop_loss) / p.ltp) * 100 * (p.side === "BUY" ? 1 : -1);
                return (
                  <tr key={p.id}><td className="font-medium">{p.symbol}</td><td><SideBadge side={p.side} /></td><td className="num">{qty(p.quantity)}</td>
                    <td className="num">{p.avg_price.toFixed(2)}</td><td className="num">{p.ltp.toFixed(2)}</td>
                    <td className="num text-loss">{p.stop_loss.toFixed(2)}</td><td className="num text-gain">{p.target.toFixed(2)}</td>
                    <td className="num text-muted">{toStop.toFixed(2)}%</td>
                    <td className={`num ${tone(p.unrealized_pnl)}`}>{signed(p.unrealized_pnl)}</td>
                    <td><button className="btn-ghost" onClick={() => closePos(p.id)}>Close</button></td></tr>
                );
              })}</tbody>
            </table>
          ) : <Empty>No open positions.</Empty>}
          <p className="text-xs text-muted mt-2">All intraday positions are squared off automatically before the close (15:15 IST for NSE, 15:45 ET for US stocks).</p>
        </div>
      )}

      {tab === "Orders" && (
        <div className="card overflow-x-auto">
          {orders?.length ? (
            <table className="tbl">
              <thead><tr><th>Time</th><th>Stock</th><th>Side</th><th>Type</th><th>Qty</th><th>Filled</th><th>Avg price</th><th>Status</th><th>Note</th></tr></thead>
              <tbody>{orders.map((o) => (
                <tr key={o.id}><td className="text-muted">{new Date(o.created_at).toLocaleTimeString("en-IN")}</td><td>{o.symbol}</td><td><SideBadge side={o.side} /></td>
                  <td>{o.order_type}</td><td className="num">{qty(o.quantity)}</td><td className="num">{qty(o.filled_qty)}</td><td className="num">{o.avg_fill_price?.toFixed(2) ?? "—"}</td>
                  <td className={o.status === "filled" ? "text-gain" : o.status === "failed" || o.status === "rejected" ? "text-loss" : "text-warn"}>{o.status}</td>
                  <td className="text-muted">{o.message}</td></tr>
              ))}</tbody>
            </table>
          ) : <Empty>No orders yet.</Empty>}
        </div>
      )}

      {tab === "Trade history" && (
        <div className="card overflow-x-auto">
          {trades?.length ? (
            <table className="tbl">
              <thead><tr><th>Closed (sim)</th><th>Stock</th><th>Side</th><th>Qty</th><th>Entry</th><th>Exit</th><th>Gross</th><th>Charges</th><th>Net</th><th>Exit reason</th></tr></thead>
              <tbody>{trades.map((t) => (
                <tr key={t.id}><td className="text-muted">{new Date(t.closed_at).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "short", timeStyle: "short" })}</td>
                  <td>{t.symbol}</td><td><SideBadge side={t.side} /></td><td className="num">{qty(t.quantity)}</td>
                  <td className="num">{t.entry_price.toFixed(2)}</td><td className="num">{t.exit_price.toFixed(2)}</td>
                  <td className={`num ${tone(t.gross_pnl)}`}>{signed(t.gross_pnl)}</td><td className="num text-muted">{money(t.charges.total)}</td>
                  <td className={`num font-medium ${tone(t.net_pnl)}`}>{signed(t.net_pnl)}</td><td>{t.exit_reason.replace("_", " ")}</td></tr>
              ))}</tbody>
            </table>
          ) : <Empty>No completed trades yet.</Empty>}
        </div>
      )}

      {tab === "Audit log" && (
        <div className="card overflow-x-auto">
          <table className="tbl">
            <thead><tr><th>Sim time</th><th>Actor</th><th>Event</th><th>Details</th></tr></thead>
            <tbody>{(audit || []).map((a, i) => (
              <tr key={i}><td className="text-muted">{a.details.sim_time ? new Date(a.details.sim_time).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "short", timeStyle: "short" }) : ""}</td>
                <td>{a.actor}</td><td>{a.event}</td>
                <td className="text-xs text-muted max-w-[480px] truncate" title={JSON.stringify(a.details)}>{JSON.stringify(Object.fromEntries(Object.entries(a.details).filter(([k]) => k !== "sim_time")))}</td></tr>
            ))}</tbody>
          </table>
        </div>
      )}

      <div className="card text-xs text-muted space-y-1">
        <div className="font-medium text-slate-300">Testing tools</div>
        <div className="flex flex-wrap gap-2">
          <button className="btn-ghost" onClick={() => post("/api/sim/outage", { enabled: true })}>Simulate data-feed outage</button>
          <button className="btn-ghost" onClick={() => post("/api/sim/outage", { enabled: false })}>Restore data feed</button>
        </div>
        <div>During an outage the engine refuses new entries (it never trades on unreliable data).</div>
      </div>
    </div>
  );
}
