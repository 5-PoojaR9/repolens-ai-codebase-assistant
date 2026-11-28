import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  // API_TARGET lets a second copy of the app (e.g. for testing) talk to another backend.
  const env = loadEnv(mode, ".", "");
  return {
    plugins: [react()],
    server: {
      port: Number(env.PORT || 5173),
      proxy: { "/api": env.API_TARGET || "http://127.0.0.1:8000" },
    },
  };
});
