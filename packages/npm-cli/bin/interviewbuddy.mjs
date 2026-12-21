#!/usr/bin/env node
/**
 * Thin zero-dependency npm launcher for InterviewBuddy Edge CLI.
 *
 * Ensures the isolated Python runtime (`~/.interviewbuddy/venv`) has `interviewbuddy-cli`
 * installed (via `uv` with standalone Python 3.12 auto-provisioning, or system Python 3.12+
 * with automatic mainland-China PyPI mirror fallback) and forwards all CLI arguments verbatim.
 */
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

export function resolvePypiIndexes(env = process.env) {
  return [
    env.IB_PYPI_INDEX_URL || "https://pypi.org/simple",
    "https://pypi.tuna.tsinghua.edu.cn/simple",
    "https://mirrors.aliyun.com/pypi/simple/",
  ];
}

export function resolvePackageSpecs(env = process.env) {
  return [
    env.IB_CLI_CODEKIT_SPEC || "interviewbuddy-codekit>=0.1.0",
    env.IB_CLI_PACKAGE_SPEC || "interviewbuddy-cli>=0.1.0",
  ];
}

export function resolveIbHome(env = process.env) {
  return path.resolve(env.IB_HOME || path.join(os.homedir(), ".interviewbuddy"));
}

export function resolveVenvBin(ibHome, platform = process.platform) {
  const isWin = platform === "win32";
  const scriptsDir = path.join(ibHome, "venv", isWin ? "Scripts" : "bin");
  return {
    scriptsDir,
    cliBin: path.join(scriptsDir, isWin ? "interviewbuddy.exe" : "interviewbuddy"),
    pythonBin: path.join(scriptsDir, isWin ? "python.exe" : "python"),
  };
}

export function buildInstallPlan({
  hasUv,
  pythonCmd,
  venvDir,
  indexUrl,
  specs = resolvePackageSpecs(),
  venvExists = false,
  platform = process.platform,
}) {
  if (hasUv) {
    const steps = [];
    if (!venvExists) {
      steps.push({ cmd: "uv", args: ["venv", "--allow-existing", "--python", "3.12", venvDir] });
    }
    steps.push({
      cmd: "uv",
      args: ["pip", "install", "--python", venvDir, "--index-url", indexUrl, "--upgrade", ...specs],
    });
    return steps;
  }
  const isWin = platform === "win32";
  const pyBin = path.join(venvDir, isWin ? "Scripts" : "bin", isWin ? "python.exe" : "python");
  const steps = [];
  if (!venvExists) {
    steps.push({ cmd: pythonCmd.cmd, args: [...pythonCmd.args, "-m", "venv", venvDir] });
  }
  steps.push({
    cmd: pyBin,
    args: ["-m", "pip", "install", "--disable-pip-version-check", "--index-url", indexUrl, "--upgrade", ...specs],
  });
  return steps;
}

function commandWorks(cmd, args = ["--version"], env = process.env) {
  const res = spawnSync(cmd, args, { env, stdio: "ignore", windowsHide: true });
  return !res.error && res.status === 0;
}

function detectPython312(env = process.env) {
  const check = ["-c", "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)"];
  const candidates =
    process.platform === "win32"
      ? [
          { cmd: "py", args: ["-3.12"] },
          { cmd: "python", args: [] },
        ]
      : [
          { cmd: "python3.12", args: [] },
          { cmd: "python3", args: [] },
          { cmd: "python", args: [] },
        ];
  for (const cand of candidates) {
    if (commandWorks(cand.cmd, [...cand.args, ...check], env)) {
      return cand;
    }
  }
  return null;
}

function bootstrapRuntime(ibHome, env = process.env) {
  const venvDir = path.join(ibHome, "venv");
  const { pythonBin } = resolveVenvBin(ibHome);
  fs.mkdirSync(ibHome, { recursive: true });
  const hasUv = commandWorks("uv", ["--version"], env);
  const pythonCmd = hasUv ? null : detectPython312(env);
  if (!hasUv && !pythonCmd) {
    console.error(
      "[InterviewBuddy] Neither `uv` nor Python 3.12+ was found.\n" +
        "Install uv (https://docs.astral.sh/uv/) or Python 3.12+, then re-run `npx interviewbuddy ...`.",
    );
    return false;
  }

  const indexes = resolvePypiIndexes(env);
  const specs = resolvePackageSpecs(env);
  for (const indexUrl of indexes) {
    const plan = buildInstallPlan({
      hasUv,
      pythonCmd,
      venvDir,
      indexUrl,
      specs,
      venvExists: fs.existsSync(pythonBin),
    });
    let ok = true;
    for (const step of plan) {
      const res = spawnSync(step.cmd, step.args, { env, stdio: "inherit", windowsHide: true });
      if (res.error || res.status !== 0) {
        ok = false;
        break;
      }
    }
    if (ok) {
      return true;
    }
  }
  return false;
}

export function isInvokedDirectly(argv1 = process.argv[1], metaUrl = import.meta.url) {
  if (!argv1) return false;
  const selfPath = fileURLToPath(metaUrl);
  try {
    return fs.realpathSync(argv1) === fs.realpathSync(selfPath);
  } catch {
    return path.resolve(argv1) === path.resolve(selfPath);
  }
}

export function runLauncher(argv = process.argv.slice(2), env = process.env) {
  const ibHome = resolveIbHome(env);
  const { cliBin } = resolveVenvBin(ibHome);
  const forceUpgrade = env.IB_CLI_FORCE_REINSTALL === "1";

  if (forceUpgrade || !fs.existsSync(cliBin)) {
    console.error("[InterviewBuddy] Preparing isolated Edge CLI runtime...");
    const ok = bootstrapRuntime(ibHome, env);
    if (!ok || !fs.existsSync(cliBin)) {
      console.error("[InterviewBuddy] Failed to install interviewbuddy-cli from PyPI.");
      return 1;
    }
    spawnSync(cliBin, ["--ib-home", ibHome, "daemon", "install-uri-handler"], {
      env,
      stdio: "ignore",
      windowsHide: true,
    });
  }

  const child = spawnSync(cliBin, argv, { env, stdio: "inherit", windowsHide: false });
  if (child.error) {
    console.error(`[InterviewBuddy] Failed to launch CLI: ${child.error.message}`);
    return 1;
  }
  return typeof child.status === "number" ? child.status : 0;
}

if (isInvokedDirectly()) {
  process.exitCode = runLauncher();
}
