import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Built files go straight into the Python app's static folder and are committed, so Render needs no Node.
export default defineConfig({
  base: "/app/",
  plugins: [react()],
  build: {
    outDir: "../static/app", emptyOutDir: true,
    // Stable file names, so an update replaces the same files instead of leaving old hashed ones behind in git.
    rollupOptions: { output: { entryFileNames: "assets/app.js", chunkFileNames: "assets/[name].js", assetFileNames: "assets/[name][extname]" } },
  },
  server: { proxy: { "/api": "http://localhost:8000" } },
});
