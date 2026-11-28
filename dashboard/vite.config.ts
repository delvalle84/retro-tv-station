import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// `npm run dev` serves the dashboard with hot reload on :5173 and proxies the API to the running station.
// `npm run build` writes static files into station/web, which the Python server hosts (no Node on the Pi).
export default defineConfig({
  plugins: [react()],
  base: "/",   // absolute asset paths, so the page also works from /alt/
  build: {
    outDir: "../station/web",
    emptyOutDir: true,
    chunkSizeWarningLimit: 600,
  },
  server: {
    proxy: { "/api": "http://localhost:8080" },
  },
});
