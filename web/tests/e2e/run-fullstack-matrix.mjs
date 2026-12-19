import { spawn, spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";
import { requireChromiumExecutable } from "./chromium.mjs";
import { runJourney01 } from "./journeys/01-auth-and-role-isolation.mjs";
import { runJourney02 } from "./journeys/02-chat-streaming-tools-hitl.mjs";
import { runJourney03 } from "./journeys/03-curriculum-split-pane-and-mastery.mjs";
import { runJourney04 } from "./journeys/04-library-bento-materials-wrongbook.mjs";
import { runJourney05 } from "./journeys/05-timed-exam-code-and-report.mjs";
import { runJourney06 } from "./journeys/06-twin-memory-and-command-palette.mjs";
import { runJourney07 } from "./journeys/07-settings-rag-devices-export.mjs";
import { runJourney08 } from "./journeys/08-developer-observatory-rsi-and-viewport-matrix.mjs";
import { runJourney09 } from "./journeys/09-onboarding-dual-track-and-lock.mjs";
import { runJourney10 } from "./journeys/10-consulting-full-lifecycle.mjs";
import { runJourney11 } from "./journeys/11-cross-career-strict-isolation.mjs";
import { runJourney12 } from "./journeys/12-usability-error-recovery-and-a11y.mjs";
import { runJourney13 } from "./journeys/13-responsive-measure-ui-6-viewports.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = path.resolve(__dirname, "..", "..");
const REPO_ROOT = path.resolve(WEB_ROOT, "..");
const DIST_DIR = path.join(WEB_ROOT, "dist");
const HARNESS_SCRIPT = path.join(REPO_ROOT, "server", "scripts", "e2e_fullstack_server.py");
const LOG_TAIL_MAX = 16_384;
const ALLOWED_DB_SCHEMES = new Set(["postgresql:", "postgresql+asyncpg:"]);
const ALLOWED_DB_HOSTS = new Set(["127.0.0.1", "localhost", "::1", "[::1]"]);

const ALL_JOURNEYS = [
  { id: "01", name: "01-auth-and-role-isolation", run: runJourney01 },
  { id: "02", name: "02-chat-streaming-tools-hitl", run: runJourney02 },
  { id: "03", name: "03-curriculum-split-pane-and-mastery", run: runJourney03 },
  { id: "04", name: "04-library-bento-materials-wrongbook", run: runJourney04 },
  { id: "05", name: "05-timed-exam-code-and-report", run: runJourney05 },
  { id: "06", name: "06-twin-memory-and-command-palette", run: runJourney06 },
  { id: "07", name: "07-settings-rag-devices-export", run: runJourney07 },
  { id: "08", name: "08-developer-observatory-rsi-and-viewport-matrix", run: runJourney08 },
  { id: "09", name: "09-onboarding-dual-track-and-lock", run: runJourney09 },
  { id: "10", name: "10-consulting-full-lifecycle", run: runJourney10 },
  { id: "11", name: "11-cross-career-strict-isolation", run: runJourney11 },
  { id: "12", name: "12-usability-error-recovery-and-a11y", run: runJourney12 },
  { id: "13", name: "13-responsive-measure-ui-6-viewports", run: runJourney13 },
];

function appendTail(buf, chunk, maxLen = LOG_TAIL_MAX) {
  const next = buf + chunk;
  return next.length > maxLen ? next.slice(next.length - maxLen) : next;
}

function detectPythonBin() {
  if (process.env.E2E_PYTHON_BIN) return process.env.E2E_PYTHON_BIN;
  const venvWin = path.join(REPO_ROOT, "server", ".venv", "Scripts", "python.exe");
  if (fs.existsSync(venvWin)) return venvWin;
  const venvPosix = path.join(REPO_ROOT, "server", ".venv", "bin", "python");
  if (fs.existsSync(venvPosix)) return venvPosix;
  for (const candidate of ["python3", "python"]) {
    const probe = spawnSync(candidate, ["--version"], { encoding: "utf8" });
    if (probe.status === 0) return candidate;
  }
  return "python";
}

function validateE2eDatabaseUrl(rawUrl) {
  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch {
    throw new Error(`Invalid INTERVIEWBUDDY_E2E_DATABASE_URL: ${rawUrl}`);
  }
  if (!ALLOWED_DB_SCHEMES.has(parsed.protocol)) {
    throw new Error(`Refusing E2E DB with unsupported scheme ${parsed.protocol} (must be postgresql or postgresql+asyncpg)`);
  }
  const host = (parsed.hostname || "").toLowerCase();
  if (!ALLOWED_DB_HOSTS.has(host)) {
    throw new Error(`Refusing E2E DB on non-loopback host ${host} (allowed: 127.0.0.1, localhost, ::1)`);
  }
  const dbName = parsed.pathname.replace(/^\/+/, "");
  if (dbName.includes("/") || dbName.length <= 5 || !dbName.endsWith("_test")) {
    throw new Error(`Refusing E2E DB with invalid database name ${JSON.stringify(dbName)} (must end with non-empty *_test)`);
  }
  return parsed;
}

function parseArgs(argv) {
  const opts = {
    databaseUrl: process.env.INTERVIEWBUDDY_E2E_DATABASE_URL || "",
    screenshotDir: process.env.E2E_SCREENSHOT_DIR || "",
    journeys: null,
    pythonBin: detectPythonBin(),
    failFast: false,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === "--database-url" && argv[i + 1]) {
      opts.databaseUrl = argv[++i];
    } else if (a.startsWith("--database-url=")) {
      opts.databaseUrl = a.slice("--database-url=".length);
    } else if (a === "--screenshot-dir" && argv[i + 1]) {
      opts.screenshotDir = argv[++i];
    } else if (a.startsWith("--screenshot-dir=")) {
      opts.screenshotDir = a.slice("--screenshot-dir=".length);
    } else if (a === "--journey" && argv[i + 1]) {
      opts.journeys = argv[++i].split(",").map((s) => s.trim()).filter(Boolean);
    } else if (a.startsWith("--journey=")) {
      opts.journeys = a.slice("--journey=".length).split(",").map((s) => s.trim()).filter(Boolean);
    } else if (a === "--fail-fast") {
      opts.failFast = true;
    }
  }
  return opts;
}

function pickFreePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const addr = srv.address();
      const port = typeof addr === "object" && addr ? addr.port : 0;
      srv.close(() => resolve(port));
    });
  });
}

function waitForPort(host, port, timeoutMs = 20_000) {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve, reject) => {
    const attempt = () => {
      const sock = net.createConnection({ host, port });
      sock.once("connect", () => {
        sock.destroy();
        resolve();
      });
      sock.once("error", () => {
        sock.destroy();
        if (Date.now() > deadline) {
          reject(new Error(`Timed out waiting for ${host}:${port}`));
        } else {
          setTimeout(attempt, 150);
        }
      });
    };
    attempt();
  });
}

async function stopEphemeralPostgres(pgProc, pgDir, tmpRoot) {
  try {
    spawnSync("pg_ctl", ["-D", pgDir, "-m", "fast", "stop"], { encoding: "utf8", timeout: 8_000 });
  } catch {
    /* fallback to SIGTERM below */
  }
  if (pgProc && pgProc.exitCode === null) {
    try {
      pgProc.kill("SIGTERM");
    } catch {
      /* ignore */
    }
    await new Promise((resolve) => {
      const timer = setTimeout(() => {
        try {
          pgProc.kill("SIGKILL");
        } catch {
          /* ignore */
        }
        resolve();
      }, 5000);
      pgProc.once("exit", () => {
        clearTimeout(timer);
        resolve();
      });
    });
  }
  fs.rmSync(tmpRoot, { recursive: true, force: true });
}

async function prepareDatabase(opts) {
  const dbName = `interviewbuddy_e2e_${Date.now()}_${crypto.randomBytes(3).toString("hex")}_test`;
  if (opts.databaseUrl) {
    validateE2eDatabaseUrl(opts.databaseUrl);
    const parsed = new URL(opts.databaseUrl.replace("postgresql+asyncpg://", "postgresql://"));
    const adminUrl = new URL(parsed.toString());
    adminUrl.pathname = "/postgres";
    const freshUrl = new URL(parsed.toString());
    freshUrl.pathname = `/${dbName}`;
    const asyncpgUrl = freshUrl.toString().replace(/^postgresql:\/\//, "postgresql+asyncpg://");
    validateE2eDatabaseUrl(asyncpgUrl);

    const createRes = spawnSync(
      opts.pythonBin,
      [
        "-c",
        `import asyncio, asyncpg, sys
async def main():
    c = await asyncpg.connect(sys.argv[1])
    try:
        await c.execute(f'CREATE DATABASE "{sys.argv[2]}"')
    finally:
        await c.close()
asyncio.run(main())`,
        adminUrl.toString(),
        dbName,
      ],
      { encoding: "utf8" },
    );
    if (createRes.status !== 0) {
      throw new Error(`Failed to create isolated E2E DB ${dbName}: ${createRes.stderr || createRes.stdout}`);
    }
    return {
      databaseUrl: asyncpgUrl,
      async cleanup() {
        spawnSync(
          opts.pythonBin,
          [
            "-c",
            `import asyncio, asyncpg, sys
async def main():
    c = await asyncpg.connect(sys.argv[1])
    try:
        await c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid <> pg_backend_pid()", sys.argv[2])
        await c.execute(f'DROP DATABASE IF EXISTS "{sys.argv[2]}"')
    finally:
        await c.close()
asyncio.run(main())`,
            adminUrl.toString(),
            dbName,
          ],
          { encoding: "utf8" },
        );
      },
    };
  }

  // Standalone ephemeral PostgreSQL cluster (auto-init + bounded pipe drain + auto-cleanup)
  const port = await pickFreePort();
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), "ib-e2e-pg-"));
  const pgDir = path.join(tmpRoot, "data");
  const pwFile = path.join(tmpRoot, "pw.txt");
  const pgPass = `e2ePg_${crypto.randomBytes(16).toString("hex")}`;
  fs.writeFileSync(pwFile, pgPass, "utf8");

  const initRes = spawnSync(
    "initdb",
    ["-D", pgDir, "-U", "e2e_admin", "--auth=scram-sha-256", `--pwfile=${pwFile}`, "-E", "UTF8", "--no-locale"],
    { encoding: "utf8" },
  );
  fs.rmSync(pwFile, { force: true });
  if (initRes.status !== 0) {
    fs.rmSync(tmpRoot, { recursive: true, force: true });
    throw new Error(`initdb failed (set INTERVIEWBUDDY_E2E_DATABASE_URL to use an existing PG18): ${initRes.stderr}`);
  }

  let pgOut = "";
  let pgErr = "";
  const pgProc = spawn("postgres", ["-D", pgDir, "-p", String(port), "-h", "127.0.0.1"], {
    stdio: ["ignore", "pipe", "pipe"],
  });
  pgProc.stdout.on("data", (chunk) => {
    pgOut = appendTail(pgOut, chunk.toString("utf8"));
  });
  pgProc.stderr.on("data", (chunk) => {
    pgErr = appendTail(pgErr, chunk.toString("utf8"));
  });

  try {
    await waitForPort("127.0.0.1", port, 20_000);
    const adminUrl = `postgresql://e2e_admin:${pgPass}@127.0.0.1:${port}/postgres`;
    const createRes = spawnSync(
      opts.pythonBin,
      [
        "-c",
        `import asyncio, asyncpg, sys
async def main():
    c = await asyncpg.connect(sys.argv[1])
    try:
        await c.execute(f'CREATE DATABASE "{sys.argv[2]}"')
    finally:
        await c.close()
asyncio.run(main())`,
        adminUrl,
        dbName,
      ],
      { encoding: "utf8" },
    );
    if (createRes.status !== 0) {
      throw new Error(`Failed creating ephemeral E2E database: ${createRes.stderr}\nPG_STDERR:\n${pgErr}`);
    }
  } catch (err) {
    await stopEphemeralPostgres(pgProc, pgDir, tmpRoot);
    throw new Error(`${err instanceof Error ? err.message : String(err)}\nPG_OUT:\n${pgOut}\nPG_ERR:\n${pgErr}`);
  }

  const databaseUrl = `postgresql+asyncpg://e2e_admin:${pgPass}@127.0.0.1:${port}/${dbName}`;
  validateE2eDatabaseUrl(databaseUrl);
  return {
    databaseUrl,
    async cleanup() {
      await stopEphemeralPostgres(pgProc, pgDir, tmpRoot);
    },
  };
}

function startFullstackServer(pythonBin, databaseUrl, staticDir) {
  return new Promise((resolve, reject) => {
    const child = spawn(
      pythonBin,
      [HARNESS_SCRIPT, "--database-url", databaseUrl, "--static-dir", staticDir],
      {
        cwd: REPO_ROOT,
        env: { ...process.env, PYTHONIOENCODING: "utf-8" },
        stdio: ["ignore", "pipe", "pipe"],
      },
    );
    let stdoutBuf = "";
    let stderrBuf = "";
    let settled = false;

    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        child.kill("SIGKILL");
        reject(new Error(`Timed out waiting for E2E_READY from server.\nSTDERR:\n${stderrBuf}`));
      }
    }, 60_000);

    child.stderr.on("data", (chunk) => {
      stderrBuf = appendTail(stderrBuf, chunk.toString("utf8"));
    });

    child.stdout.on("data", (chunk) => {
      const text = chunk.toString("utf8");
      if (settled) {
        stdoutBuf = appendTail(stdoutBuf, text);
        return;
      }
      stdoutBuf += text;
      const markerIdx = stdoutBuf.indexOf("E2E_READY ");
      if (markerIdx !== -1) {
        const nl = stdoutBuf.indexOf("\n", markerIdx);
        if (nl !== -1) {
          settled = true;
          clearTimeout(timer);
          try {
            const payload = JSON.parse(stdoutBuf.slice(markerIdx + 10, nl).trim());
            stdoutBuf = appendTail("", stdoutBuf.slice(nl + 1));
            resolve({
              env: payload,
              getStderr: () => stderrBuf,
              async stop() {
                if (child.exitCode === null) {
                  child.kill("SIGTERM");
                  await new Promise((done) => {
                    const killTimer = setTimeout(() => {
                      try {
                        child.kill("SIGKILL");
                      } catch {
                        /* ignore */
                      }
                      done();
                    }, 5000);
                    child.once("exit", () => {
                      clearTimeout(killTimer);
                      done();
                    });
                  });
                }
              },
            });
          } catch (err) {
            child.kill("SIGKILL");
            reject(err);
          }
        }
      } else if (stdoutBuf.length > LOG_TAIL_MAX * 2) {
        stdoutBuf = appendTail("", stdoutBuf);
      }
    });

    child.once("exit", (code) => {
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        reject(
          new Error(
            `E2E server exited prematurely (code=${code}).\nSTDOUT:\n${stdoutBuf}\nSTDERR:\n${stderrBuf}`,
          ),
        );
      }
    });
  });
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (!fs.existsSync(path.join(DIST_DIR, "index.html"))) {
    throw new Error(`Built SPA not found at ${DIST_DIR}. Run "npm run build" in web/ first.`);
  }
  const executablePath = requireChromiumExecutable();
  const selected = opts.journeys
    ? ALL_JOURNEYS.filter((j) => opts.journeys.some((f) => j.id === f || j.name.includes(f)))
    : ALL_JOURNEYS;
  if (selected.length === 0) {
    throw new Error(`No journeys matched --journey=${opts.journeys?.join(",")}`);
  }

  console.log(`[E2E] Preparing isolated PostgreSQL 18 database (python=${opts.pythonBin})...`);
  const dbHandle = await prepareDatabase(opts);
  let srvHandle = null;
  let browser = null;

  try {
    console.log(`[E2E] Booting real FastAPI + web/dist + local stub LLM harness...`);
    srvHandle = await startFullstackServer(opts.pythonBin, dbHandle.databaseUrl, DIST_DIR);
    console.log(`[E2E] Server ready at ${srvHandle.env.baseUrl} (LLM stub: ${srvHandle.env.llmUrl})`);

    browser = await chromium.launch({
      executablePath,
      headless: true,
      args: process.platform === "linux" ? ["--no-sandbox", "--disable-dev-shm-usage"] : [],
    });

    const results = [];
    let failedCount = 0;

    for (const j of selected) {
      console.log(`\n=== Running Journey ${j.name} ===`);
      const started = Date.now();
      try {
        const res = await j.run({
          browser,
          env: srvHandle.env,
          screenshotDir: opts.screenshotDir || null,
        });
        results.push({ ...res, durationMs: Date.now() - started });
      } catch (err) {
        failedCount += 1;
        const message = err instanceof Error ? err.stack || err.message : String(err);
        results.push({
          journey: j.name,
          ok: false,
          durationMs: Date.now() - started,
          error: message,
        });
        console.error(`[JOURNEY FAILED] ${j.name}:\n${message}`);
        if (opts.failFast) break;
      }
    }

    const totalFlows = results.reduce((acc, r) => acc + (r.flows?.length || 0), 0);
    const passedFlows = results.reduce(
      (acc, r) => acc + (r.flows?.filter((f) => f.ok).length || 0),
      0,
    );
    const summary = {
      ok: failedCount === 0,
      chromium: executablePath,
      journeysTotal: selected.length,
      journeysPassed: selected.length - failedCount,
      journeysFailed: failedCount,
      flowsTotal: totalFlows,
      flowsPassed: passedFlows,
      results,
    };

    if (opts.screenshotDir) {
      fs.mkdirSync(opts.screenshotDir, { recursive: true });
      fs.writeFileSync(
        path.join(opts.screenshotDir, "matrix-report.json"),
        JSON.stringify(summary, null, 2),
        "utf8",
      );
    }

    console.log("\n=== FULL-STACK E2E MATRIX SUMMARY ===");
    console.log(
      JSON.stringify(
        {
          ok: summary.ok,
          journeysPassed: `${summary.journeysPassed}/${summary.journeysTotal}`,
          flowsPassed: `${summary.flowsPassed}/${summary.flowsTotal}`,
          failures: results.filter((r) => !r.ok).map((r) => ({ journey: r.journey, error: r.error?.split("\n")[0] })),
        },
        null,
        2,
      ),
    );

    if (!summary.ok) {
      process.exitCode = 1;
    }
  } finally {
    await browser?.close();
    await srvHandle?.stop();
    await dbHandle.cleanup();
  }
}

main().catch((err) => {
  console.error("[FULLSTACK MATRIX FATAL]", err instanceof Error ? err.stack || err.message : err);
  process.exitCode = 1;
});
