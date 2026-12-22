import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "");
  const proxyTarget = env.VITE_API_PROXY_TARGET || "http://127.0.0.1:8000";

  return {
    plugins: [react()],
    server: {
      host: "0.0.0.0",
      port: 5173,
      proxy: {
        "/api": { target: proxyTarget, changeOrigin: true },
        "/healthz": { target: proxyTarget, changeOrigin: true },
        "/readyz": { target: proxyTarget, changeOrigin: true },
      },
    },
  };
});
