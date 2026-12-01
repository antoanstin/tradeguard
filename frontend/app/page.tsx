"use client";
import Link from "next/link";
import { money, qty, signed, tone, usePoll, type Position, type Signal, type Summary } from "@/lib/api";
import { Empty, SideBadge, SignalCard, Stat } from "@/components/ui";
import MarketOverview from "@/components/MarketOverview";
import AutopilotCard from "@/components/AutopilotCard";

export default function Dashboard() {
  const { data: s } = usePoll<Summary>("/api/summary", 2000);
  const { data: sigs, refresh } = usePoll<Signal[]>("/api/signals", 2000);
  const { data: pos } = usePoll<Position[]>("/api/positions", 2000);
  if (!s) return <Empty>Loading…</Empty>;

  if (!s.configured) {
    return (
      <div className="space-y-4">
      <AutopilotCard />
      <div className="card max-w-xl mx-auto mt-10 text-center space-y-3">
        <h1 className="text-2xl font-semibold">Welcome to TradeGuard</h1>
        <p className="text-muted">Before any trading — even with virtual money — set how much you want to practise with and how much you are willing to lose.</p>
        <Link href="/setup" className="btn-primary">Start investment setup</Link>
        <p className="text-xs text-muted">New to the market? Read <Link className="underline" href="/learn">Learn the basics</Link> first.</p>
        <p className="text-xs text-muted">Or let the autopilot above set up ₹1,00,000 of virtual money and start trading at 09:00 IST.</p>
      </div>
      </div>
    );
  }

  const pending = (sigs || []).filter((x) => x.status === "proposed");
  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Dashboard</h1>
      <AutopilotCard />
      <div className={`card border-l-4 ${pending.length ? "border-l-brand" : "border-l-muted"}`}>
        <div className="label">Engine status</div>
        <div className="mt-1">{s.status_message}</div>
        <div className="text-xs text-muted mt-1">
          Trades today {s.trades_today}/{s.max_trades_per_day} · Loss budget left today {money(s.loss_budget_left)} ·{" "}
          {s.auto_execute_paper ? "Auto-execute (paper) ON" : "You approve every trade"} ·{" "}
          Signals: {s.signal_source.type === "ml" ? `AI model${s.signal_source.validated ? "" : " (not validated)"}` : "rule-based strategy"}
        </div>
      </div>

      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3">
        <Stat label="Total investment" value={money(s.total_investment)} sub="virtual" />
        <Stat label="Available balance" value={money(s.available_balance)} />
        <Stat label="Portfolio value" value={money(s.portfolio_value)} />
        <Stat label="Today's P&L" value={signed(s.today_pnl)} valueClass={tone(s.today_pnl)} sub="incl. unrealized" />
        <Stat label="Realized P&L (total)" value={signed(s.realized_pnl)} valueClass={tone(s.realized_pnl)} sub="after charges" />
        <Stat label="Unrealized P&L" value={signed(s.unrealized_pnl)} valueClass={tone(s.unrealized_pnl)} />
        <Stat label="Active positions" value={s.active_positions} />
        <Stat label="Completed trades" value={s.completed_trades} />
        <Stat label="Winning trades" value={s.win_rate == null ? "—" : `${s.win_rate}%`} />
        <Stat label="Charges paid" value={money(s.total_charges)} sub="brokerage + taxes" />
      </div>

      <div className="grid lg:grid-cols-2 gap-4">
        <section className="space-y-3">
          <h2 className="font-semibold">Trade proposals</h2>
          {pending.length ? pending.map((x) => <SignalCard key={x.id} s={x} onDone={refresh} />)
            : <div className="card"><Empty>No suitable trading opportunity. No trade recommended.</Empty></div>}
        </section>
        <section className="space-y-3">
          <h2 className="font-semibold">Active positions</h2>
          <div className="card overflow-x-auto">
            {pos?.length ? (
              <table className="tbl">
                <thead><tr><th>Stock</th><th>Side</th><th>Qty</th><th>Avg</th><th>LTP</th><th>Stop</th><th>Target</th><th>P&L</th></tr></thead>
                <tbody>{pos.map((p) => (
                  <tr key={p.id}><td className="font-medium">{p.symbol}</td><td><SideBadge side={p.side} /></td>
                    <td className="num">{qty(p.quantity)}</td><td className="num">{p.avg_price.toFixed(2)}</td><td className="num">{p.ltp.toFixed(2)}</td>
                    <td className="num text-loss">{p.stop_loss.toFixed(2)}</td><td className="num text-gain">{p.target.toFixed(2)}</td>
                    <td className={`num ${tone(p.unrealized_pnl)}`}>{signed(p.unrealized_pnl)}</td></tr>
                ))}</tbody>
              </table>
            ) : <Empty>No open positions. Staying in cash is a valid position.</Empty>}
          </div>

          <MarketOverview />

          <h2 className="font-semibold pt-2">Live-trading readiness</h2>
          <div className="card space-y-1.5 text-sm">
            {Object.entries(s.paper_gate.checks).map(([k, ok]) => (
              <div key={k} className="flex gap-2"><span className={ok ? "text-gain" : "text-muted"}>{ok ? "✓" : "○"}</span><span className={ok ? "" : "text-muted"}>{k}</span></div>
            ))}
            <p className="text-xs text-muted pt-1">Live trading stays locked until every item passes. Progress: {s.paper_gate.days} days, {s.paper_gate.trades} trades, net {signed(s.paper_gate.net_pnl)}.</p>
          </div>
        </section>
      </div>
    </div>
  );
}
