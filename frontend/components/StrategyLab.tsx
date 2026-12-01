"use client";
import { confirmDialog } from "@/components/ConfirmDialog";
import { useState } from "react";
import { money, post, signed, tone } from "@/lib/api";
import EquityChart from "@/components/EquityChart";
import { SideBadge } from "@/components/ui";

export function useAsPaperStrategy() {
  const [msg, setMsg] = useState<string | null>(null);
  async function use(params: any, label: string) {
    if (!(await confirmDialog({ title: `Use "${label}" for paper trades?`, tone: "warn", confirmLabel: "Use strategy",
      body: "It is NOT validated. Risk limits still apply and live trading stays locked." }))) return;
    try {
      const r = await post<any>("/api/strategy/active", { params, label });
      setMsg(`Paper trading now uses: ${label}${r.note ? ` (${r.note})` : ""}`);
    } catch (e: any) { setMsg(e.message); }
  }
  return { use, msg };
}

export default function LabView({ r }: { r: any }) {
  const { use, msg } = useAsPaperStrategy();
  const capital = r.config?.capital ?? 100000;
  const win = r.candidates.find((c: any) => c.key === r.winner);
  const hw = r.holdout_results?.winner?.metrics;
  const hb = r.holdout_results?.baseline?.metrics;
  return (
    <div className="space-y-4">
      {r.verdict && (
        <div className={`card border-l-4 ${r.verdict.passed ? "border-l-gain" : hw?.net_pnl > 0 ? "border-l-warn" : "border-l-loss"} space-y-2`}>
          <div className={`font-semibold ${r.verdict.passed ? "text-gain" : hw?.net_pnl > 0 ? "text-warn" : "text-loss"}`}>{r.verdict.summary}</div>
          <div className="grid md:grid-cols-2 gap-x-6 gap-y-1 text-sm">
            {Object.entries(r.verdict.checks).map(([k, ok]) => (
              <div key={k} className="flex gap-2"><span className={ok ? "text-gain" : "text-loss"}>{ok ? "✓" : "✗"}</span><span className={ok ? "" : "text-muted"}>{k}</span></div>
            ))}
          </div>
        </div>
      )}

      <div className="text-xs text-muted">
        Development days {r.development[0]} → {r.development[1]} · holdout (unseen) {r.holdout[0]} → {r.holdout[1]} · winner chosen by {r.selection_rule}
      </div>

      <div className="card overflow-x-auto">
        <div className="label mb-2">Candidates on development days</div>
        <table className="tbl">
          <thead><tr><th>#</th><th>Strategy</th><th className="text-right">Trades</th><th className="text-right">Win %</th><th className="text-right">Before charges</th>
            <th className="text-right">Charges</th><th className="text-right">Net</th><th className="text-right">Profit factor</th><th className="text-right">t-stat</th><th></th></tr></thead>
          <tbody>{r.candidates.map((c: any) => (
            <tr key={c.key} className={c.key === r.winner ? "bg-panel2" : ""}>
              <td className="font-semibold">{c.key}</td>
              <td className="whitespace-normal min-w-[220px]">{c.name}{c.key === r.winner && <span className="text-xs text-brand"> · winner</span>}</td>
              <td className="num text-right">{c.dev.trades}</td>
              <td className="num text-right">{c.dev.win_rate ?? "—"}</td>
              <td className={`num text-right ${tone(c.dev.gross_pnl)}`}>{signed(c.dev.gross_pnl)}</td>
              <td className="num text-right text-muted">{money(c.dev.charges)}</td>
              <td className={`num text-right font-medium ${tone(c.dev.net_pnl)}`}>{signed(c.dev.net_pnl)}</td>
              <td className="num text-right">{c.dev.profit_factor ?? "—"}</td>
              <td className="num text-right">{c.dev.t_stat}</td>
              <td><button className="btn-ghost text-xs" onClick={() => use(c.params, `${c.key}: ${c.name}`)}>Paper-trade</button></td>
            </tr>
          ))}</tbody>
        </table>
        <p className="text-xs text-muted mt-2">"Before charges" vs "Net" shows how much brokerage, taxes and slippage cost. Strategies with many small trades lose most of their edge to costs.</p>
        {msg && <p className="text-sm text-brand mt-2">{msg}</p>}
      </div>

      {hw && hb && (
        <div className="card space-y-3">
          <div className="label">Holdout: unseen days, opened once</div>
          <div className="grid sm:grid-cols-2 gap-3 text-sm">
            {[["Winner " + r.winner, hw], ["Baseline A", hb]].map(([label, m]: any) => (
              <div key={label} className="bg-bg/60 rounded-lg p-3 space-y-1">
                <div className="font-medium">{label}</div>
                <div>Net <b className={`num ${tone(m.net_pnl)}`}>{signed(m.net_pnl)}</b> <span className="text-muted">({m.return_pct}% · before charges {signed(m.gross_pnl)})</span></div>
                <div className="text-muted">{m.trades} trades over {m.sessions} days · win {m.win_rate ?? "—"}% · profit factor {m.profit_factor ?? "—"} · t-stat {m.t_stat} · max drawdown {m.max_drawdown_pct}%</div>
              </div>
            ))}
          </div>
          <EquityChart base={capital} series={[
            { name: `Winner ${r.winner}`, color: "#4f8cff", points: r.holdout_results.winner.equity },
            { name: "Baseline A", color: "#8b98ad", points: r.holdout_results.baseline.equity, dashed: true },
          ]} />
          {win && <button className="btn-primary" onClick={() => use(win.params, `${win.key}: ${win.name}`)}>Paper-trade the winner ({r.winner})</button>}
        </div>
      )}

      {r.trades?.length > 0 && (
        <div className="card overflow-x-auto">
          <div className="label mb-2">Winner's holdout trades</div>
          <table className="tbl">
            <thead><tr><th>Date</th><th>Stock</th><th>Side</th><th className="text-right">Entry</th><th className="text-right">Exit</th><th className="text-right">Charges</th><th className="text-right">Net</th><th>Exit</th></tr></thead>
            <tbody>{r.trades.slice().reverse().map((t: any, i: number) => (
              <tr key={i}><td className="text-muted">{t.date}</td><td>{t.symbol}</td><td><SideBadge side={t.side} /></td>
                <td className="num text-right">{t.entry.toFixed(2)}</td><td className="num text-right">{t.exit.toFixed(2)}</td>
                <td className="num text-right text-muted">{money(t.charges)}</td><td className={`num text-right ${tone(t.net)}`}>{signed(t.net)}</td><td>{t.exit_reason.replace("_", " ")}</td></tr>
            ))}</tbody>
          </table>
        </div>
      )}
      <ul className="text-xs text-muted list-disc pl-5">{r.notes.map((n: string) => <li key={n}>{n}</li>)}</ul>
    </div>
  );
}
