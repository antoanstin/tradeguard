"use client";
import dynamic from "next/dynamic";
import { useMemo, useState } from "react";
import { money, pct, tone, usePoll, type Candle } from "@/lib/api";
import { Empty, SignalCard } from "@/components/ui";
import MLPrediction from "@/components/MLPrediction";

const PriceChart = dynamic(() => import("@/components/PriceChart"), { ssr: false });

type Row = { symbol: string; name: string; sector: string; ltp: number; change_pct: number; risk_score: number;
  risk_level: string; eligible: boolean; ineligible_reasons: string[]; fundamental_score: number;
  avg_traded_value_cr: number; signal: string | null };

const RISK_CLS: Record<string, string> = { low: "text-gain", medium: "text-warn", high: "text-loss" };

export default function Explorer() {
  const { data } = usePoll<{ stocks: Row[]; source: string }>("/api/stocks", 4000);
  const [sel, setSel] = useState("RELIANCE");
  const [q, setQ] = useState("");
  const rows = (data?.stocks || []).filter((r) => (r.symbol + r.name + r.sector).toLowerCase().includes(q.toLowerCase()));

  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Stock Explorer</h1>
      <div className="grid xl:grid-cols-[minmax(0,420px)_1fr] gap-4">
        <div className="card p-0 overflow-hidden">
          <div className="p-3 border-b border-line"><input className="input" placeholder="Search symbol, name or sector" value={q} onChange={(e) => setQ(e.target.value)} /></div>
          <div className="overflow-x-auto max-h-[70vh]">
            <table className="tbl">
              <thead><tr><th>Stock</th><th className="text-right">LTP</th><th className="text-right">Chg</th><th className="text-right">Risk</th><th>Signal</th></tr></thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.symbol} onClick={() => setSel(r.symbol)}
                    className={`cursor-pointer hover:bg-panel2 ${sel === r.symbol ? "bg-panel2" : ""}`}>
                    <td><div className="font-medium">{r.symbol}</div><div className="text-[11px] text-muted">{r.sector}{!r.eligible && " · filtered"}</div></td>
                    <td className="num text-right">{r.ltp.toFixed(2)}</td>
                    <td className={`num text-right ${tone(r.change_pct)}`}>{pct(r.change_pct)}</td>
                    <td className={`num text-right ${RISK_CLS[r.risk_level]}`}>{r.risk_score.toFixed(0)}</td>
                    <td>{r.signal ? <span className={r.signal === "BUY" ? "text-gain" : "text-loss"}>{r.signal}</span> : <span className="text-muted">—</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
        <Detail symbol={sel} />
      </div>
    </div>
  );
}

function Detail({ symbol }: { symbol: string }) {
  const { data: a, refresh } = usePoll<any>(`/api/stocks/${symbol}`, 4000);
  const [tf, setTf] = useState<"intraday" | "daily">("daily");
  const [kind, setKind] = useState<"candle" | "line">("candle");

  const candles: Candle[] = a ? (tf === "daily" ? a.daily_candles : a.intraday_candles) : [];
  const vwap = useMemo(() => {
    if (!a || tf !== "intraday") return undefined;
    let pv = 0, v = 0;
    return (a.intraday_candles as Candle[]).map((c) => { pv += ((c.high + c.low + c.close) / 3) * c.volume; v += c.volume; return { time: c.time, value: v ? pv / v : c.close }; });
  }, [a, tf]);
  const levels = useMemo(() => {
    if (!a) return [];
    const L = [
      ...a.daily.support.map((p: number) => ({ price: p, color: "#16c78488", title: "S" })),
      ...a.daily.resistance.map((p: number) => ({ price: p, color: "#ea394388", title: "R" })),
    ];
    if (a.signal) L.push({ price: a.signal.stop_loss, color: "#ea3943", title: "Stop" }, { price: a.signal.target, color: "#16c784", title: "Target" });
    return L;
  }, [a]);

  if (!a) return <div className="card"><Empty>Loading {symbol}…</Empty></div>;
  const f = a.fundamentals;
  return (
    <div className="space-y-4 min-w-0">
      <div className="card">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <h2 className="text-lg font-semibold">{a.symbol}</h2><span className="text-muted text-sm">{a.name} · {a.sector}</span>
          <span className="ml-auto num text-lg">{money(a.ltp)}</span><span className={`num ${tone(a.change_pct)}`}>{pct(a.change_pct)}</span>
        </div>
        <div className="flex flex-wrap gap-2 my-3">
          {(["daily", "intraday"] as const).map((x) => <button key={x} className={tf === x ? "btn-primary" : "btn-ghost"} onClick={() => setTf(x)}>{x === "daily" ? "Daily (1Y)" : "Today 5-min"}</button>)}
          <span className="w-px bg-line mx-1" />
          {(["candle", "line"] as const).map((x) => <button key={x} className={kind === x ? "btn-primary" : "btn-ghost"} onClick={() => setKind(x)}>{x === "candle" ? "Candles" : "Line"}</button>)}
        </div>
        {candles.length ? <PriceChart candles={candles} kind={kind} levels={levels} vwap={vwap} intraday={tf === "intraday"} /> : <Empty>Session not started.</Empty>}
        <div className="text-[11px] text-muted mt-1">Volume bars at bottom. Dashed lines: support (S), resistance (R){tf === "intraday" && ", VWAP"}. Source: {a.data_source}. {a.data_health && !a.data_health.ok && <span className="text-warn">Data issues: {a.data_health.issues.join(", ")}</span>}</div>
      </div>

      {a.signal && <SignalCard s={a.signal} onDone={refresh} />}

      <MLPrediction symbol={a.symbol} />

      <div className="grid md:grid-cols-2 gap-4">
        <div className="card space-y-3">
          <div className="flex items-center justify-between">
            <div className="label">AI analysis (rule-based v0)</div>
            <div className={`text-sm font-semibold ${RISK_CLS[a.risk_level]}`}>Risk score {a.risk_score} / 100 · {a.risk_level}</div>
          </div>
          {!a.eligible && <div className="text-sm text-warn">Filtered out for trading: {a.ineligible_reasons.join(", ")}</div>}
          <div>
            <div className="text-xs text-gain mb-1">Strengths</div>
            <ul className="text-sm list-disc pl-5 space-y-0.5">{a.positives.map((x: string) => <li key={x}>{x}</li>)}</ul>
          </div>
          <div>
            <div className="text-xs text-loss mb-1">Concerns</div>
            {a.negatives.length ? <ul className="text-sm list-disc pl-5 space-y-0.5">{a.negatives.map((x: string) => <li key={x}>{x}</li>)}</ul> : <div className="text-sm text-muted">None flagged</div>}
          </div>
          <p className="text-xs text-muted">{a.disclaimer}</p>
        </div>

        <div className="card space-y-3">
          <div className="label">Technicals</div>
          <Grid items={[
            ["1D", pct(a.returns["1d"])], ["1W", pct(a.returns["1w"])], ["1M", pct(a.returns["1m"])], ["1Y", pct(a.returns["1y"])],
            ["RSI 14 (daily)", a.daily.rsi14], ["MACD", a.daily.macd.macd], ["SMA 50", a.daily.sma50], ["SMA 200", a.daily.sma200],
            ["EMA 20", a.daily.ema20], ["ATR %", `${a.daily.atr_pct}%`], ["Volatility (ann.)", `${a.daily.annual_volatility_pct}%`], ["52W high", a.daily.high_52w],
            ["Avg volume", a.daily.avg_volume_20d.toLocaleString("en-IN")], ["Avg traded value", `₹${a.daily.avg_traded_value_cr} cr`],
            ["VWAP (today)", a.intraday.vwap ?? "—"], ["RSI 14 (5m)", a.intraday.rsi14 ?? "—"],
          ]} />
        </div>
      </div>

      <div className="card space-y-3">
        <div className="flex items-center gap-2"><div className="label">Fundamentals</div>
          {f.is_demo ? <span className="text-[11px] rounded bg-warn/15 text-warn px-1.5 py-0.5">PLACEHOLDER — not real company figures</span>
            : <span className="text-[11px] text-muted">{f.source} · latest available{f.as_of ? ` (${f.as_of})` : ""}, not as of the replayed date · verify in official filings</span>}
          <span className="ml-auto text-sm">Score <b className="num">{a.fundamental_score ?? "—"}</b>/100</span></div>
        {!f.is_demo && !f.available && <div className="text-sm text-warn">{f.pending ? "Fundamentals are still loading…" : "Fundamentals unavailable for this stock, so it is excluded from trading."}</div>}
        <Grid items={[
          ["Revenue growth YoY", pct(f.revenue_growth_yoy_pct)], ["Profit growth YoY", pct(f.profit_growth_yoy_pct)],
          ["Debt / equity", f.debt_to_equity == null ? "—" : `${f.debt_to_equity}${a.sector === "Banking" || a.sector === "Financials" ? " (n/a for lenders)" : ""}`],
          ["EPS", f.eps], ["P/E", f.pe_ratio], ["Operating cash flow", f.operating_cash_flow_positive == null ? "—" : f.operating_cash_flow_positive ? "Positive" : "Negative"],
          ...(f.market_cap_cr ? [["Market cap", `₹${Number(f.market_cap_cr).toLocaleString("en-IN")} cr`] as [string, string]] : []),
        ]} />
        <div className="overflow-x-auto">
          <table className="tbl"><thead><tr><th>Quarter</th>{f.quarters.map((x: any) => <th key={x.quarter} className="text-right">{x.quarter}</th>)}</tr></thead>
            <tbody>
              <tr><td className="text-muted">Revenue (₹ cr)</td>{f.quarters.map((x: any) => <td key={x.quarter} className="num text-right">{x.revenue_cr?.toLocaleString("en-IN") ?? "—"}</td>)}</tr>
              <tr><td className="text-muted">Net profit (₹ cr)</td>{f.quarters.map((x: any) => <td key={x.quarter} className="num text-right">{x.net_profit_cr?.toLocaleString("en-IN") ?? "—"}</td>)}</tr>
            </tbody></table>
        </div>
      </div>
    </div>
  );
}

function Grid({ items }: { items: [string, React.ReactNode][] }) {
  return (
    <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
      {items.map(([k, v]) => <div key={k} className="bg-bg/60 rounded-lg px-2 py-1.5"><div className="text-[11px] text-muted">{k}</div><div className="num text-sm">{v ?? "—"}</div></div>)}
    </div>
  );
}
