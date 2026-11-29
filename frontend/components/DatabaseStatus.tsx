"use client";
import { useState } from "react";
import { post, usePoll } from "@/lib/api";

export type StoreStatus = {
  configured: boolean; connected: boolean; error?: string; url?: string; pending?: number; written?: number;
  failed?: number; last_error?: string | null; last_ok_at?: number | null; run_id?: string | null;
  report: { ping?: { ok: boolean; error?: string }; restored?: any; restore_error?: string; candles?: { pushed: number };
            research?: { backtests: number; models: number }; sync_running?: boolean; sync_error?: string };
};

export function useStoreStatus() {
  return usePoll<StoreStatus>("/api/storage/status", 5000);
}

export function DatabaseBadge() {
  const { data: s } = useStoreStatus();
  if (!s) return null;
  const ok = s.connected && !(s.failed && s.failed > 0);
  return (
    <a href="/setup#database" title={s.connected ? "Saving to Supabase" : s.error || "Not connected"}
      className={`rounded-full text-xs font-semibold px-2.5 py-1 ${ok ? "bg-gain/15 text-gain" : s.connected ? "bg-warn/15 text-warn" : "bg-panel2 text-muted"}`}>
      {s.connected ? (ok ? "DB · saved" : "DB · write errors") : "DB · local only"}
    </a>
  );
}

export default function DatabaseStatus() {
  const { data: s, refresh } = useStoreStatus();
  const [msg, setMsg] = useState<string | null>(null);
  if (!s) return null;
  const r = s.report || {};
  return (
    <div id="database" className="card space-y-2 scroll-mt-20">
      <div className="flex flex-wrap items-center gap-2">
        <div className="text-sm font-medium">Database (Supabase)</div>
        <span className={`text-xs font-semibold rounded-full px-2 py-0.5 ${s.connected ? "bg-gain/15 text-gain" : "bg-panel2 text-muted"}`}>
          {s.connected ? "Connected" : "Not connected · saving locally only"}
        </span>
      </div>

      {!s.connected && (
        <div className="text-sm space-y-2">
          {s.configured && r.ping && !r.ping.ok && <div className="text-loss">Connection failed: {r.ping.error}</div>}
          {!s.configured && <div className="text-muted">{s.error}</div>}
          <ol className="list-decimal pl-5 text-muted space-y-1">
            <li>In Supabase, open <b className="text-slate-200">Project Settings → API Keys</b> and copy a <b className="text-slate-200">Secret key</b> (it starts with <code>sb_secret_</code>). Don't use the publishable key.</li>
            <li>Paste it after <code>SUPABASE_SECRET_KEY=</code> in <code>backend/.env</code>. Don't paste it into chat or into the frontend.</li>
            <li>Restart the backend.</li>
          </ol>
        </div>
      )}

      {s.connected && (
        <div className="text-sm space-y-1">
          <div className="text-muted">Saving: settings, paper runs, orders, trades, daily P&L, audit log (append-only), backtests, AI models and the price-data archive.</div>
          <div>Writes: <b className="num">{s.written}</b> ok · <span className={s.failed ? "text-loss" : ""}><b className="num">{s.failed}</b> failed</span> · <b className="num">{s.pending}</b> waiting</div>
          {s.last_error && <div className="text-xs text-loss">Last error: {s.last_error}</div>}
          {r.restored && (
            <div className="text-xs text-muted">
              On startup: {r.restored.config ? "settings restored" : "no saved settings"}
              {r.restored.run && <> · paper run {r.restored.run} with {r.restored.trades} trades over {r.restored.days} days</>}
              {r.restored.resumed_from && <> · replay resumed at {r.restored.resumed_from}</>}
              {r.restored.replay_error && <span className="text-warn"> · {r.restored.replay_error}</span>}
            </div>
          )}
          {r.restore_error && <div className="text-xs text-loss">Restore failed: {r.restore_error}</div>}
          <div className="text-xs text-muted">
            Price archive: {r.sync_running ? "syncing…" : r.candles ? `${r.candles.pushed.toLocaleString("en-IN")} new candles uploaded in the last sync` : "not synced yet"}
            {r.research && <> · pulled {r.research.backtests} backtests, {r.research.models} models from the cloud</>}
            {r.sync_error && <span className="text-loss"> · {r.sync_error}</span>}
          </div>
          <button className="btn-ghost" disabled={r.sync_running} onClick={async () => {
            try { await post("/api/storage/sync"); setMsg("Sync started"); refresh(); } catch (e: any) { setMsg(e.message); }
          }}>Sync price archive now</button>
          {msg && <span className="text-xs text-muted ml-2">{msg}</span>}
        </div>
      )}
    </div>
  );
}
