import { createRequestId } from "./requestId";
import { PYTHON_WORKER_SOURCE, pythonFrameDocument } from "./pythonWorker";

export interface PyodideRunResult {
  ok: boolean;
  mode: "pyodide_wasm" | "not_executed";
  stdout: string;
  stderr: string;
  summary: string;
  elapsed_ms: number;
  zero_cloud_bytes: true;
}
const ASSETS = [
  "pyodide.js",
  "pyodide.asm.js",
  "pyodide.asm.wasm",
  "python_stdlib.zip",
  "pyodide-lock.json",
];

/** Explicit-click only. Never substitutes fabricated stdout or a static-check success. */
export async function runPythonInBrowserWasm(
  code: string,
  options?: { english?: boolean; signal?: AbortSignal },
): Promise<PyodideRunResult> {
  const english = !!options?.english,
    started = Date.now();
  const fail = (reason: string, executed = false): PyodideRunResult => ({
    ok: false,
    mode: executed ? "pyodide_wasm" : "not_executed",
    stdout: "",
    stderr: reason,
    summary: english
      ? "Python did not complete. Retry manually."
      : "Python 未完成运行，请手动重试。",
    elapsed_ms: Date.now() - started,
    zero_cloud_bytes: true,
  });
  if (!code.trim() || code.length > 65536)
    return fail(
      english ? "Enter 1–65536 characters of Python." : "请输入 1–65536 字符的 Python 代码。",
    );
  if (typeof document === "undefined" || typeof Worker === "undefined" || !document.body)
    return fail(
      english
        ? "This browser cannot start the isolated Python worker."
        : "当前浏览器无法启动隔离 Python Worker，代码未执行。",
    );
  const controller = new AbortController();
  const abortFetch = () => controller.abort();
  options?.signal?.addEventListener("abort", abortFetch, { once: true });
  const fetchTimeout = setTimeout(abortFetch, 30000);
  let assets: Record<string, ArrayBuffer>;
  try {
    if (options?.signal?.aborted) throw new Error("Cancelled");
    assets = Object.fromEntries(
      await Promise.all(
        ASSETS.map(async (name) => {
          const response = await fetch(`/python-runtime/0.26.4/${name}`, {
            credentials: "omit",
            redirect: "error",
            signal: controller.signal,
          });
          if (!response.ok)
            throw new Error(`Runtime asset unavailable: ${name} (${response.status})`);
          if (response.headers.get("content-type")?.includes("text/html"))
            throw new Error(`Runtime asset missing: ${name}`);
          const bytes = await response.arrayBuffer();
          if (!bytes.byteLength || bytes.byteLength > 16000000)
            throw new Error(`Runtime asset invalid: ${name}`);
          return [name, bytes];
        }),
      ),
    );
  } catch (error) {
    controller.abort();
    return fail(
      options?.signal?.aborted
        ? english
          ? "Cancelled; code not executed."
          : "已取消，代码未执行。"
        : `${english ? "Local Python runtime unavailable; code not executed." : "本地 Python 运行时不可用，代码未执行。"} ${String(error).slice(0, 180)}`,
    );
  } finally {
    clearTimeout(fetchTimeout);
    options?.signal?.removeEventListener("abort", abortFetch);
  }
  if (options?.signal?.aborted) return fail(english ? "Cancelled." : "已取消。");
  return new Promise((resolve) => {
    const frame = document.createElement("iframe");
    frame.hidden = true;
    frame.setAttribute("sandbox", "allow-scripts");
    frame.setAttribute("aria-hidden", "true");
    const id = createRequestId();
    let done = false,
      running = false;
    let timeout: ReturnType<typeof setTimeout>;
    const finish = (result: PyodideRunResult) => {
      if (done) return;
      done = true;
      clearTimeout(timeout);
      window.removeEventListener("message", receive);
      options?.signal?.removeEventListener("abort", cancel);
      // The frame stays responsive while Python loops. Explicitly terminate its Worker,
      // await acknowledgement, then discard the opaque document (also a fallback).
      const dispose = () => {
        clearTimeout(disposeTimeout);
        window.removeEventListener("message", stopped);
        frame.remove();
        resolve(result);
      };
      const stopped = (event: MessageEvent) => {
        if (event.source === frame.contentWindow && event.data?.id === id && event.data?.result?.stage === "stopped") dispose();
      };
      const disposeTimeout = setTimeout(dispose, 250);
      window.addEventListener("message", stopped);
      frame.contentWindow?.postMessage({id, stop:true}, "*");
    };
    const cancel = () => finish(fail(english ? "Stopped by user." : "已停止运行。", running));
    const limit = () =>
      finish(
        fail(
          running
            ? english
              ? "Execution exceeded 5 seconds; worker terminated."
              : "运行超过 5 秒，已终止 Worker。"
            : english
              ? "Runtime initialization exceeded 30 seconds; code not executed."
              : "运行时初始化超过 30 秒，代码未执行。",
          running,
        ),
      );
    const receive = (event: MessageEvent) => {
      if (event.source !== frame.contentWindow || event.data?.id !== id) return;
      const result = event.data.result;
      if (result?.stage === "running") {
        if (!running) {
          running = true;
          clearTimeout(timeout);
          timeout = setTimeout(limit, 5000);
        }
        return;
      }
      if (!result || typeof result.ok !== "boolean") return;
      finish({
        ok: result.ok,
        mode: running ? "pyodide_wasm" : "not_executed",
        stdout: String(result.stdout || "").slice(0, 16384),
        stderr: String(result.stderr || "").slice(0, 16384),
        summary: result.ok
          ? english
            ? "Ran in the browser. Exam answers are saved separately to the server."
            : "试跑在浏览器内完成。答卷会单独保存到服务器。"
          : running
            ? english
              ? "Python raised an exception."
              : "Python 运行异常。"
            : english
              ? "Runtime initialization failed; code not executed."
              : "运行时初始化失败，代码未执行。",
        elapsed_ms: Date.now() - started,
        zero_cloud_bytes: true,
      });
    };
    window.addEventListener("message", receive);
    options?.signal?.addEventListener("abort", cancel, { once: true });
    frame.onload = () =>
      frame.contentWindow?.postMessage({ id, source: PYTHON_WORKER_SOURCE, assets, code }, "*");
    frame.srcdoc = pythonFrameDocument();
    timeout = setTimeout(limit, 30000);
    document.body.appendChild(frame);
  });
}
// Runs no longer share a mutable runtime. Retained for existing component test cleanup.
export function resetPyodideRuntimeCacheForTests(): void {}
