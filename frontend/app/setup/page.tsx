"use client";
import { useEffect, useState } from "react";
import { api, money } from "@/lib/api";
import DataSource from "@/components/DataSource";
import DatabaseStatus from "@/components/DatabaseStatus";

type Cfg = {
  capital: number; max_daily_loss: number; max_loss_per_trade: number; daily_profit_target: number;
  capital_per_trade_pct: number; max_exposure_pct: number; max_trades_per_day: number;
  min_risk_reward: number; max_atr_pct: number; max_index_move_pct: number; mode: string; live_enabled: boolean;
};

const DEFAULTS: Cfg = {
  capital: 100000, max_daily_loss: 2000, max_loss_per_trade: 500, daily_profit_target: 1000,
  capital_per_trade_pct: 20, max_exposure_pct: 50, max_trades_per_day: 3,
  min_risk_reward: 1.5, max_atr_pct: 4, max_index_move_pct: 1.5, mode: "paper", live_enabled: false,
};

const FIELDS: { key: keyof Cfg; label: string; help: string; step?: number; unit?: string }[] = [
  { key: "capital", label: "How much money do you want to invest?", help: "Virtual money for paper trading. Later, only money you can afford to lose entirely.", unit: "₹" },
  { key: "max_daily_loss", label: "Maximum acceptable loss per day", help: "When today's losses reach this, trading stops until the next session.", unit: "₹" },
  { key: "max_loss_per_trade", label: "Maximum planned loss per trade", help: "Position size is calculated so hitting the stop-loss loses about this much (real losses can be larger on gaps).", unit: "₹" },
  { key: "daily_profit_target", label: "Daily profit target", help: "After reaching it, no new trades that day. A discipline tool, not a promise.", unit: "₹" },
  { key: "capital_per_trade_pct", label: "Max % of capital per trade", help: "Caps how much money goes into a single stock.", unit: "%" },
  { key: "max_exposure_pct", label: "Max % of capital in all open trades", help: "Keeps the rest in cash.", unit: "%" },
  { key: "max_trades_per_day", label: "Max trades per day", help: "More trades mean more charges and more mistakes.", step: 1 },
  { key: "min_risk_reward", label: "Minimum reward : risk", help: "Skip trades whose target isn't at least this many times the stop distance.", step: 0.1 },
  { key: "max_atr_pct", label: "Skip stocks with daily ATR above (%)", help: "Volatility filter.", step: 0.1, unit: "%" },
  { key: "max_index_move_pct", label: "Pause if the index moves more than (%)", help: "Market-wide volatility protection: NIFTY 50 for Indian stocks, S&P 500 for US stocks.", step: 0.1, unit: "%" },
];

export default function Setup() {
  const [cfg, setCfg] = useState<Cfg>(DEFAULTS);
  const [notes, setNotes] = useState<string[]>([]);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => { api<Cfg | null>("/api/config").then((c) => c && setCfg(c)).catch(() => {}); }, []);

  async function suggest() {
    const s = await api<any>(`/api/config/suggest?capital=${cfg.capital}`);
    setNotes(s.notes);
    setCfg((c) => ({ ...c, ...Object.fromEntries(Object.entries(s).filter(([k]) => k !== "notes")) }));
  }

  async function save() {
    setMsg(null);
    try {
      await api("/api/config", { method: "PUT", body: JSON.stringify({ ...cfg, mode: "paper", live_enabled: false }) });
      setMsg({ ok: true, text: "Saved. The engine now uses these limits for paper trading." });
    } catch (e: any) { setMsg({ ok: false, text: e.message }); }
  }

  const riskPct = cfg.capital ? (cfg.max_loss_per_trade / cfg.capital) * 100 : 0;
  const dayPct = cfg.capital ? (cfg.max_daily_loss / cfg.capital) * 100 : 0;

  return (
    <div className="space-y-4 max-w-4xl">
      <h1 className="text-xl font-semibold">Investment setup & risk limits</h1>
      <div className="card text-sm text-muted">
        This app never deposits, withdraws or transfers money. These limits are enforced by the risk manager on every order.
      </div>

      <div className="grid md:grid-cols-2 gap-3">
        {FIELDS.map((f) => (
          <label key={f.key} className="card block space-y-1">
            <span className="text-sm font-medium">{f.label}</span>
            <div className="flex items-center gap-2">
              {f.unit === "₹" && <span className="text-muted">₹</span>}
              <input type="number" className="input num" step={f.step ?? "any"} min={0}
                value={cfg[f.key] as number} onChange={(e) => setCfg({ ...cfg, [f.key]: Number(e.target.value) })} />
              {f.unit === "%" && <span className="text-muted">%</span>}
            </div>
            <span className="text-xs text-muted">{f.help}</span>
          </label>
        ))}
      </div>

      <div className="card text-sm space-y-1">
        <div>Per-trade risk: <b className="num">{riskPct.toFixed(2)}%</b> of capital {riskPct > 1 && <span className="text-warn">— above the 1% most beginners are advised to stay under</span>}</div>
        <div>Daily loss limit: <b className="num">{dayPct.toFixed(2)}%</b> of capital {dayPct > 3 && <span className="text-warn">— high for a beginner</span>}</div>
        <div>Worst planned day: {cfg.max_trades_per_day} trades × {money(cfg.max_loss_per_trade)}, capped at {money(cfg.max_daily_loss)}.</div>
      </div>

      <div className="card space-y-2">
        <div className="text-sm font-medium">Trading mode</div>
        <div className="grid sm:grid-cols-3 gap-2 text-sm">
          <div className="rounded-lg border border-brand p-3"><b>Paper trading</b><div className="text-xs text-muted">Virtual money, simulated orders. Active.</div></div>
          <div className="rounded-lg border border-line p-3 opacity-60"><b>Manual approval (live)</b><div className="text-xs text-muted">Locked: needs broker connection + paper-trading record.</div></div>
          <div className="rounded-lg border border-line p-3 opacity-60"><b>Automated (live)</b><div className="text-xs text-muted">Locked. Off by default; needs explicit activation later.</div></div>
        </div>
      </div>

      <DataSource />

      <DatabaseStatus />

      {notes.length > 0 && (
        <div className="card text-sm"><div className="label mb-1">Beginner suggestions</div>
          <ul className="list-disc pl-5 space-y-0.5">{notes.map((n) => <li key={n}>{n}</li>)}</ul></div>
      )}

      <div className="flex flex-wrap gap-2 items-center">
        <button className="btn-ghost" onClick={suggest}>Suggest conservative limits for this amount</button>
        <button className="btn-primary" onClick={save}>Save settings</button>
        {msg && <span className={`text-sm ${msg.ok ? "text-gain" : "text-loss"}`}>{msg.text}</span>}
      </div>
    </div>
  );
}
