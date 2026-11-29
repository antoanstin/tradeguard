"use client";
import dynamic from "next/dynamic";
import { useMemo, useState } from "react";
import { money, signed, tone, usePoll } from "@/lib/api";
import { Empty, PnlBars, Stat } from "@/components/ui";

const PriceChart = dynamic(() => import("@/components/PriceChart"), { ssr: false });

export default function Analytics() {
  const { data: a } = usePoll<any>("/api/analytics", 5000);
  const [period, setPeriod] = useState<"daily" | "weekly" | "monthly">("daily");
  const equity = useMemo(() => (a?.equity || []).map((e: any) => {
    const t = Math.floor(new Date(e.date + "T00:00:00Z").getTime() / 1000);
    return { time: t, open: e.equity, high: e.equity, low: e.equity, close: e.equity, volume: 0 };
  }), [a]);
  if (!a) return <Empty>Loading…</Empty>;
  const total = a.wins + a.losses;
  const chargesTotal = a.charges.total || 0;

  return (
    <div className="space-y-4">
      <div className="flex items-baseline gap-3 flex-wrap">
        <h1 className="text-xl font-semibold">Profit & performance</h1>
        <span className="text-xs text-warn">Paper results · data: {a.data_source}</span>
      </div>

      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3">
        <Stat label="Gross P&L" value={signed(a.gross_pnl)} valueClass={tone(a.gross_pnl)} sub="before charges" />
        <Stat label="Charges" value={money(chargesTotal)} sub={a.gross_pnl ? `${Math.abs((chargesTotal / (Math.abs(a.gross_pnl) || 1)) * 100).toFixed(0)}% of |gross|` : undefined} />
        <Stat label="Net P&L" value={signed(a.gross_pnl - chargesTotal)} valueClass={tone(a.gross_pnl - chargesTotal)} />
        <Stat label="Win rate" value={total ? `${((a.wins / total) * 100).toFixed(1)}%` : "—"} sub={`${a.wins} wins · ${a.losses} losses`} />
        <Stat label="Avg win / avg loss" value={<span><span className="text-gain">{signed(a.avg_win)}</span> / <span className="text-loss">{signed(a.avg_loss)}</span></span>} />
      </div>

      <div className="card">
        <div className="flex items-center gap-2 mb-2">
          <div className="label">Net P&L by period</div>
          <div className="ml-auto flex gap-1">
            {(["daily", "weekly", "monthly"] as const).map((p) => <button key={p} className={period === p ? "btn-primary" : "btn-ghost"} onClick={() => setPeriod(p)}>{p}</button>)}
          </div>
        </div>
        <PnlBars data={a[period]} />
      </div>

      <div className="card">
        <div className="label mb-2">Investment growth (capital + realized net P&L)</div>
        {equity.length > 1 ? <PriceChart candles={equity} kind="line" height={260} /> : <Empty>Need at least two closed trading days.</Empty>}
      </div>

      <div className="grid lg:grid-cols-3 gap-4">
        <div className="card overflow-x-auto lg:col-span-2">
          <div className="label mb-2">By stock</div>
          {a.by_stock.length ? (
            <table className="tbl"><thead><tr><th>Stock</th><th className="text-right">Trades</th><th className="text-right">Win %</th><th className="text-right">Net P&L</th></tr></thead>
              <tbody>{a.by_stock.map((r: any) => (
                <tr key={r.symbol}><td>{r.symbol}</td><td className="num text-right">{r.trades}</td><td className="num text-right">{((r.wins / r.trades) * 100).toFixed(0)}%</td>
                  <td className={`num text-right ${tone(r.net_pnl)}`}>{signed(r.net_pnl)}</td></tr>
              ))}</tbody></table>
          ) : <Empty>No trades yet.</Empty>}
        </div>
        <div className="space-y-4">
          <div className="card">
            <div className="label mb-2">Winning vs losing trades</div>
            {total ? (
              <>
                <div className="flex h-3 rounded overflow-hidden"><div className="bg-gain" style={{ width: `${(a.wins / total) * 100}%` }} /><div className="bg-loss flex-1" /></div>
                <div className="flex justify-between text-xs mt-1"><span className="text-gain">{a.wins} wins</span><span className="text-loss">{a.losses} losses</span></div>
              </>
            ) : <Empty>—</Empty>}
            <div className="label mt-4 mb-1">Exit reasons</div>
            {Object.entries(a.exit_reasons).map(([k, v]) => <div key={k} className="flex justify-between text-sm"><span>{k.replace("_", " ")}</span><span className="num">{v as number}</span></div>)}
          </div>
          <div className="card">
            <div className="label mb-2">Strategy performance</div>
            {a.by_strategy.map((r: any) => (
              <div key={r.strategy} className="text-sm"><div className="font-mono text-xs">{r.strategy}</div>
                <div className="flex justify-between"><span>{r.trades} trades · {((r.wins / r.trades) * 100).toFixed(0)}% wins</span><span className={`num ${tone(r.net_pnl)}`}>{signed(r.net_pnl)}</span></div></div>
            ))}
            {!a.by_strategy.length && <Empty>—</Empty>}
          </div>
        </div>
      </div>

      <div className="card">
        <div className="label mb-2">Brokerage & tax breakdown</div>
        {chargesTotal ? (
          <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-2 text-sm">
            {[["brokerage", "Brokerage"], ["stt", "STT"], ["exchange", "Exchange txn"], ["sebi", "SEBI fee"], ["stamp", "Stamp duty"], ["gst", "GST"], ["total", "Total"]].map(([k, l]) => (
              <div key={k} className="bg-bg/60 rounded-lg px-2 py-1.5"><div className="text-[11px] text-muted">{l}</div><div className="num">{money(a.charges[k] || 0)}</div></div>
            ))}
          </div>
        ) : <Empty>No charges yet.</Empty>}
        <p className="text-xs text-muted mt-2">Intraday profits are taxed as speculative business income at your slab rate. Consult a CA for filing.</p>
      </div>
    </div>
  );
}
