"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { accessToken } from "@/lib/supabase";

export const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export async function api<T = any>(path: string, init?: RequestInit): Promise<T> {
  const token = await accessToken();
  // Reads give up after 20 s so a hung backend shows an error instead of "Loading…" forever.
  // Writes (switching data, training) can legitimately take longer, so they have no timeout.
  const isRead = !init?.method || init.method === "GET";
  let r: Response;
  try {
    r = await fetch(`${API}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}), ...(init?.headers || {}) },
      cache: "no-store",
      signal: init?.signal ?? (isRead && typeof AbortSignal.timeout === "function" ? AbortSignal.timeout(20000) : undefined),
    });
  } catch (e: any) {
    throw new Error(e?.name === "TimeoutError" ? "the server is not responding" : "cannot reach the server");
  }
  if (r.status === 401 && typeof window !== "undefined") window.dispatchEvent(new Event("tg-auth-required"));
  if (!r.ok) {
    let msg = r.statusText;
    try {
      const j = await r.json();
      msg = typeof j.detail === "string" ? j.detail : (j.detail?.[0]?.msg ?? JSON.stringify(j.detail));
    } catch {}
    throw new Error(msg);
  }
  return r.json();
}

export const post = <T = any>(path: string, body?: unknown) =>
  api<T>(path, { method: "POST", body: body ? JSON.stringify(body) : undefined });

/** Poll an endpoint. Returns data, error and a manual refresh. */
export function usePoll<T>(path: string | null, ms = 3000) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(true);
  const load = useCallback(async () => {
    if (!path) return;
    try {
      const d = await api<T>(path);
      if (alive.current) { setData(d); setError(null); }
    } catch (e: any) {
      if (alive.current) setError(e.message || "Backend unreachable");
    }
  }, [path]);
  useEffect(() => {
    alive.current = true;
    load();
    const t = setInterval(load, ms);
    return () => { alive.current = false; clearInterval(t); };
  }, [load, ms]);
  return { data, error, refresh: load };
}

const inr = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2, minimumFractionDigits: 2 });
export const money = (v: number | null | undefined) => (v == null ? "—" : `₹${inr.format(v)}`);
export const signed = (v: number | null | undefined) =>
  v == null ? "—" : `${v > 0 ? "+" : v < 0 ? "−" : ""}₹${inr.format(Math.abs(v))}`;
/** Share quantity: whole shares as-is ("12"), fractional US shares to 4 places ("0.6214"). */
export const qty = (q: number | null | undefined) =>
  q == null ? "—" : Number.isInteger(q) ? String(q) : q.toFixed(4).replace(/0+$/, "").replace(/\.$/, "");

export const pct = (v: number | null | undefined) => (v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(2)}%`);
export const tone = (v: number | null | undefined) => (v == null || v === 0 ? "text-slate-300" : v > 0 ? "text-gain" : "text-loss");

export type Summary = {
  configured: boolean; mode: string; live_enabled: boolean; auto_execute_paper: boolean;
  total_investment: number; available_balance: number; portfolio_value: number;
  today_pnl: number; today_realized: number; realized_pnl: number; unrealized_pnl: number;
  active_positions: number; completed_trades: number; win_rate: number | null; total_charges: number;
  trades_today: number; max_trades_per_day: number | null; loss_budget_left: number | null;
  suspended: boolean; kill_switch: boolean; status_message: string;
  signal_source: { type: "rule" | "ml"; name: string; model_id?: string; validated?: boolean };
  live: { enabled: boolean; alerts?: { at: string; level: string; text: string }[]; reconcile_ok?: boolean };
  market: { sim_time: string; session_date: string; bar: number; nifty: number; nifty_change_pct: number;
            banknifty: { ltp: number; change_pct: number } | null; label: string; kind: "demo" | "replay" | "replay_us" | "live_yahoo";
            market?: "NSE" | "US"; index_name?: string; index2_name?: string; tz?: string; tz_label?: string; fx_rate?: number | null;
            is_real: boolean; finished: boolean; ok: boolean; reason: string; source: string; is_live: boolean };
  paper_gate: { passed: boolean; checks: Record<string, boolean>; days: number; trades: number; net_pnl: number; max_drawdown: number };
};

export type Signal = {
  id: string; symbol: string; side: "BUY" | "SELL"; entry: number; stop_loss: number; target: number;
  quantity: number; risk_amount: number; reward_amount: number; risk_reward: number; est_charges: number;
  net_reward_after_charges: number; confidence: string; reasons: string[]; status: string;
  block_reason: string | null; created_at: string; strategy?: string | null; probability?: number | null;
  expected_return_pct?: number | null; downside_pct?: number | null; range_low?: number | null; range_high?: number | null;
  model_id?: string | null;
};

export type Position = {
  id: string; symbol: string; side: "BUY" | "SELL"; quantity: number; avg_price: number; stop_loss: number;
  target: number; ltp: number; unrealized_pnl: number; opened_at: string; strategy: string;
};

export type Trade = {
  id: string; symbol: string; side: string; quantity: number; entry_price: number; exit_price: number;
  gross_pnl: number; charges: Record<string, number>; net_pnl: number; exit_reason: string; strategy: string;
  opened_at: string; closed_at: string;
};

export type Order = {
  id: string; symbol: string; side: string; quantity: number; order_type: string; status: string;
  filled_qty: number; avg_fill_price: number | null; message: string | null; created_at: string; mode: string;
};

export type Candle = { time: number; open: number; high: number; low: number; close: number; volume: number };
