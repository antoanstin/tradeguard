"use client";
import { money, pct, usePoll } from "@/lib/api";

export default function MLPrediction({ symbol }: { symbol: string }) {
  const { data: p } = usePoll<any>(`/api/ml/predict/${encodeURIComponent(symbol)}`, 8000);
  if (!p) return null;
  return (
    <div className="card space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="label">AI prediction</div>
        {p.available && (
          <span className={`text-[11px] rounded px-1.5 py-0.5 ${p.validated ? "bg-gain/15 text-gain" : "bg-warn/15 text-warn"}`}>
            {p.kind_label} · {p.validated ? "validated" : "NOT validated: research only"}
          </span>
        )}
      </div>
      {!p.available ? <div className="text-sm text-muted">{p.reason}</div> : (
        <>
          <div className="text-sm">
            Likely range by 15:15 (80% band): <b className="num">{money(p.range_low)} – {money(p.range_high)}</b>
            <span className="text-muted"> · middle {money(p.range_mid)} · now {money(p.price)}</span>
          </div>
          <div className="grid sm:grid-cols-2 gap-2">
            {(["long", "short"] as const).map((side) => {
              const s = p.sides[side];
              const good = s.expected_R > 0;
              return (
                <div key={side} className="bg-bg/60 rounded-lg p-3 space-y-1 text-sm">
                  <div className="flex justify-between"><b>{side === "long" ? "Buy (long)" : "Sell (short)"}</b>
                    <span className={good ? "text-gain" : "text-loss"}>{good ? "positive expectation" : "negative expectation"}</span></div>
                  <div>Chance target before stop: <b className="num">{(s.probability * 100).toFixed(1)}%</b> <span className="text-muted">(needs {(p.breakeven_prob * 100).toFixed(0)}% to cover costs)</span></div>
                  <div>Expected return after costs: <b className={`num ${good ? "text-gain" : "text-loss"}`}>{pct(s.expected_return_pct)}</b> <span className="text-muted">({s.expected_R > 0 ? "+" : ""}{s.expected_R}R)</span></div>
                  <div>Planned downside: <span className="num text-loss">{pct(s.downside_pct)}</span> <span className="text-muted">· stop {money(s.stop)} · target {money(s.target)}</span></div>
                  {s.reasons.length > 0 && <ul className="text-xs text-muted list-disc pl-4">{s.reasons.slice(0, 3).map((r: string) => <li key={r}>{r}</li>)}</ul>}
                </div>
              );
            })}
          </div>
          <p className="text-xs text-muted">
            Model quality on unseen days: Brier skill {p.brier_skill} ({p.brier_skill > 0 ? "beats" : "does not beat"} the average win rate), price-range coverage {(p.range_coverage * 100).toFixed(0)}%.
            Costs alone are {p.cost_R}× the planned risk on this stock.
          </p>
        </>
      )}
    </div>
  );
}
