"use client";
import { confirmDialog } from "@/components/ConfirmDialog";
import { useState } from "react";
import { money, post, signed, tone, usePoll } from "@/lib/api";
import { PnlBars } from "@/components/ui";

type Autopilot = {
  enabled: boolean; capital: number; start: string; end: string; timezone: string;
  running: boolean; status: string; total_profit: number; total_return_pct: number | null;
  current_value: number; total_trades: number; win_rate: number | null; days: number;
  today: { date: string; trades: number; net_pnl: number; unrealized_pnl: number; pnl: number } | null;
  history: { date: string; trades: number; net_pnl: number }[];
};

/** Paper-trading autopilot: buys and sells on its own between the start and end time, every day. */
export default function AutopilotCard() {
  const { data: a, refresh } = usePoll<Autopilot>("/api/autopilot", 3000);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  if (!a) return null;

  async function send(path: string, body?: unknown) {
    setBusy(true); setErr(null);
    try { await post(path, body); await refresh(); } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  const history = [...a.history.map((h) => ({ period: h.date, pnl: h.net_pnl })),
    ...(a.today ? [{ period: `${a.today.date} (running)`, pnl: a.today.pnl }] : [])];

  return (
    <div className={`card border-l-4 ${a.running ? "border-l-gain" : "border-l-muted"} space-y-3`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="label">Autopilot · paper trading</div>
          <div className="mt-1 font-medium">
            {a.running ? <span className="text-gain">● Trading now</span> : <span className="text-muted">○ {a.enabled ? "Closed" : "Off"}</span>}
            <span className="text-sm text-muted"> · every day {a.start}–{a.end} {a.timezone} · {money(a.capital)} virtual</span>
          </div>
          <div className="text-xs text-muted mt-0.5">{a.status} Buys and sells on its own; open positions are closed at {a.end}.</div>
        </div>
        <div className="flex gap-2">
          <button className="btn-ghost" disabled={busy} onClick={() => send("/api/autopilot", { enabled: !a.enabled })}>
            {a.enabled ? "Turn off" : "Turn on"}
          </button>
          <button className="btn-ghost" disabled={busy}
            onClick={async () => { if (await confirmDialog({ title: "Reset the autopilot total?", tone: "warn", confirmLabel: "Reset total", body: "Total profit, trades and daily history start again from zero. Your paper trades are kept." })) send("/api/autopilot/reset"); }}>
            Reset total
          </button>
        </div>
      </div>
      {err && <div className="text-sm text-loss">{err}</div>}

      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3">
        <div>
          <div className="label">Total profit</div>
          <div className={`text-2xl font-semibold num ${tone(a.total_profit)}`}>{signed(a.total_profit)}</div>
          <div className="text-xs text-muted">{a.total_return_pct == null ? "" : `${a.total_return_pct > 0 ? "+" : ""}${a.total_return_pct}% after charges`}</div>
        </div>
        <div><div className="label">Value now</div><div className="text-xl font-semibold num">{money(a.current_value)}</div><div className="text-xs text-muted">from {money(a.capital)}</div></div>
        <div><div className="label">Today</div><div className={`text-xl font-semibold num ${tone(a.today?.pnl)}`}>{a.today ? signed(a.today.pnl) : "—"}</div><div className="text-xs text-muted">{a.today ? `${a.today.trades} trades` : "not running"}</div></div>
        <div><div className="label">Trades</div><div className="text-xl font-semibold num">{a.total_trades}</div><div className="text-xs text-muted">{a.days} day(s)</div></div>
        <div><div className="label">Winning trades</div><div className="text-xl font-semibold num">{a.win_rate == null ? "—" : `${a.win_rate}%`}</div></div>
      </div>
      {history.length > 0 && <PnlBars data={history} height={120} />}
    </div>
  );
}
