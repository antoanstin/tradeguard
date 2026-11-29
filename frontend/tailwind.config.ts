import type { Config } from "tailwindcss";
export default {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        bg: "#0b0f17", panel: "#111827", panel2: "#162032", line: "#1f2a3d",
        muted: "#8b98ad", gain: "#16c784", loss: "#ea3943", warn: "#f5a524", brand: "#4f8cff",
      },
      fontFamily: { sans: ["Inter", "system-ui", "sans-serif"], mono: ["JetBrains Mono", "ui-monospace", "monospace"] },
    },
  },
  plugins: [],
} satisfies Config;
