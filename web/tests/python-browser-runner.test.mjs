import assert from "node:assert/strict";
import { test } from "node:test";
import { runPythonInBrowserWasm } from "../src/lib/pyodideRunner.ts";

test("unavailable browser never fabricates stdout or a successful static pass", async () => {
  const before = globalThis.fetch;
  let requests = 0;
  globalThis.fetch = async () => {
    requests++;
    throw new Error("must not fetch");
  };
  try {
    for (const code of [
      "print(2+3)",
      'if False:\n    print("unreachable")',
      "def add(a,b):\n    return a+b\nprint(add(2,3))",
    ]) {
      const result = await runPythonInBrowserWasm(code);
      assert.equal(result.ok, false);
      assert.equal(result.mode, "not_executed");
      assert.equal(result.stdout, "");
      assert.match(result.stderr, /未执行/);
    }
    assert.equal(requests, 0);
  } finally {
    globalThis.fetch = before;
  }
});
test("empty or oversized code never starts a runtime", async () => {
  for (const code of ["", "x".repeat(65537)]) {
    const result = await runPythonInBrowserWasm(code);
    assert.equal(result.ok, false);
    assert.equal(result.stdout, "");
    assert.equal(result.mode, "not_executed");
  }
});
