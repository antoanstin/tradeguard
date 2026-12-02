"use client";
import { confirmDialog } from "@/components/ConfirmDialog";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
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
    if (!(await confirmDialog({ title: "Stop all trading?", tone: "danger", confirmLabel: "Stop all trading",
      body: "This cancels pending proposals, closes every open position at market, and blocks new trades until you reset it." }))) return;
    setBusy(true);
    try { await post("/api/kill-switch"); await refresh(); } finally { setBusy(false); }
  }

  // Close the mobile drawer on navigation and lock page scroll while it is open.
  useEffect(() => { setOpen(false); }, [path]);
  useEffect(() => {
    document.body.style.overflow = open ? "hidden" : "";
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    window.addEventListener("keydown", onKey);
    return () => { document.body.style.overflow = ""; window.removeEventListener("keydown", onKey); };
  }, [open]);

  return (
    <div className="min-h-screen md:flex">
      {/* Mobile backdrop */}
      <div onClick={() => setOpen(false)} aria-hidden
        className={`fixed inset-0 z-40 bg-black/60 md:hidden transition-opacity ${open ? "opacity-100" : "opacity-0 pointer-events-none"}`} />

      {/* Sidebar: off-canvas drawer on mobile, fixed-height sticky column on desktop */}
      <aside className={`fixed inset-y-0 left-0 z-50 w-64 max-w-[80vw] bg-panel border-r border-line flex flex-col overflow-y-auto
          transition-transform duration-200 ${open ? "translate-x-0" : "-translate-x-full"}
          md:translate-x-0 md:sticky md:top-0 md:z-auto md:h-screen md:w-56 md:max-w-none md:shrink-0 md:transition-none`}>
        <div className="p-4 flex items-start justify-between">
          <div>
            <div className="font-semibold text-lg tracking-tight">TradeGuard</div>
            <div className="text-xs text-muted">Capital protection first</div>
          </div>
          <div className="md:hidden"><button className="btn-ghost px-2 py-1" onClick={() => setOpen(false)} aria-label="Close menu">✕</button></div>
        </div>
        <nav className="p-2 space-y-1">
          {NAV.map((n) => (
            <Link key={n.href} href={n.href} onClick={() => setOpen(false)}
              className={`block rounded-lg px-3 py-2.5 md:py-2 text-sm ${path === n.href ? "bg-panel2 text-white" : "text-muted hover:text-white hover:bg-panel2/60"}`}>
              {n.label}
            </Link>
          ))}
        </nav>
        <div className="mt-auto p-2 md:hidden">
          <button className="btn-ghost w-full text-sm" onClick={() => signOut()}>Log out</button>
        </div>
      </aside>

      <div className="flex-1 min-w-0">
        <header className="sticky top-0 z-30 bg-bg/95 backdrop-blur border-b border-line">
          {/* Mobile: menu, brand and actions on row 1; status badges scroll horizontally on row 2.
              Desktop: everything on one wrapping row. */}
          <div className="flex flex-wrap items-center gap-2 px-3 md:px-4 py-2">
            <div className="md:hidden"><button className="btn-ghost px-2.5" onClick={() => setOpen(true)} aria-label="Open menu" aria-expanded={open}>☰</button></div>
            <span className="md:hidden font-semibold truncate">TradeGuard</span>
            <div className="order-last md:order-none w-full md:w-auto md:flex-1 md:min-w-0 flex items-center gap-2 overflow-x-auto md:overflow-visible md:flex-wrap whitespace-nowrap [scrollbar-width:none]">
              <Badges s={s} />
            </div>
            <div className="ml-auto flex items-center gap-2 shrink-0">
              {s?.kill_switch ? (
                <button className="btn-ghost text-warn text-xs md:text-sm" onClick={async () => {
                  if (await confirmDialog({ title: "Reset the emergency stop?", tone: "warn", confirmLabel: "Allow trading", body: "Trading, including the autopilot, can start again." })) { await post("/api/kill-switch/reset"); refresh(); }
                }}><span className="md:hidden">Reset stop</span><span className="hidden md:inline">Reset emergency stop</span></button>
              ) : null}
              <button className="btn-danger font-bold tracking-wide text-xs md:text-sm whitespace-nowrap" onClick={stopAll} disabled={busy || s?.kill_switch}>
                ■ <span className="md:hidden">STOP ALL</span><span className="hidden md:inline">STOP ALL TRADING</span>
              </button>
              <div className="hidden md:block"><button className="btn-ghost text-xs" onClick={() => signOut()} title="Log out">Log out</button></div>
            </div>
          </div>
          {error && (error.startsWith("Starting up")
            ? <div className="bg-warn/15 text-warn text-sm px-4 py-2">{error}</div>
            : <div className="bg-loss/15 text-loss text-sm px-4 py-2">Backend unreachable ({error}). Locally, start it with <code>uvicorn app.main:app --port 8000</code>; when hosted, check the backend service. No trading happens without data.</div>)}
          {s?.kill_switch && <div className="bg-loss/15 text-loss text-sm px-4 py-2 font-medium">Emergency stop is active. All positions were closed and no new trades will be placed.</div>}
          {s?.suspended && !s.kill_switch && <div className="bg-warn/15 text-warn text-sm px-4 py-2">{s.status_message}</div>}
        </header>
        <main className="p-3 md:p-4 max-w-7xl mx-auto">{children}</main>
        <footer className="px-4 pb-6 max-w-7xl mx-auto text-xs text-muted">
          Educational tool, not investment advice. Trading involves risk of loss; a stop-loss does not guarantee your maximum loss. Live trading is disabled.
        </footer>
      </div>
    </div>
  );
}

function Badges({ s }: { s: Summary | null | undefined }) {
  return (
    <>
      {s?.live?.enabled
        ? <Link href="/live" className="shrink-0 rounded-full bg-loss text-white text-xs font-bold px-2.5 py-1">LIVE · real money</Link>
        : <span className="shrink-0 rounded-full bg-brand/15 text-brand text-xs font-semibold px-2.5 py-1">PAPER · virtual money</span>}
      <span className="shrink-0"><DatabaseBadge /></span>
      {s && (
        <Link href="/setup#data" className={`shrink-0 rounded-full text-xs font-semibold px-2.5 py-1 ${s.market.is_real ? "bg-gain/15 text-gain" : "bg-warn/15 text-warn"}`}
          title={s.market.is_live ? "Today's real NSE prices from Yahoo Finance (paper trading only)" : s.market.is_real ? `Real historical ${s.market.market === "US" ? "US" : "NSE"} prices replayed bar by bar (not live)` : "Prices are simulated. Not real market data."}>
          {s.market.label}
        </Link>
      )}
      {s && (
        <span className="shrink-0 text-xs text-muted">
          {shortIndex(s.market.index_name ?? "NIFTY 50")} <span className="num text-slate-200">{s.market.nifty.toFixed(2)}</span>{" "}
          <span className={`num ${tone(s.market.nifty_change_pct)}`}>{pct(s.market.nifty_change_pct)}</span>
          {s.market.banknifty && <>{" · "}{shortIndex(s.market.index2_name ?? "NIFTY BANK")} <span className="num text-slate-200">{s.market.banknifty.ltp.toFixed(2)}</span>{" "}
            <span className={`num ${tone(s.market.banknifty.change_pct)}`}>{pct(s.market.banknifty.change_pct)}</span></>}
          {s.market.fx_rate ? <>{" · "}$1 = ₹<span className="num text-slate-200">{s.market.fx_rate.toFixed(2)}</span></> : null}
          {" · "}{new Date(s.market.sim_time).toLocaleString("en-IN", { timeZone: s.market.tz ?? "Asia/Kolkata", dateStyle: "medium", timeStyle: "short" })} {s.market.tz_label ?? "IST"} {s.market.is_live ? "(live)" : s.market.is_real ? "(replay)" : "(sim)"}
        </span>
      )}
    </>
  );
}

/** Header-sized index names: "NIFTY 50" -> "NIFTY", "NIFTY BANK" -> "BANK NIFTY"; others unchanged. */
function shortIndex(name: string) {
  return name === "NIFTY 50" ? "NIFTY" : name === "NIFTY BANK" ? "BANK NIFTY" : name;
}
