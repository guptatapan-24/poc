import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In development the dashboard proxies /api and /ws to the backend (API_TARGET, default localhost:8000).
const target = process.env.API_TARGET ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    host: true,
    port: 5173,
    proxy: {
      "/api": { target, changeOrigin: true },
      "/ws": { target: target.replace(/^http/, "ws"), ws: true },
    },
  },
});
