"use client";
import { confirmDialog } from "@/components/ConfirmDialog";
import { useEffect, useState } from "react";
import { api, post, signed, tone, usePoll } from "@/lib/api";
import { Empty } from "@/components/ui";
import EquityChart from "@/components/EquityChart";

type Job = { id: string; status: string; progress: number; message: string; result_id: string | null; error: string | null };
type ModelRow = { id: string; created_at: number; kind: string; kind_label: string; market?: string; validated: boolean; oos_net_pnl: number; brier_skill: number };

const KINDS = [
  { k: "logreg", l: "Logistic regression", d: "Linear baseline; hard to overfit" },
  { k: "rf", l: "Random forest", d: "Many shallow decision trees" },
  { k: "gbm", l: "Gradient boosting", d: "XGBoost if installed, else scikit-learn" },
];

export default function Models() {
  const { data: list, refresh } = usePoll<{ models: ModelRow[]; active: string | null }>("/api/ml/models", 5000);
  const { data: summary } = usePoll<any>("/api/summary", 5000);
  const [kinds, setKinds] = useState<string[]>(["logreg", "rf", "gbm"]);
  const [minTrain, setMinTrain] = useState(30);
  const [test, setTest] = useState(10);
  const [minEv, setMinEv] = useState(0.1);
  const [job, setJob] = useState<Job | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [meta, setMeta] = useState<any>(null);

  useEffect(() => { if (!sel && list?.models.length) setSel(list.models[0].id); }, [list, sel]);
  useEffect(() => { if (sel) api(`/api/ml/models/${sel}`).then(setMeta).catch(() => setMeta(null)); }, [sel]);
  useEffect(() => {
    if (!job || job.status !== "running") return;
    const t = setInterval(async () => {
      const j = await api<Job>(`/api/backtests/jobs/${job.id}`);
      setJob(j);
      if (j.status === "done" && j.result_id) { refresh(); setSel(j.result_id); }
    }, 1000);
    return () => clearInterval(t);
  }, [job, refresh]);

  async function train() {
    setErr(null);
    try { setJob(await post<Job>("/api/ml/train", { kinds, min_train: minTrain, test, min_ev_R: minEv })); }
    catch (e: any) { setErr(e.message); }
  }
  async function activate(id: string | null) {
    setErr(null);
    if (id && !(await confirmDialog(meta?.validated
      ? { title: "Use this model for paper trades?", confirmLabel: "Use model", body: "It will propose PAPER trades. Risk limits still apply." }
      : { title: "Use an unvalidated model?", tone: "warn", confirmLabel: "Use for paper trades",
          body: "This model did not prove an edge on unseen data.\n\nUse it for PAPER trades anyway, for research? Risk limits still apply and live trading stays locked." }))) return;
    try { await post("/api/ml/activate", { model_id: id, min_ev_R: minEv }); refresh(); }
    catch (e: any) { setErr(e.message); }
  }

  const running = job?.status === "running";
  const active = list?.active;
  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">AI models</h1>
      <div className="card text-sm text-muted space-y-1">
        <p>Each model predicts, for every eligible stock and moment, the <b className="text-slate-200">probability that the target is hit before the stop-loss</b> by 15:15. It also predicts an <b className="text-slate-200">80% price range</b>. Probabilities are calibrated, so "30%" should mean it happens about 30% of the time.</p>
        <p>Models are trained only on days <i>before</i> each test window, then judged on how they predict and trade the unseen days, after charges. A model that can't beat the base rate or the costs is <b className="text-slate-200">not validated</b>.</p>
        <p className="text-warn">Predictions are estimates, not guarantees. Only validated models should ever be considered for real money, and live trading is still locked.</p>
      </div>

      <div className="card space-y-3">
        <div className="font-medium">Train & evaluate (real data · ~1–2 min)</div>
        <div className="flex flex-wrap gap-3">
          {KINDS.map((x) => (
            <label key={x.k} className="flex items-start gap-2 text-sm rounded-lg border border-line px-3 py-2">
              <input type="checkbox" className="mt-1" checked={kinds.includes(x.k)} onChange={(e) => setKinds(e.target.checked ? [...kinds, x.k] : kinds.filter((k) => k !== x.k))} />
              <span>{x.l}<span className="block text-xs text-muted">{x.d}</span></span>
            </label>
          ))}
        </div>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
          <Num label="First training window (sessions)" v={minTrain} set={setMinTrain} />
          <Num label="Test window (sessions)" v={test} set={setTest} />
          <Num label="Min. expected value to trade (R)" v={minEv} set={setMinEv} step={0.05} />
        </div>
        <p className="text-xs text-muted">LSTM isn't offered: with about 60 days of 5-minute data a sequence model would mostly memorise noise. It's worth trying only once the data archive is much larger.</p>
        <button className="btn-primary" disabled={running || !kinds.length} onClick={train}>Train models</button>
        {job && (
          <div className="space-y-1">
            <div className="flex justify-between text-sm"><span>{job.status === "failed" ? <span className="text-loss">Failed: {job.error}</span> : job.message}</span><span className="num">{Math.round(job.progress * 100)}%</span></div>
            <div className="h-2 bg-bg rounded overflow-hidden"><div className="h-2 bg-brand transition-all" style={{ width: `${job.progress * 100}%` }} /></div>
          </div>
        )}
        {err && <div className="text-sm text-loss">{err}</div>}
      </div>

      <div className="card flex flex-wrap items-center gap-2 text-sm">
        <span className="label">Paper-trading signal source</span>
        <b>{summary?.signal_source?.type === "ml" ? `AI model ${summary.signal_source.model_id}${summary.signal_source.validated ? "" : " (not validated)"}` : "Rule-based strategy"}</b>
        {active && <button className="btn-ghost ml-auto" onClick={() => activate(null)}>Switch back to rule-based</button>}
      </div>

      <div className="flex items-center gap-2 flex-wrap">
        <h2 className="font-semibold">Trained models</h2>
        {list && list.models.length > 0 && (
          <select className="input w-auto ml-auto" value={sel ?? ""} onChange={(e) => setSel(e.target.value)}>
            {list.models.map((m) => (
              <option key={m.id} value={m.id}>
                {new Date(m.created_at * 1000).toLocaleString("en-IN")} · {m.market === "US" ? "US stocks" : "NSE"} · {m.kind_label} · {m.validated ? "VALIDATED" : "not validated"}{m.id === active ? " · active" : ""}
              </option>
            ))}
          </select>
        )}
      </div>
      {meta ? <ModelView m={meta} active={active === meta.id} onActivate={() => activate(meta.id)} /> : <div className="card"><Empty>No models yet. Train one above.</Empty></div>}
    </div>
  );
}

function Num({ label, v, set, step = 1 }: { label: string; v: number; set: (n: number) => void; step?: number }) {
  return (
    <label className="text-xs text-muted space-y-1"><span className="block">{label}</span>
      <input type="number" step={step} className="input num" value={v} onChange={(e) => set(Number(e.target.value))} /></label>
  );
}

function ModelView({ m, active, onActivate }: { m: any; active: boolean; onActivate: () => void }) {
  const chosen = m.results[m.kind];
  const capital = 100000;
  return (
    <div className="space-y-4">
      <div className={`card border-l-4 ${m.validated ? "border-l-gain" : "border-l-loss"} space-y-2`}>
        <div className="flex flex-wrap items-center gap-2">
          <span className={`font-semibold ${m.validated ? "text-gain" : "text-loss"}`}>{m.kind_label}: {chosen.verdict.summary}</span>
          {!active && <button className="btn-ghost ml-auto" onClick={onActivate}>Use for paper trading</button>}
          {active && <span className="ml-auto text-xs text-brand font-semibold">ACTIVE for paper trading</span>}
        </div>
        <div className="grid md:grid-cols-2 gap-x-6 gap-y-1 text-sm">
          {Object.entries(chosen.verdict.checks).map(([k, ok]) => (
            <div key={k} className="flex gap-2"><span className={ok ? "text-gain" : "text-loss"}>{ok ? "✓" : "✗"}</span><span className={ok ? "" : "text-muted"}>{k}</span></div>
          ))}
        </div>
        <div className="text-xs text-muted">Trained on {m.samples.toLocaleString("en-IN")} samples from {m.data_range[0]} → {m.data_range[1]} · chosen by {m.selection_rule} · label: target {m.label.target_r_mult}× a stop of {m.label.stop_atr_mult}× 5-min ATR, {m.label.horizon}</div>
      </div>

      <div className="card overflow-x-auto">
        <div className="label mb-2">Comparison on unseen days</div>
        <table className="tbl">
          <thead><tr><th>Model</th><th className="text-right">AUC long / short</th><th className="text-right">Brier skill</th><th className="text-right">Range coverage</th><th className="text-right">Trades</th><th className="text-right">Net P&L</th><th className="text-right">Profit factor</th></tr></thead>
          <tbody>
            {Object.entries(m.results).map(([k, r]: [string, any]) => (
              <tr key={k} className={k === m.kind ? "bg-panel2" : ""}>
                <td>{r.label}{k === m.kind && <span className="text-xs text-brand"> · chosen</span>}</td>
                <td className="num text-right">{fmt(r.classification.long.auc)} / {fmt(r.classification.short.auc)}</td>
                <td className={`num text-right ${r.brier_skill_avg > 0 ? "text-gain" : "text-loss"}`}>{r.brier_skill_avg}</td>
                <td className="num text-right">{(r.range_coverage * 100).toFixed(0)}%</td>
                <td className="num text-right">{r.trading.trades}</td>
                <td className={`num text-right ${tone(r.trading.net_pnl)}`}>{signed(r.trading.net_pnl)}</td>
                <td className="num text-right">{r.trading.profit_factor ?? "—"}</td>
              </tr>
            ))}
            <tr className="text-muted"><td>Rule-based strategy (same days)</td><td className="text-right">—</td><td className="text-right">—</td><td className="text-right">—</td>
              <td className="num text-right">{m.baseline.trades}</td><td className={`num text-right ${tone(m.baseline.net_pnl)}`}>{signed(m.baseline.net_pnl)}</td><td className="num text-right">{m.baseline.profit_factor ?? "—"}</td></tr>
          </tbody>
        </table>
        <p className="text-xs text-muted mt-2">AUC 0.5 = no better than a coin flip. Brier skill above 0 means the probabilities beat simply guessing the average win rate. Coverage near 80% means the price ranges are honest.</p>
      </div>

      <div className="grid lg:grid-cols-2 gap-4">
        <div className="card">
          <div className="label mb-2">Calibration: predicted vs actual win rate ({m.kind_label})</div>
          <Reliability bins={chosen.classification.long.reliability} bins2={chosen.classification.short.reliability} />
        </div>
        <div className="card">
          <div className="label mb-2">What the model relies on most</div>
          <div className="space-y-1">
            {m.importance.map((f: any) => (
              <div key={f.feature} className="grid grid-cols-[170px_1fr_44px] items-center gap-2 text-xs">
                <span className="truncate">{f.label}</span>
                <div className="h-2 bg-bg rounded"><div className="h-2 bg-brand rounded" style={{ width: `${(f.importance / m.importance[0].importance) * 100}%` }} /></div>
                <span className="num text-right">{(f.importance * 100).toFixed(1)}%</span>
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="card">
        <div className="label mb-2">Paper trading on unseen days: {m.kind_label} vs rule-based</div>
        <EquityChart base={capital} series={[
          { name: m.kind_label, color: "#4f8cff", points: chosen.equity },
          { name: "Rule-based", color: "#8b98ad", points: m.baseline_equity, dashed: true },
        ]} />
      </div>

      <ul className="text-xs text-muted list-disc pl-5">{m.notes.map((n: string) => <li key={n}>{n}</li>)}</ul>
    </div>
  );
}

const fmt = (v: number | null) => (v == null ? "—" : v.toFixed(3));

function Reliability({ bins, bins2 }: { bins: any[]; bins2: any[] }) {
  const S = 220, pad = 28;
  const max = Math.max(0.5, ...bins.concat(bins2).flatMap((b) => [b.predicted, b.actual])) * 1.05;
  const x = (v: number) => pad + (v / max) * (S - pad - 8);
  const y = (v: number) => S - pad - (v / max) * (S - pad - 8);
  return (
    <div className="flex flex-wrap items-center gap-4">
      <svg viewBox={`0 0 ${S} ${S}`} className="w-60 h-60">
        <line x1={x(0)} y1={y(0)} x2={x(max)} y2={y(max)} stroke="#2a3850" strokeDasharray="4 4" />
        <line x1={pad} y1={S - pad} x2={S - 4} y2={S - pad} stroke="#2a3850" />
        <line x1={pad} y1={4} x2={pad} y2={S - pad} stroke="#2a3850" />
        <text x={S / 2} y={S - 6} fontSize="9" fill="#8b98ad" textAnchor="middle">predicted probability</text>
        <text x={8} y={S / 2} fontSize="9" fill="#8b98ad" textAnchor="middle" transform={`rotate(-90 8 ${S / 2})`}>actual win rate</text>
        {bins.map((b, i) => <circle key={`l${i}`} cx={x(b.predicted)} cy={y(b.actual)} r={Math.min(9, 2 + Math.sqrt(b.count) / 12)} fill="#16c784" opacity={0.75} />)}
        {bins2.map((b, i) => <circle key={`s${i}`} cx={x(b.predicted)} cy={y(b.actual)} r={Math.min(9, 2 + Math.sqrt(b.count) / 12)} fill="#ea3943" opacity={0.6} />)}
        <text x={x(max) - 2} y={y(max) + 12} fontSize="9" fill="#8b98ad" textAnchor="end">perfect</text>
      </svg>
      <div className="text-xs text-muted space-y-1 max-w-xs">
        <div><span className="text-gain">●</span> long trades &nbsp; <span className="text-loss">●</span> short trades (dot size = number of samples)</div>
        <div>Dots on the dashed line mean the probabilities can be trusted. A cluster in one spot means the model rarely says anything different from the average: no useful signal.</div>
      </div>
    </div>
  );
}
