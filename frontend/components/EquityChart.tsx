"use client";
import { useState } from "react";
import { money } from "@/lib/api";

type Pt = { date: string; equity: number };
type Series = { name: string; color: string; points: Pt[]; dashed?: boolean };

/** Lightweight multi-series line chart for equity curves (SVG, no dependency). */
export default function EquityChart({ series, base, height = 240 }: { series: Series[]; base: number; height?: number }) {
  const [hover, setHover] = useState<number | null>(null);
  const n = Math.max(...series.map((s) => s.points.length), 0);
  if (n < 2) return <div className="text-sm text-muted py-6 text-center">Not enough days to draw a curve.</div>;
  const all = series.flatMap((s) => s.points.map((p) => p.equity)).concat(base);
  const lo = Math.min(...all), hi = Math.max(...all);
  const pad = (hi - lo) * 0.08 || 1;
  const y = (v: number) => height - 20 - ((v - (lo - pad)) / (hi - lo + 2 * pad)) * (height - 30);
  const x = (i: number) => 4 + (i / (n - 1)) * 592;
  const dates = series[0].points.map((p) => p.date);
  return (
    <div>
      <div className="flex flex-wrap gap-3 text-xs mb-1 min-h-5">
        {series.map((s) => (
          <span key={s.name} className="flex items-center gap-1">
            <span className="inline-block w-3 h-0.5" style={{ background: s.color }} />{s.name}
            {hover != null && s.points[hover] && <span className="num text-slate-200 ml-1">{money(s.points[hover].equity)}</span>}
          </span>
        ))}
        {hover != null && <span className="text-muted ml-auto">{dates[hover]}</span>}
      </div>
      <svg viewBox={`0 0 600 ${height}`} className="w-full" style={{ height }}
        onMouseMove={(e) => {
          const r = (e.currentTarget as SVGSVGElement).getBoundingClientRect();
          setHover(Math.max(0, Math.min(n - 1, Math.round(((e.clientX - r.left) / r.width * 600 - 4) / 592 * (n - 1)))));
        }}
        onMouseLeave={() => setHover(null)}>
        <line x1="0" x2="600" y1={y(base)} y2={y(base)} stroke="#2a3850" strokeDasharray="4 4" />
        <text x="596" y={y(base) - 4} textAnchor="end" fontSize="10" fill="#8b98ad">starting capital</text>
        {series.map((s) => (
          <polyline key={s.name} fill="none" stroke={s.color} strokeWidth="2" strokeDasharray={s.dashed ? "5 4" : undefined}
            points={s.points.map((p, i) => `${x(i)},${y(p.equity)}`).join(" ")} />
        ))}
        {hover != null && <line x1={x(hover)} x2={x(hover)} y1="0" y2={height - 20} stroke="#4f8cff55" />}
        <text x="4" y={height - 4} fontSize="10" fill="#8b98ad">{dates[0]}</text>
        <text x="596" y={height - 4} fontSize="10" fill="#8b98ad" textAnchor="end">{dates[dates.length - 1]}</text>
      </svg>
    </div>
  );
}
