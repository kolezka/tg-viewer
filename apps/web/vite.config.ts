import { defineConfig } from "vite";
import { svelte } from "@sveltejs/vite-plugin-svelte";

const api = process.env.TG_VIEWER_DEV_API ?? "http://127.0.0.1:5000";
const proxied = ["/api", "/docs", "/redoc", "/openapi.json"];

export default defineConfig({
  plugins: [svelte()],
  define: {
    TG_VIEWER_API_BASE: JSON.stringify(process.env.TG_VIEWER_API_BASE ?? ""),
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: Object.fromEntries(proxied.map((path) => [path, { target: api, changeOrigin: false }])),
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
});
