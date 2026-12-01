"use client";
import { confirmDialog } from "@/components/ConfirmDialog";
import { useState } from "react";
import { post, usePoll } from "@/lib/api";

type Kind = "demo" | "replay" | "replay_us" | "live_yahoo";
type Info = {
  kind: Kind; label: string; source: string; is_real: boolean; symbols: number;
  sessions_total: number | null; session_index: number; first_session?: string; last_session?: string;
  finished: boolean; fundamentals_loaded?: number; skipped_symbols?: Record<string, string>; adjustments?: Record<string, string>; notes?: string[];
  tick_seconds: number; market_open?: boolean; health?: { ok: boolean; reason: string }; market_name?: string; fx_rate?: number | null; data_ready_note?: string;
};

const NAMES: Record<Kind, string> = { demo: "demo simulation", replay: "REAL NSE data replay", replay_us: "REAL US stocks replay", live_yahoo: "today's real NSE prices" };

const SPEEDS = [
  { s: 0.2, l: "Turbo (0.2 s per bar, ~15 s a day)" },
  { s: 1, l: "Very fast (1 s per bar)" },
  { s: 2, l: "Fast (2 s per 5-min bar)" },
  { s: 5, l: "Medium (5 s per bar)" },
  { s: 10, l: "Slow (10 s per bar)" },
  { s: 30, l: "Very slow (30 s per bar)" },
];

export default function DataSource() {
  const { data: info, refresh } = usePoll<Info>("/api/data-source", 5000);
  const [start, setStart] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  async function addDays() {
    setBusy(true); setMsg(null);
    try {
      const r = await post<any>("/api/data-source/add-days");
      setMsg({ ok: true, text: r.message });
      refresh();
    } catch (e: any) { setMsg({ ok: false, text: e.message }); } finally { setBusy(false); }
  }

  async function load(kind: Kind, refreshData = false) {
    if (!(await confirmDialog({ title: `Switch to ${NAMES[kind]}?`, tone: "warn", confirmLabel: "Switch",
      body: "Your paper positions, trades and analytics will be cleared so results from different data never mix. Your risk settings are kept." }))) return;
    setBusy(true); setMsg(null);
    try {
      const r = await post<Info>("/api/data-source", { kind, start_date: start || null, refresh: refreshData });
      setMsg({ ok: true, text: kind === "live_yahoo" ? `Loaded ${r.symbols} stocks with today's prices.` : kind !== "demo" ? `Loaded ${r.symbols} stocks, ${r.sessions_total} sessions (${r.first_session} → ${r.last_session}).` : "Switched to demo simulation." });
      refresh();
    } catch (e: any) { setMsg({ ok: false, text: e.message }); } finally { setBusy(false); }
  }

  return (
    <div id="data" className="card space-y-3 scroll-mt-20">
      <div className="flex items-center gap-2 flex-wrap">
        <div className="text-sm font-medium">Market data source</div>
        {info && <span className={`text-xs font-semibold rounded-full px-2 py-0.5 ${info.is_real ? "bg-gain/15 text-gain" : "bg-warn/15 text-warn"}`}>{info.label}</span>}
      </div>

      <div className="grid sm:grid-cols-2 xl:grid-cols-4 gap-2 text-sm">
        <div className={`rounded-lg border p-3 ${info?.kind === "demo" ? "border-brand" : "border-line"}`}>
          <b>Demo simulation</b>
          <div className="text-xs text-muted">Random prices for learning the controls. Works offline.</div>
        </div>
        <div className={`rounded-lg border p-3 ${info?.kind === "replay" ? "border-brand" : "border-line"}`}>
          <b>Real data · NSE replay</b>
          <div className="text-xs text-muted">Real NSE prices (Yahoo Finance) from the last ~60 trading days, replayed bar by bar. Works any time, even when the market is closed.</div>
        </div>
        <div className={`rounded-lg border p-3 ${info?.kind === "replay_us" ? "border-brand" : "border-line"}`}>
          <b>Real data · US stocks replay</b>
          <div className="text-xs text-muted">Apple, Tesla, big tech, chipmakers and EV makers (NYSE/Nasdaq), last ~60 days. Paper only. Prices converted to ₹ at the previous day's USD/INR rate; no short selling.</div>
        </div>
        <div className={`rounded-lg border p-3 ${info?.kind === "live_yahoo" ? "border-brand" : "border-line"}`}>
          <b>Real data · today, live</b>
          <div className="text-xs text-muted">Today's NSE prices from Yahoo Finance at the real market pace (09:15–15:30 IST). Paper only; the autopilot uses this. Real-money orders still need Zerodha.</div>
        </div>
      </div>

      <div className="flex flex-wrap items-end gap-2">
        <label className="text-xs text-muted space-y-1">
          <span className="block">Replay start date (optional)</span>
          <input type="date" className="input w-44" value={start} onChange={(e) => setStart(e.target.value)}
            min={info?.first_session} max={info?.last_session} />
        </label>
        {info?.kind !== "live_yahoo" && (
          <button className="btn-ghost" disabled={busy} onClick={() => load("live_yahoo")}>{busy ? "Loading today's prices…" : "Use today's live prices"}</button>
        )}
        {info && (info.kind === "replay" || info.kind === "replay_us") && (
          <>
            <button className="btn-primary" disabled={busy} onClick={addDays}>{busy ? "Checking for new days…" : "Add new trading days"}</button>
            <button className="btn-ghost" disabled={busy} onClick={() => load(info.kind, true)}>Start over with fresh data</button>
          </>
        )}
        {info?.kind !== "replay" && (
          <button className={info?.kind === "demo" ? "btn-primary" : "btn-ghost"} disabled={busy} onClick={() => load("replay")}>{busy ? "Loading real data…" : "Load NSE replay"}</button>
        )}
        {info?.kind !== "replay_us" && (
          <button className={info?.kind === "demo" ? "btn-primary" : "btn-ghost"} disabled={busy} onClick={() => load("replay_us")}>{busy ? "Loading real data…" : "Load US stocks replay"}</button>
        )}
        {info?.kind !== "demo" && <button className="btn-ghost" disabled={busy} onClick={() => load("demo")}>Use demo simulation</button>}
      </div>

      {info?.kind === "live_yahoo" && (
        <div className="text-xs text-muted space-y-1">
          <div>{info.symbols} stocks · market {info.market_open ? <b className="text-gain">open</b> : <b>closed</b>}
            {info.health && <> · {info.health.ok ? <span className="text-gain">data OK</span> : <span className="text-warn">{info.health.reason}</span>}</>}</div>
          <ul className="list-disc pl-5">{info.notes?.map((n) => <li key={n}>{n}</li>)}</ul>
        </div>
      )}

      {info?.kind !== "live_yahoo" && <label className="text-xs text-muted flex items-center gap-2">
        Replay speed
        <select className="input w-56" value={info?.tick_seconds ?? 10}
          onChange={async (e) => { await post("/api/settings/speed", { seconds: Number(e.target.value) }); refresh(); }}>
          {SPEEDS.map((x) => <option key={x.s} value={x.s}>{x.l}</option>)}
        </select>
      </label>}

      {msg && <div className={`text-sm ${msg.ok ? "text-gain" : "text-loss"}`}>{msg.text}</div>}
      {info && (info.kind === "replay" || info.kind === "replay_us") && (
        <p className="text-xs text-muted">"Add new trading days" fetches days since your last one ({info.data_ready_note ?? "after each market close"}) and continues the replay, keeping your paper-trading record. "Start over" and switching source begin a new paper run.</p>
      )}

      {info && (info.kind === "replay" || info.kind === "replay_us") && (
        <div className="text-xs text-muted space-y-1">
          <div>Session {info.session_index} of {info.sessions_total} · {info.symbols} stocks · fundamentals loaded for {info.fundamentals_loaded}/{info.symbols}{info.finished && <b className="text-warn"> · replay finished</b>}</div>
          {info.skipped_symbols && Object.keys(info.skipped_symbols).length > 0 && (
            <div className="text-warn">Skipped: {Object.entries(info.skipped_symbols).map(([k, v]) => `${k} (${v})`).join(", ")}</div>
          )}
          {info.adjustments && Object.keys(info.adjustments).length > 0 && (
            <div>Data corrections: {Object.entries(info.adjustments).map(([k, v]) => `${k}: ${v}`).join("; ")}</div>
          )}
          <ul className="list-disc pl-5">{info.notes?.map((n) => <li key={n}>{n}</li>)}</ul>
        </div>
      )}
    </div>
  );
}
