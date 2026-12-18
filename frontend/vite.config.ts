import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const backendPort = process.env.NETWORK_EXPLORER_PORT ?? "8765";

// The dev server proxies /api (including the WebSocket) to the FastAPI backend so the
// browser talks to a single origin. Both servers bind to loopback only.
export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": { target: `http://127.0.0.1:${backendPort}`, ws: true, changeOrigin: false },
    },
  },
  preview: { host: "127.0.0.1", port: 4173, strictPort: true },
  build: {
    outDir: "dist",
    sourcemap: false,
    chunkSizeWarningLimit: 1200,
    rolldownOptions: {
      onLog(level, log, handler) {
        // React Flow ships React Compiler output with a harmless "use no memo" directive.
        if (log.code === "MODULE_LEVEL_DIRECTIVE" && String(log.id ?? log.message).includes("react-compiler-runtime")) return;
        handler(level, log);
      },
    },
  },
});
