import { ImageResponse } from "next/og";

// Home-screen icon (iPhone "Add to Home Screen"): same design as app/icon.svg, rendered as a PNG.
export const size = { width: 180, height: 180 };
export const contentType = "image/png";

export default function AppleIcon() {
  return new ImageResponse(
    (
      <div style={{ width: "100%", height: "100%", display: "flex", background: "#0b0f17" }}>
        <svg width="180" height="180" viewBox="0 0 64 64" xmlns="http://www.w3.org/2000/svg">
          <path d="M32 8 L52 15 V31 C52 44 43.5 52.5 32 57 C20.5 52.5 12 44 12 31 V15 Z" fill="#4f8cff" />
          <path d="M32 13.5 L47 18.8 V31 C47 41.2 40.6 47.9 32 51.6 C23.4 47.9 17 41.2 17 31 V18.8 Z" fill="#111827" />
          <polyline points="20.5,39 28,31.5 33,36 43.5,24.5" fill="none" stroke="#16c784" strokeWidth="4.5"
            strokeLinecap="round" strokeLinejoin="round" />
          <polyline points="37.5,24.5 43.5,24.5 43.5,30.5" fill="none" stroke="#16c784" strokeWidth="4.5"
            strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </div>
    ),
    size,
  );
}
