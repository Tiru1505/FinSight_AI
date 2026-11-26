import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

// The dev server proxies API calls to FastAPI, so the browser only talks to one origin.
// Override the target with FINSIGHT_API_URL in apps/web/.env.local if needed.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "FINSIGHT_");
  const api = env.FINSIGHT_API_URL ?? "http://127.0.0.1:8000";
  return {
    plugins: [react()],
    server: {
      proxy: { "/api": api, "/health": api, "/ready": api },
    },
  };
});
