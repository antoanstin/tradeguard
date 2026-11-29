/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // Small self-contained server for Railway (node server.js)
  output: "standalone",
  // Lets a production test build go to a separate folder without disturbing `npm run dev`
  distDir: process.env.NEXT_DIST_DIR || ".next",
};
export default nextConfig;
