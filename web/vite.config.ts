import { fileURLToPath, URL } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { pythonRuntimeAssets } from './scripts/python-runtime.mjs';

export default defineConfig({
  plugins: [react(), pythonRuntimeAssets()],
  server: {
    host: true,
    port: 5173,
  },
  build: {
    outDir: "dist",
    sourcemap: false,
    rollupOptions: {
      input: [
        fileURLToPath(new URL('./index.html', import.meta.url)),
      ],
      output: {
        manualChunks(id) {
          if (/node_modules[\\/]katex[\\/]/.test(id)) return 'math';
          if (/node_modules[\\/]highlight\.js[\\/]/.test(id)) return 'syntax';
          if (/node_modules[\\/](react|react-dom|scheduler|react-router|@remix-run)[\\/]/.test(id)) return 'react';
          if (/node_modules[\\/](@codemirror[\\/]lang-|@lezer[\\/](?!common|highlight|lr))/.test(id)) return 'codemirror-langs';
          if (/node_modules[\\/](@codemirror|@lezer|style-mod|w3c-keyname|crelt)[\\/]/.test(id)) return 'codemirror-core';
          if (/node_modules[\\/]/.test(id)) return 'vendor';
          if (/[\\/]src[\\/]locales[\\/]/.test(id)) return 'locales';
          if (/[\\/]src[\\/]interview[\\/](teaching|kit)[\\/]/.test(id)) return 'interview-kit';
        },
      },
    },
  },
});
