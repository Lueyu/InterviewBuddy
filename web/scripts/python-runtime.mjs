import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";

const require = createRequire(import.meta.url);
const root = dirname(require.resolve("pyodide/package.json"));
const names = [
  "pyodide.js",
  "pyodide.asm.js",
  "pyodide.asm.wasm",
  "python_stdlib.zip",
  "pyodide-lock.json",
];
const prefix = "python-runtime/0.26.4/";
export function pythonRuntimeAssets() {
  return {
    name: "same-origin-python-runtime",
    generateBundle() {
      for (const name of names)
        this.emitFile({
          type: "asset",
          fileName: prefix + name,
          source: readFileSync(join(root, name)),
        });
    },
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const name = req.url?.split("?")[0]?.replace("/" + prefix, "");
        if (!req.url?.startsWith("/" + prefix) || !names.includes(name)) return next();
        res.setHeader(
          "Content-Type",
          name.endsWith(".js")
            ? "text/javascript"
            : name.endsWith(".wasm")
              ? "application/wasm"
              : "application/octet-stream",
        );
        res.end(readFileSync(join(root, name)));
      });
    },
  };
}
