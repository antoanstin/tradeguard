"use client";
import { useEffect, useRef, useState } from "react";

/** In-app replacement for the browser's confirm() popup.
 *  Usage:  if (!(await confirmDialog({ title: "Close position?", confirmLabel: "Close" }))) return;
 *  <ConfirmHost /> is mounted once in the root layout. */
export type ConfirmOptions = {
  title: string;
  body?: React.ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: "danger" | "primary" | "warn";
};

type Pending = ConfirmOptions & { resolve: (ok: boolean) => void };
let show: ((p: Pending) => void) | null = null;

export function confirmDialog(opts: ConfirmOptions): Promise<boolean> {
  return new Promise((resolve) => {
    if (!show) return resolve(window.confirm([opts.title, typeof opts.body === "string" ? opts.body : ""].filter(Boolean).join("\n\n")));
    show({ ...opts, resolve });
  });
}

const TONE = {
  danger: { btn: "btn-danger", icon: "■", ring: "bg-loss/15 text-loss" },
  warn: { btn: "btn bg-warn text-black hover:bg-amber-400", icon: "!", ring: "bg-warn/15 text-warn" },
  primary: { btn: "btn-primary", icon: "?", ring: "bg-brand/15 text-brand" },
};

export function ConfirmHost() {
  const [p, setP] = useState<Pending | null>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const confirmRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    show = (next) => setP((cur) => { cur?.resolve(false); return next; });
    return () => { show = null; };
  }, []);

  function close(ok: boolean) {
    p?.resolve(ok);
    setP(null);
  }

  useEffect(() => {
    if (!p) return;
    const prevFocus = document.activeElement as HTMLElement | null;
    // Risky actions start on Cancel so a stray Enter never fires them.
    (p.tone === "primary" ? confirmRef : cancelRef).current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.preventDefault(); close(false); }
      if (e.key === "Tab") { // keep focus inside the dialog
        const a = cancelRef.current, b = confirmRef.current;
        if (!a || !b) return;
        e.preventDefault();
        (document.activeElement === a ? b : a).focus();
      }
    };
    window.addEventListener("keydown", onKey);
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => { window.removeEventListener("keydown", onKey); document.body.style.overflow = overflow; prevFocus?.focus?.(); };
  }, [p]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!p) return null;
  const t = TONE[p.tone ?? "primary"];
  return (
    <div className="fixed inset-0 z-[100] flex items-end sm:items-center justify-center p-3 sm:p-6">
      <div className="absolute inset-0 bg-black/70 backdrop-blur-sm animate-[fadeIn_120ms_ease-out]" onClick={() => close(false)} aria-hidden />
      <div role="alertdialog" aria-modal="true" aria-labelledby="confirm-title" aria-describedby="confirm-body"
        className="relative w-full max-w-md rounded-2xl border border-line bg-panel shadow-2xl shadow-black/60 animate-[popIn_140ms_ease-out]">
        <div className="flex gap-3 p-5">
          <div className={`shrink-0 h-9 w-9 rounded-full grid place-items-center text-sm font-bold ${t.ring}`} aria-hidden>{t.icon}</div>
          <div className="min-w-0 space-y-2">
            <h2 id="confirm-title" className="text-base font-semibold text-white">{p.title}</h2>
            {p.body && <div id="confirm-body" className="text-sm text-muted whitespace-pre-line leading-relaxed">{p.body}</div>}
          </div>
        </div>
        <div className="flex justify-end gap-2 border-t border-line px-5 py-3">
          <button ref={cancelRef} className="btn-ghost" onClick={() => close(false)}>{p.cancelLabel ?? "Cancel"}</button>
          <button ref={confirmRef} className={t.btn} onClick={() => close(true)}>{p.confirmLabel ?? "OK"}</button>
        </div>
      </div>
    </div>
  );
}
