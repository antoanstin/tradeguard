"use client";
import { confirmDialog } from "@/components/ConfirmDialog";
import { useState } from "react";
import { api, money, post, qty, signed, tone, type Signal } from "@/lib/api";

export function Stat({ label, value, sub, valueClass = "" }: { label: string; value: React.ReactNode; sub?: React.ReactNode; valueClass?: string }) {
  return (
    <div className="card">
      <div className="label">{label}</div>
      <div className={`mt-1 text-xl font-semibold num ${valueClass}`}>{value}</div>
      {sub && <div className="mt-0.5 text-xs text-muted">{sub}</div>}
    </div>
  );
}

/** Simple SVG bar chart for P&L by period (green up / red down, zero baseline). */
export function PnlBars({ data, height = 180 }: { data: { period: string; pnl: number }[]; height?: number }) {
  const [hover, setHover] = useState<number | null>(null);
  if (!data.length) return <Empty>No closed trading days yet.</Empty>;
  const max = Math.max(1, ...data.map((d) => Math.abs(d.pnl)));
  const w = 100 / data.length;
  const mid = height / 2;
  const h = hover != null ? data[hover] : null;
  return (
    <div>
      <div className="h-5 text-xs text-muted">{h ? <>{h.period}: <span className={`num ${tone(h.pnl)}`}>{signed(h.pnl)}</span></> : "Hover a bar"}</div>
      <svg viewBox={`0 0 100 ${height}`} preserveAspectRatio="none" className="w-full" style={{ height }} onMouseLeave={() => setHover(null)}>
        <line x1="0" x2="100" y1={mid} y2={mid} stroke="#2a3850" strokeWidth="0.3" vectorEffect="non-scaling-stroke" />
        {data.map((d, i) => {
          const bh = (Math.abs(d.pnl) / max) * (mid - 4);
          return (
            <rect key={d.period} x={i * w + w * 0.15} width={w * 0.7} y={d.pnl >= 0 ? mid - bh : mid} height={Math.max(bh, 0.5)}
              fill={d.pnl >= 0 ? "#16c784" : "#ea3943"} opacity={hover == null || hover === i ? 1 : 0.45}
              onMouseEnter={() => setHover(i)} />
          );
        })}
      </svg>
    </div>
  );
}

export function Empty({ children }: { children: React.ReactNode }) {
  return <div className="text-sm text-muted py-6 text-center">{children}</div>;
}

export function SideBadge({ side }: { side: string }) {
  return <span className={`text-xs font-bold px-1.5 py-0.5 rounded ${side === "BUY" ? "bg-gain/15 text-gain" : "bg-loss/15 text-loss"}`}>{side === "SELL" ? "SELL (short)" : side}</span>;
}

export function SignalCard({ s, onDone }: { s: Signal; onDone?: () => void }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  async function act(kind: "approve" | "reject") {
    setBusy(true); setErr(null);
    try {
      let body: any = undefined;
      if (kind === "approve") {
        const live = await api<{ enabled: boolean }>("/api/live/status");
        if (live.enabled) {
          const value = s.entry * s.quantity;
          const ok = await confirmDialog({ title: "Place a real order at Zerodha?", tone: "danger", confirmLabel: "Place real order", body:
            `${s.side === "BUY" ? "BUY" : "SELL (short)"} ${s.quantity} ${s.symbol} at market (~₹${s.entry.toFixed(2)})\n` +
            `Value ≈ ₹${value.toLocaleString("en-IN", { maximumFractionDigits: 0 })}\nStop-loss ₹${s.stop_loss.toFixed(2)} (placed at Zerodha) · target ₹${s.target.toFixed(2)}\n` +
            `Planned loss if stopped ≈ ₹${s.risk_amount.toFixed(0)} plus charges (can be larger if the price gaps).\n\nThis uses real money.` });
          if (!ok) { setBusy(false); return; }
          body = { live_confirmed: true, quantity: s.quantity };
        }
      }
      await post(`/api/signals/${s.id}/${kind}`, body);
      onDone?.();
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  return (
    <div className="card space-y-3">
      <div className="flex items-center gap-2 flex-wrap">
        <span className="font-semibold">{s.symbol}</span>
        <SideBadge side={s.side} />
        {s.probability != null
          ? <span className="text-xs text-muted">AI model · {(s.probability * 100).toFixed(0)}% calibrated probability</span>
          : <span className="text-xs text-muted">confidence: {s.confidence} (rule-based, not a probability)</span>}
        <span className="ml-auto text-xs text-muted">{s.status}</span>
      </div>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-sm">
        <KV k="Entry" v={money(s.entry)} />
        <KV k="Stop-loss" v={money(s.stop_loss)} c="text-loss" />
        <KV k="Target" v={money(s.target)} c="text-gain" />
        <KV k="Quantity" v={qty(s.quantity)} />
        <KV k="Planned risk" v={money(s.risk_amount)} c="text-loss" />
        <KV k="Potential reward" v={money(s.reward_amount)} c="text-gain" />
        <KV k="Est. charges" v={money(s.est_charges)} />
        <KV k="Risk : reward" v={`1 : ${s.risk_reward}`} />
        {s.expected_return_pct != null && <KV k="Expected return (after costs)" v={`${s.expected_return_pct > 0 ? "+" : ""}${s.expected_return_pct.toFixed(2)}%`} c={s.expected_return_pct > 0 ? "text-gain" : "text-loss"} />}
        {s.range_low != null && s.range_high != null && <KV k="Likely range by 15:15" v={`${s.range_low.toFixed(1)} – ${s.range_high.toFixed(1)}`} />}
      </div>
      <details className="text-sm">
        <summary className="cursor-pointer text-muted">Why this trade? ({s.reasons.length} reasons)</summary>
        <ul className="mt-2 list-disc pl-5 space-y-0.5 text-slate-300">{s.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
      </details>
      <p className="text-xs text-muted">Actual loss can exceed planned risk if price gaps past the stop-loss.</p>
      {s.block_reason && <p className="text-xs text-warn">Blocked: {s.block_reason}</p>}
      {err && <p className="text-xs text-loss">{err}</p>}
      {s.status === "proposed" && (
        <div className="flex gap-2">
          <button className="btn-gain" disabled={busy} onClick={() => act("approve")}>Approve trade</button>
          <button className="btn-ghost" disabled={busy} onClick={() => act("reject")}>Reject</button>
        </div>
      )}
    </div>
  );
}

function KV({ k, v, c = "" }: { k: string; v: React.ReactNode; c?: string }) {
  return (
    <div className="bg-bg/60 rounded-lg px-2 py-1.5">
      <div className="text-[11px] text-muted">{k}</div>
      <div className={`num ${c}`}>{v}</div>
    </div>
  );
}
