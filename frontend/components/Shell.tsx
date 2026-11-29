"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";
import { post, usePoll, type Summary, pct, tone } from "@/lib/api";
import { DatabaseBadge } from "@/components/DatabaseStatus";
import { signOut } from "@/components/AuthGate";

const NAV = [
  { href: "/", label: "Dashboard" },
  { href: "/explorer", label: "Stock Explorer" },
  { href: "/trading", label: "Trading" },
  { href: "/analytics", label: "Analytics" },
  { href: "/backtest", label: "Backtest" },
  { href: "/models", label: "AI Models" },
  { href: "/broker", label: "Broker" },
  { href: "/live", label: "Live trading" },
  { href: "/setup", label: "Setup & Risk" },
  { href: "/learn", label: "Learn the basics" },
];

export default function Shell({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  const { data: s, error, refresh } = usePoll<Summary>("/api/summary", 2000);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);

  async function stopAll() {
    if (!confirm("STOP ALL TRADING?\n\nThis cancels pending proposals, closes every open position at market, and blocks new trades until you reset it.")) return;
    setBusy(true);
    try { await post("/api/kill-switch"); await refresh(); } finally { setBusy(false); }
  }

  return (
    <div className="min-h-screen md:flex">
      <aside className={`md:w-56 md:min-h-screen bg-panel border-b md:border-b-0 md:border-r border-line md:block ${open ? "block" : "hidden"} md:sticky md:top-0`}>
        <div className="p-4 hidden md:block">
          <div className="font-semibold text-lg tracking-tight">TradeGuard</div>
          <div className="text-xs text-muted">Capital protection first</div>
        </div>
        <nav className="p-2 space-y-1">
          {NAV.map((n) => (
            <Link key={n.href} href={n.href} onClick={() => setOpen(false)}
              className={`block rounded-lg px-3 py-2 text-sm ${path === n.href ? "bg-panel2 text-white" : "text-muted hover:text-white hover:bg-panel2/60"}`}>
              {n.label}
            </Link>
          ))}
        </nav>
      </aside>

      <div className="flex-1 min-w-0">
        <header className="sticky top-0 z-20 bg-bg/95 backdrop-blur border-b border-line">
          <div className="flex flex-wrap items-center gap-2 px-4 py-2">
            <button className="md:hidden btn-ghost" onClick={() => setOpen(!open)} aria-label="Menu">☰</button>
            <span className="md:hidden font-semibold">TradeGuard</span>
            {s?.live?.enabled
              ? <Link href="/live" className="rounded-full bg-loss text-white text-xs font-bold px-2.5 py-1">LIVE · real money</Link>
              : <span className="rounded-full bg-brand/15 text-brand text-xs font-semibold px-2.5 py-1">PAPER · virtual money</span>}
            <DatabaseBadge />
            {s && (
              <Link href="/setup#data" className={`rounded-full text-xs font-semibold px-2.5 py-1 ${s.market.is_real ? "bg-gain/15 text-gain" : "bg-warn/15 text-warn"}`}
                title={s.market.is_real ? "Real historical NSE prices replayed bar by bar (not live)" : "Prices are simulated. Not real market data."}>
                {s.market.label}
              </Link>
            )}
            {s && (
              <span className="text-xs text-muted hidden sm:inline">
                NIFTY <span className="num text-slate-200">{s.market.nifty.toFixed(2)}</span>{" "}
                <span className={`num ${tone(s.market.nifty_change_pct)}`}>{pct(s.market.nifty_change_pct)}</span>
                {s.market.banknifty && <>{" · "}BANK NIFTY <span className="num text-slate-200">{s.market.banknifty.ltp.toFixed(2)}</span>{" "}
                  <span className={`num ${tone(s.market.banknifty.change_pct)}`}>{pct(s.market.banknifty.change_pct)}</span></>}
                {" · "}{new Date(s.market.sim_time).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short" })} IST {s.market.is_real ? "(replay)" : "(sim)"}
              </span>
            )}
            <div className="ml-auto flex items-center gap-2">
              {s?.kill_switch ? (
                <button className="btn-ghost text-warn" onClick={async () => {
                  if (confirm("Reset the emergency stop and allow trading again?")) { await post("/api/kill-switch/reset"); refresh(); }
                }}>Reset emergency stop</button>
              ) : null}
              <button className="btn-danger font-bold tracking-wide" onClick={stopAll} disabled={busy || s?.kill_switch}>
                ■ STOP ALL TRADING
              </button>
              <button className="btn-ghost text-xs" onClick={() => signOut()} title="Log out">Log out</button>
            </div>
          </div>
          {error && <div className="bg-loss/15 text-loss text-sm px-4 py-2">Backend unreachable ({error}). Start it with <code>uvicorn app.main:app --port 8000</code>. No trading happens without data.</div>}
          {s?.kill_switch && <div className="bg-loss/15 text-loss text-sm px-4 py-2 font-medium">Emergency stop is active. All positions were closed and no new trades will be placed.</div>}
          {s?.suspended && !s.kill_switch && <div className="bg-warn/15 text-warn text-sm px-4 py-2">{s.status_message}</div>}
        </header>
        <main className="p-4 max-w-7xl mx-auto">{children}</main>
        <footer className="px-4 pb-6 max-w-7xl mx-auto text-xs text-muted">
          Educational tool, not investment advice. Trading involves risk of loss; a stop-loss does not guarantee your maximum loss. Live trading is disabled.
        </footer>
      </div>
    </div>
  );
}
