import type { NextConfig } from "next";

const backendUrl = (process.env.BACKEND_URL ?? "http://127.0.0.1:8000").replace(/\/$/, "");

// `next dev` proxies API calls to the backend. `next build` produces a static export in `out/`,
// which the API container serves itself, so no rewrites (they do not work with export).
const nextConfig: NextConfig =
  process.env.NODE_ENV === "development"
    ? {
        async rewrites() {
          return [
            { source: "/api/v1/:path*", destination: `${backendUrl}/api/v1/:path*` },
            { source: "/api/health", destination: `${backendUrl}/health` },
          ];
        },
      }
    : {
        output: "export",
        // Emit /users/index.html (not /users.html) so a plain static file server can serve it.
        trailingSlash: true,
      };

export default nextConfig;
