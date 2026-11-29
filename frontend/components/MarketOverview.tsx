"use client";
import { pct, tone, usePoll } from "@/lib/api";

type Overview = {
  nifty: { ltp: number; change_pct: number };
  banknifty: { ltp: number; change_pct: number } | null;
  sectors: { sector: string; change_pct: number; stocks: number }[];
  breadth: { advancing: number; declining: number };
  index_name?: string; index2_name?: string;
};

export default function MarketOverview() {
  const { data } = usePoll<Overview>("/api/market/overview", 5000);
  if (!data) return null;
  const max = Math.max(0.5, ...data.sectors.map((s) => Math.abs(s.change_pct)));
  const total = data.breadth.advancing + data.breadth.declining || 1;
  return (
    <div className="card space-y-3">
      <div className="label">Market overview</div>
      <div className="grid grid-cols-2 gap-2">
        <Idx name={data.index_name ?? "NIFTY 50"} v={data.nifty} />
        {data.banknifty ? <Idx name={data.index2_name ?? "NIFTY BANK"} v={data.banknifty} /> : <div className="bg-bg/60 rounded-lg px-3 py-2 text-xs text-muted">{data.index2_name ?? "NIFTY BANK"} not available in demo</div>}
      </div>
      <div>
        <div className="flex justify-between text-xs mb-1"><span className="text-gain">{data.breadth.advancing} advancing</span><span className="text-loss">{data.breadth.declining} declining</span></div>
        <div className="flex h-2 rounded overflow-hidden bg-line"><div className="bg-gain" style={{ width: `${(data.breadth.advancing / total) * 100}%` }} /><div className="bg-loss flex-1" /></div>
      </div>
      <div className="space-y-1">
        <div className="text-xs text-muted">Sector performance today (average of tracked stocks)</div>
        {data.sectors.map((s) => (
          <div key={s.sector} className="grid grid-cols-[110px_1fr_64px] items-center gap-2 text-xs">
            <span className="truncate">{s.sector}</span>
            <div className="relative h-2 bg-bg rounded">
              <div className="absolute top-0 h-2 w-px bg-line left-1/2" />
              <div className={`absolute top-0 h-2 rounded ${s.change_pct >= 0 ? "bg-gain left-1/2" : "bg-loss right-1/2"}`} style={{ width: `${(Math.abs(s.change_pct) / max) * 50}%` }} />
            </div>
            <span className={`num text-right ${tone(s.change_pct)}`}>{pct(s.change_pct)}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function Idx({ name, v }: { name: string; v: { ltp: number; change_pct: number } }) {
  return (
    <div className="bg-bg/60 rounded-lg px-3 py-2">
      <div className="text-[11px] text-muted">{name}</div>
      <div className="num">{v.ltp.toLocaleString("en-IN", { maximumFractionDigits: 2 })} <span className={`text-xs ${tone(v.change_pct)}`}>{pct(v.change_pct)}</span></div>
    </div>
  );
}
