"use client";
import { useEffect, useState } from "react";
import { api, money, post, qty, signed, tone, usePoll } from "@/lib/api";
import { Empty, PnlBars, SideBadge, Stat } from "@/components/ui";
import EquityChart from "@/components/EquityChart";
import LabView, { useAsPaperStrategy } from "@/components/StrategyLab";

type Job = { id: string; status: "running" | "done" | "failed"; progress: number; message: string; result_id: string | null; error: string | null };
type Summary = { id: string; type: string; created_at: number; range: string[]; net_pnl: number; trades: number; passed: boolean | null };

const PARAM_LABELS: Record<string, string> = {
  stop_atr_mult: "Stop distance (× 5-min ATR)", target_r_mult: "Target (× stop distance)",
  rsi_long_min: "Long: RSI min", rsi_long_max: "Long: RSI max", rsi_short_min: "Short: RSI min", rsi_short_max: "Short: RSI max",
  min_bars: "First entry after bar # (5-min)", last_entry_bar: "Last entry at bar #", volume_mult: "Volume confirmation (×)",
  require_daily_trend: "Only trade with the 50-day trend", allow_shorts: "Allow short selling",
  family: "Strategy type", orb_bars: "Opening range (5-min bars)", orb_stop_frac: "Stop inside range (1 = other side)",
  min_rvol: "Min. opening volume (share of a normal day)", trail_atr_mult: "Trailing stop (× ATR, 0 = off)",
};
const FAMILY_LABELS: Record<string, string> = { ema_vwap: "EMA/VWAP momentum", orb: "Opening-range breakout" };

export default function Backtest() {
  const { data: meta } = usePoll<any>("/api/strategy/params", 3000);
  const { data: list, refresh: refreshList } = usePoll<Summary[]>("/api/backtests", 10000);
  const [params, setParams] = useState<Record<string, any> | null>(null);
  const [train, setTrain] = useState(30);
  const [test, setTest] = useState(10);
  const [grid, setGrid] = useState<Record<string, string>>({});
  const [job, setJob] = useState<Job | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [result, setResult] = useState<any>(null);
  const [holdout, setHoldout] = useState(20);
  const paper = useAsPaperStrategy();

  useEffect(() => {
    if (meta && !params) {
      setParams(meta.defaults);
      setGrid(Object.fromEntries(Object.entries(meta.default_grid).map(([k, v]) => [k, (v as any[]).join(", ")])));
    }
  }, [meta, params]);
  useEffect(() => { if (!selected && list?.length) setSelected(list[0].id); }, [list, selected]);
  useEffect(() => { if (selected) api(`/api/backtests/${selected}`).then(setResult).catch(() => setResult(null)); }, [selected]);
  useEffect(() => {
    if (!job || job.status !== "running") return;
    const t = setInterval(async () => {
      const j = await api<Job>(`/api/backtests/jobs/${job.id}`);
      setJob(j);
      if (j.status === "done" && j.result_id) { refreshList(); setSelected(j.result_id); }
    }, 1000);
    return () => clearInterval(t);
  }, [job, refreshList]);

  async function run(kind: "backtest" | "walk_forward" | "strategy_lab") {
    setErr(null);
    try {
      const parsedGrid = Object.fromEntries(Object.entries(grid).filter(([, v]) => v.trim()).map(([k, v]) => [k,
        v.split(",").map((x) => x.trim()).filter(Boolean).map((x) => (x === "true" ? true : x === "false" ? false : Number(x)))]));
      const j = await post<Job>("/api/backtests", kind === "backtest" ? { kind, params } : kind === "strategy_lab" ? { kind, holdout } : { kind, train, test, grid: parsedGrid });
      setJob(j);
    } catch (e: any) { setErr(e.message); }
  }

  const running = job?.status === "running";
  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Backtesting & validation</h1>
      <div className="card text-sm text-muted space-y-1">
        <p><b className="text-slate-200">Backtest:</b> replays real past sessions through the exact paper-trading engine: same risk limits, position sizing, charges and slippage.</p>
        <p><b className="text-slate-200">Walk-forward:</b> tunes settings on one block of days, then tests them on the <i>following, unseen</i> days, and repeats. Only the unseen results count. This exposes strategies that only look good because they were fitted to the past.</p>
        <p className="text-warn">Past performance does not predict future results. A strategy that fails here should never trade real money; one that passes still needs months of paper trading.</p>
      </div>

      <div className="card space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="font-medium">Strategy lab</div>
          {meta && <span className="text-xs text-muted ml-auto">Paper trading currently uses: <b className="text-slate-200">{meta.current_name}</b></span>}
        </div>
        <p className="text-sm text-muted">
          Compares {meta?.lab_candidates?.length ?? 8} strategies fixed in advance on the older days, picks one winner by a fixed rule, then tests only that winner on the most recent days, which it has never seen.
          Includes opening-range breakouts, wider stops and trailing stops, all aimed at cutting the share of each trade lost to costs.
        </p>
        <div className="flex flex-wrap items-end gap-2">
          <label className="text-xs text-muted space-y-1"><span className="block">Holdout (most recent sessions kept unseen)</span>
            <input type="number" className="input num w-40" value={holdout} min={5} onChange={(e) => setHoldout(Number(e.target.value))} /></label>
          <button className="btn-primary" disabled={running} onClick={() => run("strategy_lab")}>Run strategy lab (≈20 s)</button>
        </div>
      </div>

      <div className="grid lg:grid-cols-2 gap-4">
        <div className="card space-y-3">
          <div className="font-medium">Single backtest (all available real sessions)</div>
          {params ? (
            <div className="grid sm:grid-cols-2 gap-2">
              {Object.entries(params).map(([k, v]) => (
                <label key={k} className="text-xs text-muted space-y-1">
                  <span className="block">{PARAM_LABELS[k] ?? k}</span>
                  {k === "family" ? (
                    <select className="input" value={v} onChange={(e) => setParams({ ...params, [k]: e.target.value })}>
                      {(meta?.families ?? ["ema_vwap", "orb"]).map((f: string) => <option key={f} value={f}>{FAMILY_LABELS[f] ?? f}</option>)}
                    </select>
                  ) : typeof v === "boolean" ? (
                    <select className="input" value={String(v)} onChange={(e) => setParams({ ...params, [k]: e.target.value === "true" })}>
                      <option value="true">Yes</option><option value="false">No</option>
                    </select>
                  ) : (
                    <input type="number" step="any" className="input num" value={v} onChange={(e) => setParams({ ...params, [k]: Number(e.target.value) })} />
                  )}
                </label>
              ))}
            </div>
          ) : <Empty>Loading…</Empty>}
          <div className="flex gap-2">
            <button className="btn-primary" disabled={running || !params} onClick={() => run("backtest")}>Run backtest</button>
            <button className="btn-ghost" disabled={running} onClick={() => setParams(meta.defaults)}>Reset to defaults</button>
            <button className="btn-ghost" disabled={!params} onClick={() => paper.use(params, "Custom settings")}>Paper-trade these settings</button>
          </div>
          {paper.msg && <p className="text-sm text-brand">{paper.msg}</p>}
        </div>

        <div className="card space-y-3">
          <div className="font-medium">Walk-forward validation</div>
          <div className="grid grid-cols-2 gap-2">
            <label className="text-xs text-muted space-y-1"><span className="block">Training window (sessions)</span>
              <input type="number" className="input num" value={train} min={5} onChange={(e) => setTrain(Number(e.target.value))} /></label>
            <label className="text-xs text-muted space-y-1"><span className="block">Test window (sessions)</span>
              <input type="number" className="input num" value={test} min={2} onChange={(e) => setTest(Number(e.target.value))} /></label>
          </div>
          <div className="text-xs text-muted">Settings to try on each training window (comma-separated). Every extra option raises the risk of fitting noise; max 36 combinations.</div>
          {Object.keys(grid).map((k) => (
            <label key={k} className="text-xs text-muted flex items-center gap-2">
              <span className="w-48 shrink-0">{PARAM_LABELS[k] ?? k}</span>
              <input className="input num" value={grid[k]} onChange={(e) => setGrid({ ...grid, [k]: e.target.value })} />
            </label>
          ))}
          <button className="btn-primary" disabled={running} onClick={() => run("walk_forward")}>Run walk-forward (≈1 min)</button>
        </div>
      </div>

      {(job || err) && (
        <div className="card space-y-2">
          {err && <div className="text-loss text-sm">{err}</div>}
          {job && (
            <>
              <div className="flex justify-between text-sm"><span>{job.status === "failed" ? <span className="text-loss">Failed: {job.error}</span> : job.message}</span><span className="num">{Math.round(job.progress * 100)}%</span></div>
              <div className="h-2 bg-bg rounded overflow-hidden"><div className={`h-2 ${job.status === "failed" ? "bg-loss" : "bg-brand"} transition-all`} style={{ width: `${job.progress * 100}%` }} /></div>
            </>
          )}
        </div>
      )}

      <div className="flex items-center gap-2 flex-wrap">
        <h2 className="font-semibold">Results</h2>
        {list && list.length > 0 && (
          <select className="input w-auto ml-auto" value={selected ?? ""} onChange={(e) => setSelected(e.target.value)}>
            {list.map((r) => (
              <option key={r.id} value={r.id}>
                {new Date(r.created_at * 1000).toLocaleString("en-IN")} · {r.type === "walk_forward" ? "Walk-forward" : r.type === "strategy_lab" ? "Strategy lab" : "Backtest"} · {r.trades} trades · {signed(r.net_pnl)}{r.passed != null ? (r.passed ? " · PASSED" : " · not validated") : ""}
              </option>
            ))}
          </select>
        )}
      </div>
      {result ? <ResultView r={result} /> : <div className="card"><Empty>No results yet. Run a backtest above.</Empty></div>}
    </div>
  );
}

function ResultView({ r }: { r: any }) {
  if (r.type === "strategy_lab") return <LabView r={r} />;
  const wf = r.type === "walk_forward";
  const m = wf ? r.out_of_sample : r.metrics;
  const capital = r.config?.capital ?? 100000;
  return (
    <div className="space-y-4">
      {wf && (
        <div className={`card border-l-4 ${r.verdict.passed ? "border-l-gain" : "border-l-loss"} space-y-2`}>
          <div className={`font-semibold ${r.verdict.passed ? "text-gain" : "text-loss"}`}>{r.verdict.summary}</div>
          <div className="grid md:grid-cols-2 gap-x-6 gap-y-1 text-sm">
            {Object.entries(r.verdict.checks).map(([k, ok]) => (
              <div key={k} className="flex gap-2"><span className={ok ? "text-gain" : "text-loss"}>{ok ? "✓" : "✗"}</span><span className={ok ? "" : "text-muted"}>{k}</span></div>
            ))}
          </div>
        </div>
      )}

      <div className="text-xs text-muted">
        {wf ? "Out-of-sample (unseen) results only" : "Full-period backtest (in-sample: treat with suspicion)"} · data {r.range?.[0]} → {r.range?.[1]} · {r.data_source}
      </div>
      <div className="grid grid-cols-2 lg:grid-cols-6 gap-3">
        <Stat label="Net P&L" value={signed(m.net_pnl)} valueClass={tone(m.net_pnl)} sub={`${m.return_pct}% of capital`} />
        <Stat label="Before charges" value={signed(m.gross_pnl)} valueClass={tone(m.gross_pnl)} sub={`charges ${money(m.charges)}`} />
        <Stat label="Trades" value={m.trades} sub={`${m.sessions} sessions · ${m.trades_per_day}/day`} />
        <Stat label="Win rate" value={m.win_rate == null ? "—" : `${m.win_rate}%`} sub={`avg win ${signed(m.avg_win)} · loss ${signed(m.avg_loss)}`} />
        <Stat label="Profit factor" value={m.profit_factor ?? "—"} sub="wins ÷ losses; >1 = profitable" />
        <Stat label="Max drawdown" value={signed(m.max_drawdown)} valueClass="text-loss" sub={`${m.max_drawdown_pct}% · t-stat ${m.t_stat}`} />
      </div>

      <div className="card">
        <div className="label mb-2">Equity curve</div>
        <EquityChart base={capital} series={[
          { name: wf ? "Walk-forward (tuned, unseen days)" : "Strategy", color: "#4f8cff", points: r.equity },
          ...(wf ? [{ name: "Default settings (same days)", color: "#8b98ad", points: r.baseline_equity, dashed: true }] : []),
        ]} />
      </div>

      {wf && (
        <div className="card overflow-x-auto">
          <div className="label mb-2">Folds: tuned on training days vs tested on unseen days</div>
          <table className="tbl">
            <thead><tr><th>#</th><th>Training days</th><th>Chosen settings</th><th className="text-right">Training P&L</th><th>Test days</th><th className="text-right">Test P&L</th><th className="text-right">Default on test</th></tr></thead>
            <tbody>{r.folds.map((f: any) => (
              <tr key={f.fold}>
                <td>{f.fold}</td><td className="text-muted">{f.train[0]} → {f.train[1]}</td>
                <td className="text-xs">{Object.entries(f.chosen_params).map(([k, v]) => `${k}=${v}`).join(", ")}</td>
                <td className={`num text-right ${tone(f.in_sample?.net_pnl)}`}>{signed(f.in_sample?.net_pnl)}</td>
                <td className="text-muted">{f.test[0]} → {f.test[1]}</td>
                <td className={`num text-right font-medium ${tone(f.out_of_sample.net_pnl)}`}>{signed(f.out_of_sample.net_pnl)}</td>
                <td className={`num text-right ${tone(f.baseline_oos.net_pnl)}`}>{signed(f.baseline_oos.net_pnl)}</td>
              </tr>
            ))}</tbody>
          </table>
          <p className="text-xs text-muted mt-2">When training P&L is much better than test P&L, the tuning fitted noise in the past (overfitting).</p>
        </div>
      )}

      <div className="card">
        <div className="label mb-2">Daily net P&L</div>
        <PnlBars data={r.equity.map((e: any) => ({ period: e.date, pnl: e.pnl }))} />
      </div>

      <div className="card overflow-x-auto">
        <div className="label mb-2">Trades ({r.trades.length}{r.trades.length > 200 ? ", showing last 200" : ""})</div>
        <table className="tbl">
          <thead><tr><th>Date</th><th>Stock</th><th>Side</th><th className="text-right">Qty</th><th className="text-right">Entry</th><th className="text-right">Exit</th><th className="text-right">Charges</th><th className="text-right">Net</th><th>Exit</th></tr></thead>
          <tbody>{r.trades.slice(-200).reverse().map((t: any, i: number) => (
            <tr key={i}><td className="text-muted">{t.date}</td><td>{t.symbol}</td><td><SideBadge side={t.side} /></td><td className="num text-right">{qty(t.qty)}</td>
              <td className="num text-right">{t.entry.toFixed(2)}</td><td className="num text-right">{t.exit.toFixed(2)}</td>
              <td className="num text-right text-muted">{money(t.charges)}</td><td className={`num text-right ${tone(t.net)}`}>{signed(t.net)}</td><td>{t.exit_reason.replace("_", " ")}</td></tr>
          ))}</tbody>
        </table>
      </div>
      {r.data_notes && (
        <p className="text-xs text-muted">Data notes: fundamentals are {r.data_notes.fundamentals}.{" "}
          {Object.keys(r.data_notes.adjustments || {}).length > 0 && <>Corrections: {Object.entries(r.data_notes.adjustments).map(([k, v]) => `${k} (${v})`).join("; ")}.</>}</p>
      )}
    </div>
  );
}
