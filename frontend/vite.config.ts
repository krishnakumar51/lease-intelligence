import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In dev, forward API calls to the FastAPI server. In production the API serves this build itself.
const api = "http://localhost:8000";
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/ask": api,
      "/leases": api,
      "/documents": api,
      "/health": api,
      "/jobs": api,
      "/status": api,
      "/batch": api,
    },
  },
});
