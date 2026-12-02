import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// `npm run dev` serves the console on :5173 and forwards API calls to the Python server on :8000.
// `npm run build` writes the console into the Python package, where FastAPI serves it at /.
const api = "http://127.0.0.1:8000";
const proxied = ["/api", "/catalog", "/rfq", "/leads", "/storeops", "/healthz"];

export default defineConfig({
  plugins: [react()],
  base: "/static/",
  build: { outDir: "../src/tradeline/web/static", emptyOutDir: true },
  server: { proxy: Object.fromEntries(proxied.map((p) => [p, api])) },
});
