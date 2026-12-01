"use client";
import { confirmDialog } from "@/components/ConfirmDialog";
import Link from "next/link";
import { useState } from "react";
import { money, post, signed, tone, usePoll } from "@/lib/api";
import { Empty, SideBadge } from "@/components/ui";

type LiveStatus = {
  enabled: boolean; confirm_text: string; checklist: { allowed: boolean; checks: Record<string, boolean> };
  alerts: { at: string; level: string; text: string }[]; reconcile_ok: boolean | null; positions: any[];
  suspended: boolean; suspend_reason: string | null; restart_note: string | null;
};

export default function Live() {
  const { data: s, refresh } = usePoll<LiveStatus>("/api/live/status", 3000);
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  async function act(path: string, body?: any, okText?: string) {
    setBusy(true); setMsg(null);
    try { await post(path, body); setMsg({ ok: true, text: okText || "Done" }); refresh(); }
    catch (e: any) { setMsg({ ok: false, text: e.message }); }
    finally { setBusy(false); }
  }

  if (!s) return <Empty>Loading…</Empty>;
  return (
    <div className="space-y-4 max-w-5xl">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="text-xl font-semibold">Live trading · manual approval</h1>
        <span className={`ml-auto text-xs font-bold rounded-full px-2.5 py-1 ${s.enabled ? "bg-loss text-white" : "bg-panel2 text-muted"}`}>
          {s.enabled ? "LIVE · REAL MONEY" : "OFF (paper trading)"}
        </span>
      </div>

      <div className="card border-l-4 border-l-loss text-sm space-y-1">
        <p><b>Real money.</b> In live mode the app proposes trades and <b>you approve each one</b>. Each approval places a real order at Zerodha, followed immediately by a stop-loss order at Zerodha.</p>
        <p className="text-muted">A stop-loss limits planned losses but does not guarantee them: prices can jump past it. The app never trades on its own in this mode, never changes the quantity you approved, and stops new entries whenever something looks wrong.</p>
      </div>

      {s.restart_note && <div className="card text-sm text-warn">{s.restart_note}</div>}
      {msg && <div className={`card text-sm ${msg.ok ? "text-gain" : "text-loss"}`}>{msg.text}</div>}

      {!s.enabled && (
        <div className="card space-y-3">
          <div className="flex items-center gap-2">
            <div className="font-medium">Live-trading checklist</div>
            <span className={`ml-auto text-xs font-semibold rounded-full px-2 py-0.5 ${s.checklist.allowed ? "bg-gain/15 text-gain" : "bg-loss/15 text-loss"}`}>{s.checklist.allowed ? "All passed" : "Locked"}</span>
          </div>
          <div className="space-y-1.5 text-sm">
            {Object.entries(s.checklist.checks).map(([k, ok]) => (
              <div key={k} className="flex gap-2"><span className={ok ? "text-gain" : "text-muted"}>{ok ? "✓" : "○"}</span><span className={ok ? "" : "text-muted"}>{k}</span></div>
            ))}
          </div>
          <p className="text-xs text-muted">Connect and confirm on the <Link className="underline" href="/broker">Broker</Link> page. The strategy check comes from a passing walk-forward test on the <Link className="underline" href="/backtest">Backtest</Link> page; the paper record comes from paper trading. Live mode also needs Zerodha's Kite Connect plan with market data.</p>
          {s.checklist.allowed && (
            <div className="border-t border-line pt-3 space-y-2">
              <label className="text-sm block">To switch on live trading, type <code className="text-slate-200">{s.confirm_text}</code></label>
              <input className="input" value={typed} onChange={(e) => setTyped(e.target.value)} placeholder={s.confirm_text} />
              <button className="btn-danger" disabled={busy || typed.trim().toUpperCase() !== s.confirm_text}
                onClick={() => act("/api/live/enable", { confirm: typed }, "Live mode is ON. Every order still needs your approval.")}>
                Switch on live trading
              </button>
            </div>
          )}
        </div>
      )}

      {s.enabled && (
        <>
          <div className="card space-y-2 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span>Positions match Zerodha: <b className={s.reconcile_ok === false ? "text-loss" : "text-gain"}>{s.reconcile_ok === false ? "NO" : s.reconcile_ok ? "yes" : "checking…"}</b></span>
              <span className="text-muted">·</span>
              <span>New entries: <b className={s.suspended ? "text-loss" : "text-gain"}>{s.suspended ? "paused" : "allowed"}</b></span>
              <div className="ml-auto flex gap-2">
                <button className="btn-ghost" disabled={busy} onClick={() => act("/api/live/reconcile", undefined, "Checked against Zerodha")}>Check against Zerodha</button>
                {s.suspended && <button className="btn-ghost" disabled={busy} onClick={() => act("/api/live/resume-entries", undefined, "New entries allowed again")}>Resume entries</button>}
                <button className="btn-ghost" disabled={busy || s.positions.length > 0} title={s.positions.length ? "Close live positions first" : ""}
                  onClick={async () => { if (await confirmDialog({ title: "Switch off live trading?", confirmLabel: "Switch off", body: "You go back to paper trading." })) act("/api/live/disable", undefined, "Live mode is off"); }}>
                  Switch off live trading
                </button>
              </div>
            </div>
            {s.suspend_reason && <div className="text-loss">{s.suspend_reason}</div>}
          </div>

          <div className="card overflow-x-auto">
            <div className="label mb-2">Live positions (stop-loss held at Zerodha)</div>
            {s.positions.length ? (
              <table className="tbl"><thead><tr><th>Stock</th><th>Side</th><th className="text-right">Qty</th><th className="text-right">Avg</th><th className="text-right">LTP</th>
                <th className="text-right">Stop</th><th className="text-right">Target</th><th className="text-right">P&L</th><th>Zerodha stop order</th></tr></thead>
                <tbody>{s.positions.map((p) => (
                  <tr key={p.id}><td>{p.symbol}</td><td><SideBadge side={p.side} /></td><td className="num text-right">{p.quantity}</td>
                    <td className="num text-right">{p.avg_price.toFixed(2)}</td><td className="num text-right">{p.ltp.toFixed(2)}</td>
                    <td className="num text-right text-loss">{p.stop_loss.toFixed(2)}{p.stop_moved ? " (trailed)" : ""}</td>
                    <td className="num text-right text-gain">{p.target.toFixed(2)}</td>
                    <td className={`num text-right ${tone(p.unrealized_pnl)}`}>{signed(p.unrealized_pnl)}</td>
                    <td className={p.stop_order_id ? "text-muted text-xs" : "text-loss font-semibold"}>{p.stop_order_id ?? "NONE: being fixed"}</td></tr>
                ))}</tbody></table>
            ) : <Empty>No live positions.</Empty>}
            <p className="text-xs text-muted mt-2">To close one, use the Trading page (Positions tab) or STOP ALL TRADING. Everything is squared off at 15:15.</p>
          </div>
        </>
      )}

      <div className="card">
        <div className="label mb-2">Alerts</div>
        {s.alerts.length ? (
          <ul className="space-y-1 text-sm">{s.alerts.slice().reverse().map((a, i) => (
            <li key={i} className={a.level === "critical" ? "text-loss" : a.level === "warning" ? "text-warn" : "text-muted"}>
              <span className="text-xs text-muted mr-2">{new Date(a.at).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata" })}</span>{a.text}
            </li>
          ))}</ul>
        ) : <Empty>No alerts.</Empty>}
      </div>
    </div>
  );
}
