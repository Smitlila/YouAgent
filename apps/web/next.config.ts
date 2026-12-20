import path from "node:path";
import type { NextConfig } from "next";

const isDev = process.env.NODE_ENV !== "production";

/**
 * Content Security Policy. Everything is same-origin: the API is reached through this app's
 * own `/api/v1` proxy (DECISIONS D-012, D-050). Next.js and next-themes inject small inline
 * scripts, so `script-src` needs 'unsafe-inline'; the dev server also needs 'unsafe-eval'.
 */
const csp = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${isDev ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self'",
  "connect-src 'self'",
  "media-src 'self' blob:",
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  "frame-ancestors 'none'",
].join("; ");

const securityHeaders = [
  { key: "Content-Security-Policy", value: csp },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Referrer-Policy", value: "no-referrer" },
  { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
];

const config: NextConfig = {
  output: "standalone",
  // npm workspaces: trace files from the repository root so the standalone server includes
  // the hoisted node_modules and packages/contracts.
  outputFileTracingRoot: path.join(import.meta.dirname, "../.."),
  transpilePackages: ["@youagent/contracts"],
  poweredByHeader: false,
  reactStrictMode: true,
  // Responses stream through the API proxy (SSE included); compressing them here would buffer.
  compress: false,
  typedRoutes: true,
  async headers() {
    return [{ source: "/:path*", headers: securityHeaders }];
  },
};

export default config;
