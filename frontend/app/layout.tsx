import type { Metadata } from "next";
import "./globals.css";
import Shell from "@/components/Shell";
import AuthGate from "@/components/AuthGate";
import { ConfirmHost } from "@/components/ConfirmDialog";

export const metadata: Metadata = {
  title: "TradeGuard",
  description: "AI-assisted paper trading for NSE, built around risk management.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <AuthGate><Shell>{children}</Shell></AuthGate>
        <ConfirmHost />
      </body>
    </html>
  );
}
