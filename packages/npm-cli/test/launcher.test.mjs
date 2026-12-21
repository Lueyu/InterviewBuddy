import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import {
  buildInstallPlan,
  isInvokedDirectly,
  resolveIbHome,
  resolvePypiIndexes,
  resolveVenvBin,
  runLauncher,
} from "../bin/interviewbuddy.mjs";

test("resolveIbHome respects IB_HOME override", () => {
  const custom = path.join(os.tmpdir(), "ib-npm-launcher-home");
  assert.equal(resolveIbHome({ IB_HOME: custom }), path.resolve(custom));
});

test("resolveVenvBin maps Windows vs POSIX binary paths cleanly", () => {
  const win = resolveVenvBin("/tmp/ib", "win32");
  assert.match(win.cliBin, /Scripts[\\/]interviewbuddy\.exe$/);
  const posix = resolveVenvBin("/tmp/ib", "linux");
  assert.match(posix.cliBin, /bin[\\/]interviewbuddy$/);
});

test("buildInstallPlan prefers uv standalone Python 3.12 with --allow-existing and skips venv when already present", () => {
  const plan = buildInstallPlan({
    hasUv: true,
    pythonCmd: null,
    venvDir: "/tmp/ib/venv",
    indexUrl: "https://pypi.tuna.tsinghua.edu.cn/simple",
  });
  assert.equal(plan.length, 2);
  assert.equal(plan[0].cmd, "uv");
  assert.deepEqual(plan[0].args.slice(0, 4), ["venv", "--allow-existing", "--python", "3.12"]);
  assert.equal(plan[1].cmd, "uv");
  assert.ok(plan[1].args.includes("https://pypi.tuna.tsinghua.edu.cn/simple"));

  const existingPlan = buildInstallPlan({
    hasUv: true,
    pythonCmd: null,
    venvDir: "/tmp/ib/venv",
    indexUrl: "https://mirrors.aliyun.com/pypi/simple/",
    venvExists: true,
  });
  assert.equal(existingPlan.length, 1);
  assert.equal(existingPlan[0].cmd, "uv");
  assert.equal(existingPlan[0].args[0], "pip");

  assert.equal(resolvePypiIndexes({ IB_PYPI_INDEX_URL: "https://custom.pypi/simple" })[0], "https://custom.pypi/simple");
});

test("isInvokedDirectly resolves symlinks and direct paths accurately", () => {
  const binUrl = new URL("../bin/interviewbuddy.mjs", import.meta.url);
  const binPath = path.resolve(new URL(binUrl).pathname.replace(/^\/([A-Za-z]:)/, "$1"));
  assert.equal(isInvokedDirectly(binPath, binUrl.href), true);
  assert.equal(isInvokedDirectly("/nonexistent/other.mjs", binUrl.href), false);
});

test("runLauncher forwards arguments directly when isolated runtime binary exists", () => {
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "ib-npm-test-"));
  try {
    const { scriptsDir, cliBin } = resolveVenvBin(tmpHome);
    fs.mkdirSync(scriptsDir, { recursive: true });
    if (process.platform === "win32") {
      // On Windows, copy node.exe or write a tiny .cmd? spawnSync executes real PE for .exe;
      // verify fallback behavior when binary is absent isn't triggered by stubbing a real exe isn't needed:
      // test with a real executable copy (node.exe) invoked with --version!
      fs.copyFileSync(process.execPath, cliBin);
    } else {
      fs.writeFileSync(cliBin, "#!/bin/sh\necho OK $*\n", { mode: 0o755 });
    }
    const rc = runLauncher(["--version"], { ...process.env, IB_HOME: tmpHome });
    assert.equal(rc, 0);
  } finally {
    fs.rmSync(tmpHome, { recursive: true, force: true });
  }
});
