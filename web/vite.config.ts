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
      onwarn(warning, forward) {
        if (warning.code === "CIRCULAR_CHUNK") throw new Error(warning.message);
        forward(warning);
      },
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
          if (/[\\/]src[\\/]locales[\\/]/.test(id)) return 'locales';
          // Anchor at entry modules. Assigning whole folders pulls shared helpers
          // and editor dependencies into the public page and creates cycles.
          if (id.endsWith('/src/main.tsx')) return 'entry';
          if (id.endsWith('/interview/InterviewSettings.tsx')) return 'settings';
          if (id.endsWith('/interview/exam/ExamWorkspace.tsx')) return 'exam';
          if (id.endsWith('/interview/teaching/TeachingRenderers.tsx')) return 'teaching';
          if (id.endsWith('/interview/kit/UnifiedProse.tsx')) return 'prose';
        },
      },
    },
  },
});
