"use client";
import { useEffect, useState } from "react";
import type { Session } from "@supabase/supabase-js";
import { API } from "@/lib/api";
import { authConfigured, supabase } from "@/lib/supabase";

type Status = { configured: boolean; setup_available: boolean; min_password: number };

export default function AuthGate({ children }: { children: React.ReactNode }) {
  const [session, setSession] = useState<Session | null | undefined>(undefined);

  useEffect(() => {
    if (!authConfigured) { setSession(null); return; }
    const sb = supabase();
    sb.auth.getSession().then(({ data }) => setSession(data.session));
    const { data: sub } = sb.auth.onAuthStateChange((_e, s) => setSession(s));
    const onExpired = () => sb.auth.signOut();
    window.addEventListener("tg-auth-required", onExpired);
    return () => { sub.subscription.unsubscribe(); window.removeEventListener("tg-auth-required", onExpired); };
  }, []);

  if (session === undefined) return <div className="min-h-screen grid place-items-center text-muted text-sm">Loading…</div>;
  if (!session) return <Login />;
  return <>{children}</>;
}

function Login() {
  const [status, setStatus] = useState<Status | null>(null);
  const [mode, setMode] = useState<"login" | "setup">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    fetch(`${API}/api/auth/status`).then((r) => r.json()).then(setStatus).catch(() => setStatus(null));
  }, []);

  async function login(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setMsg(null);
    const { error } = await supabase().auth.signInWithPassword({ email: email.trim(), password });
    if (error) setMsg({ ok: false, text: error.message === "Invalid login credentials" ? "Wrong email or password." : error.message });
    setBusy(false);
  }

  async function setup(e: React.FormEvent) {
    e.preventDefault();
    if (password !== confirm) { setMsg({ ok: false, text: "The two passwords don't match." }); return; }
    setBusy(true); setMsg(null);
    try {
      const r = await fetch(`${API}/api/auth/setup`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: email.trim(), password }) });
      const j = await r.json();
      if (!r.ok) throw new Error(j.detail || "Setup failed");
      const { error } = await supabase().auth.signInWithPassword({ email: email.trim(), password });
      if (error) throw new Error(error.message);
    } catch (err: any) { setMsg({ ok: false, text: err.message }); }
    setBusy(false);
  }

  const notReady = !authConfigured || (status && !status.configured);
  return (
    <div className="min-h-screen grid place-items-center px-4">
      <div className="card w-full max-w-sm space-y-4">
        <div>
          <div className="text-lg font-semibold">TradeGuard</div>
          <div className="text-xs text-muted">{mode === "login" ? "Log in to continue" : "First-time setup: create your login"}</div>
        </div>
        {notReady ? (
          <div className="text-sm text-warn space-y-1">
            <p>Login isn't configured yet.</p>
            <p className="text-muted">{!authConfigured ? "Add NEXT_PUBLIC_SUPABASE_URL and NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY to frontend/.env.local and restart the frontend."
              : "Add ALLOWED_EMAILS to backend/.env and restart the backend."}</p>
          </div>
        ) : (
          <form className="space-y-3" onSubmit={mode === "login" ? login : setup}>
            <label className="block text-xs text-muted space-y-1"><span>Email</span>
              <input className="input" type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} /></label>
            <label className="block text-xs text-muted space-y-1"><span>Password</span>
              <input className="input" type="password" autoComplete={mode === "login" ? "current-password" : "new-password"} required
                minLength={mode === "setup" ? status?.min_password ?? 10 : undefined} value={password} onChange={(e) => setPassword(e.target.value)} /></label>
            {mode === "setup" && (
              <label className="block text-xs text-muted space-y-1"><span>Repeat password</span>
                <input className="input" type="password" autoComplete="new-password" required value={confirm} onChange={(e) => setConfirm(e.target.value)} /></label>
            )}
            {msg && <div className={`text-sm ${msg.ok ? "text-gain" : "text-loss"}`}>{msg.text}</div>}
            <button className="btn-primary w-full" disabled={busy}>{mode === "login" ? "Log in" : "Create login"}</button>
            {mode === "setup" && <p className="text-xs text-muted">At least {status?.min_password ?? 10} characters. Use a password you don't use anywhere else; it is sent only to Supabase Auth.</p>}
          </form>
        )}
        {!notReady && status?.setup_available && (
          <button className="text-xs text-muted underline" onClick={() => { setMode(mode === "login" ? "setup" : "login"); setMsg(null); }}>
            {mode === "login" ? "First time? Create your login" : "Already set up? Log in"}
          </button>
        )}
      </div>
    </div>
  );
}

export async function signOut() {
  await supabase().auth.signOut();
}
