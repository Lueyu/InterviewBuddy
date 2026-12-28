import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";
import { requireChromiumExecutable } from "./chromium.mjs";
import {
  assertH5SecurityHeaders,
  assertNoHorizontalOverflow,
  attachPageTelemetry,
  loginViaUi,
} from "./helpers/fullstack-helpers.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = path.resolve(__dirname, "..", "..");
const REPO_ROOT = path.resolve(WEB_ROOT, "..");
const DIST_DIR = path.join(WEB_ROOT, "dist");
const HARNESS_SCRIPT = path.join(REPO_ROOT, "server", "scripts", "e2e_fullstack_server.py");
const PILOT_05A_HTML = path.resolve(
  process.env.PILOT_05A_PATH ||
    path.join(REPO_ROOT, "docs", "known-issues", "tutorials", "explorable-v3", "05a-prefix-kv-cache.html"),
);
const SCREENSHOT_DIR = path.resolve(
  process.env.E2E_SCREENSHOT_DIR || path.join(REPO_ROOT, ".tmp-e2e-explorable-shots"),
);

function pickFreePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const addr = srv.address();
      srv.close(() => resolve(typeof addr === "object" && addr ? addr.port : 0));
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
        if (Date.now() > deadline) reject(new Error(`Timed out waiting for ${host}:${port}`));
        else setTimeout(attempt, 150);
      });
    };
    attempt();
  });
}

async function startEphemeralPostgres(pythonBin) {
  const port = await pickFreePort();
  const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), "ib-explorable-pg-"));
  const pgDir = path.join(tmpRoot, "data");
  const pwFile = path.join(tmpRoot, "pw.txt");
  const pgPass = `e2ePg_${crypto.randomBytes(16).toString("hex")}`;
  const dbName = `interviewbuddy_explorable_${Date.now()}_test`;
  fs.writeFileSync(pwFile, pgPass, "utf8");

  const initRes = spawnSync(
    "initdb",
    ["-D", pgDir, "-U", "e2e_admin", "--auth=scram-sha-256", `--pwfile=${pwFile}`, "-E", "UTF8", "--no-locale"],
    { encoding: "utf8" },
  );
  fs.rmSync(pwFile, { force: true });
  if (initRes.status !== 0) {
    fs.rmSync(tmpRoot, { recursive: true, force: true });
    throw new Error(`initdb failed: ${initRes.stderr}`);
  }

  const pgProc = spawn("postgres", ["-D", pgDir, "-p", String(port), "-h", "127.0.0.1"], {
    stdio: ["ignore", "ignore", "pipe"],
  });
  let pgErr = "";
  pgProc.stderr.on("data", (d) => {
    pgErr = (pgErr + d.toString("utf8")).slice(-8192);
  });

  const cleanup = async () => {
    spawnSync("pg_ctl", ["-D", pgDir, "-m", "fast", "stop"], { encoding: "utf8", timeout: 8_000 });
    if (pgProc.exitCode === null) {
      try {
        pgProc.kill("SIGTERM");
      } catch {
        /* ignore */
      }
    }
    fs.rmSync(tmpRoot, { recursive: true, force: true });
  };

  try {
    await waitForPort("127.0.0.1", port, 20_000);
    const adminUrl = `postgresql://e2e_admin:${pgPass}@127.0.0.1:${port}/postgres`;
    const mk = spawnSync(
      pythonBin,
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
    if (mk.status !== 0) throw new Error(`CREATE DATABASE failed: ${mk.stderr}\n${pgErr}`);
    return {
      databaseUrl: `postgresql+asyncpg://e2e_admin:${pgPass}@127.0.0.1:${port}/${dbName}`,
      cleanup,
    };
  } catch (err) {
    await cleanup();
    throw err;
  }
}

function startFullstackServer(pythonBin, databaseUrl) {
  return new Promise((resolve, reject) => {
    const child = spawn(
      pythonBin,
      [HARNESS_SCRIPT, "--database-url", databaseUrl, "--static-dir", DIST_DIR],
      {
        cwd: REPO_ROOT,
        env: {
          ...process.env,
          PYTHONIOENCODING: "utf-8",
          PYTHONPATH: `${path.join(REPO_ROOT, "server")}${path.delimiter}${path.join(REPO_ROOT, "packages", "codekit")}`,
        },
        stdio: ["ignore", "pipe", "pipe"],
      },
    );
    let stdoutBuf = "";
    let stderrBuf = "";
    let settled = false;
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        child.kill();
        reject(new Error(`Harness boot timeout.\nSTDOUT:${stdoutBuf}\nSTDERR:${stderrBuf}`));
      }
    }, 60_000);

    child.stdout.on("data", (chunk) => {
      stdoutBuf += chunk.toString("utf8");
      for (const line of stdoutBuf.split(/\r?\n/)) {
        const trimmed = line.trim();
        if (trimmed.startsWith("E2E_READY ")) {
          const payload = JSON.parse(trimmed.slice("E2E_READY ".length));
          if (!settled) {
            settled = true;
            clearTimeout(timer);
            resolve({ child, env: payload });
          }
        }
      }
    });
    child.stderr.on("data", (chunk) => {
      stderrBuf = (stderrBuf + chunk.toString("utf8")).slice(-12_000);
    });
    child.on("exit", (code) => {
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        reject(new Error(`Harness exited early (${code}).\nSTDOUT:${stdoutBuf}\nSTDERR:${stderrBuf}`));
      }
    });
  });
}

async function main() {
  assert.ok(fs.existsSync(DIST_DIR), `Missing built dist at ${DIST_DIR}`);
  assert.ok(fs.existsSync(PILOT_05A_HTML), `Missing pilot HTML at ${PILOT_05A_HTML}`);
  fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });

  const pythonBin = process.env.E2E_PYTHON_BIN || "python";
  const pg = await startEphemeralPostgres(pythonBin);
  let server = null;
  let browser = null;

  try {
    server = await startFullstackServer(pythonBin, pg.databaseUrl);
    const { env } = server;
    console.log(`[e2e] Fullstack server ready at ${env.baseUrl}`);

    const executablePath = requireChromiumExecutable();
    browser = await chromium.launch({
      executablePath,
      headless: true,
      args: process.platform === "linux" ? ["--no-sandbox", "--disable-dev-shm-usage"] : [],
    });

    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      locale: "zh-CN",
    });
    const page = await context.newPage();
    const telemetry = await attachPageTelemetry(page);

    // 1. Login via real UI & verify strict parent H5 CSP
    await loginViaUi(page, env.baseUrl, env.accounts.developer);
    telemetry.clear();

    // 2. Navigate to Library -> Curriculum panel & test negative XSS HTML rejection via real UI
    const libResp = await page.goto(`${env.baseUrl}/library/materials?tab=curriculum`, { waitUntil: "networkidle" });
    assertH5SecurityHeaders(libResp, "GET /library/materials");
    await page.locator('[data-testid="open-curriculum-import-btn"]').click();
    const modal = page.locator('[data-testid="curriculum-import-modal"]');
    await modal.waitFor({ state: "visible", timeout: 8_000 });

    const evilHtmlPath = path.join(SCREENSHOT_DIR, "_tmp_evil.html");
    fs.writeFileSync(
      evilHtmlPath,
      `<!doctype html><html><head><title>Evil XSS Lesson</title></head><body><section id="act-1"><h2>恶意测试讲义标题足够长用于通过长度门槛</h2><p>这是一段测试静态安全门禁拦截外链脚本的负面用例。</p><script src="https://evil.example/pwn.js"></script></section></body></html>`,
      "utf8",
    );
    await modal.locator('[data-testid="curriculum-import-file-input"]').setInputFiles(evilHtmlPath);
    await modal.locator('[data-testid="curriculum-import-html-preview"]').waitFor({ state: "visible", timeout: 8_000 });
    await modal.locator('[data-testid="curriculum-import-html-submit-btn"]').click();
    await modal.locator('[role="alert"]').waitFor({ state: "visible", timeout: 10_000 });
    const errText = await modal.locator('[role="alert"]').textContent();
    assert.match(errText || "", /安全静态门禁|外部脚本|INVALID_EXPLORABLE_HTML/);
    console.log("[e2e] PASS 1: Malicious HTML rejected via UI modal (422)");
    fs.rmSync(evilHtmlPath, { force: true });

    // 3. Upload real 05a-prefix-kv-cache.html via UI modal
    await modal.locator("button", { hasText: "清空" }).click();
    await modal.locator('[data-testid="curriculum-import-file-input"]').setInputFiles(PILOT_05A_HTML);
    await modal.locator('[data-testid="curriculum-import-html-preview"]').waitFor({ state: "visible", timeout: 8_000 });
    const titleVal = await modal.locator('[data-testid="curriculum-html-title-0"]').inputValue();
    const keyVal = await modal.locator('[data-testid="curriculum-html-key-0"]').inputValue();
    assert.match(titleVal, /Prefix KV-Cache/);
    assert.equal(keyVal, "05a-prefix-kv-cache");
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, "01-import-modal-desktop.png") });

    // Submit import and verify receipt
    let importedNoteId = null;
    const importRespPromise = page.waitForResponse(
      (r) => r.url().includes("/api/v1/study/curriculum/import") && r.request().method() === "POST",
    );
    await modal.locator('[data-testid="curriculum-import-html-submit-btn"]').click();
    const importResp = await importRespPromise;
    assert.equal(importResp.status(), 200);
    const importBody = await importResp.json();
    assert.equal(importBody.imported, 1);
    assert.equal(importBody.items[0].content_format, "html_explorable");
    importedNoteId = importBody.items[0].note_id;

    await modal.locator('[data-testid="curriculum-import-receipt"]').waitFor({ state: "visible", timeout: 10_000 });
    await modal.locator('[data-testid="curriculum-import-close-btn"]').click();
    await modal.waitFor({ state: "detached", timeout: 5_000 });

    // Verify format badge & Slice 2 enabled update button on lesson row
    const badge = page.locator(`[data-testid="curriculum-format-badge-${importedNoteId}"]`);
    await badge.waitFor({ state: "visible", timeout: 8_000 });
    assert.match((await badge.textContent()) || "", /交互 HTML/);
    const updateBtn = page.locator(`[data-testid="update-curriculum-lesson-${importedNoteId}"]`);
    assert.equal(await updateBtn.isDisabled(), false);

    // Slice 2 check: clicking Update opens CurriculumAuthorModal pre-selected with Explorable HTML format
    await updateBtn.click();
    const authorModal = page.locator('[data-testid="curriculum-author-modal"]');
    await authorModal.waitFor({ state: "visible", timeout: 8_000 });
    assert.equal(
      await authorModal.locator('[data-testid="author-format-html"]').getAttribute("aria-selected"),
      "true",
    );
    await authorModal.locator('[data-testid="curriculum-author-close-btn"]').click();
    await authorModal.waitFor({ state: "detached", timeout: 5_000 });
    console.log(`[e2e] PASS 2: Imported real 05a-prefix-kv-cache.html as note_id=${importedNoteId} & verified Slice 2 Author modal format switch`);

    // 4. Open split-pane reader directly via click & verify strict sandbox + standalone CSP
    telemetry.clear();
    let explorableFrameHeaders = null;
    const explorableRespPromise = page.waitForResponse(
      (r) => r.url().includes(`/api/v1/study/notes/${importedNoteId}/explorable`) && r.status() === 200,
    );
    await page.locator(`[data-testid="open-curriculum-study-${importedNoteId}"]`).click();
    const explorableResp = await explorableRespPromise;
    explorableFrameHeaders = explorableResp.headers();
    const frameCsp = explorableFrameHeaders["content-security-policy"] || "";
    assert.ok(frameCsp.includes("sandbox allow-scripts;"), `Missing sandbox allow-scripts in CSP: ${frameCsp}`);
    assert.ok(frameCsp.includes("default-src 'none'"), `Missing default-src none: ${frameCsp}`);
    assert.ok(frameCsp.includes("connect-src 'none'"), `Missing connect-src none: ${frameCsp}`);
    assert.ok(!frameCsp.includes("allow-same-origin"), `Must never include allow-same-origin: ${frameCsp}`);
    assert.ok(!frameCsp.includes("allow-top-navigation"), `Must never include allow-top-navigation: ${frameCsp}`);
    assert.ok(!frameCsp.includes("allow-popups"), `Must never include allow-popups: ${frameCsp}`);
    assert.ok(!frameCsp.includes("allow-forms"), `Must never include allow-forms: ${frameCsp}`);

    const iframeEl = page.locator('[data-testid="explorable-html-iframe"]');
    await iframeEl.waitFor({ state: "visible", timeout: 15_000 });
    assert.equal(await iframeEl.getAttribute("sandbox"), "allow-scripts");

    const iframeHandle = await iframeEl.elementHandle();
    assert.ok(iframeHandle, "Expected iframe element handle");
    const frame = await iframeHandle.contentFrame();
    assert.ok(frame, "Expected contentFrame");
    await frame.waitForSelector("#w1Strip button", { timeout: 15_000 });

    // Built-in #themeToggle hidden by bridge
    const themeToggleDisplay = await frame.$eval("#themeToggle", (el) => getComputedStyle(el).display);
    assert.equal(themeToggleDisplay, "none", "Built-in #themeToggle should be hidden");

    // All 4 real interactive simulators work!
    assert.equal((await frame.textContent("#w1HitPct"))?.trim(), "87.5%");
    await frame.locator("#w1Strip button").first().click();
    assert.equal((await frame.textContent("#w1HitPct"))?.trim(), "0.0%");

    const turnBefore = (await frame.textContent("#sbTurnBadge"))?.trim();
    await frame.locator("#sbNext").click();
    const turnAfter = (await frame.textContent("#sbTurnBadge"))?.trim();
    assert.notEqual(turnAfter, turnBefore, "Widget 2 turn should advance on click");

    await frame.locator("#slTurns").evaluate((el) => {
      el.value = "12";
      el.dispatchEvent(new Event("input", { bubbles: true }));
    });
    assert.match((await frame.textContent("#slTurnsVal")) || "", /12/);

    const detailBefore = await frame.textContent("#w4Detail");
    await frame.locator("#w4Steps button").nth(2).click();
    const detailAfter = await frame.textContent("#w4Detail");
    assert.notEqual(detailAfter, detailBefore, "Widget 4 detail panel should update on click");
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, "02-split-desktop-light.png") });
    console.log("[e2e] PASS 3: All 4 interactive simulators work inside sandboxed iframe");

    // 5. Live host Light -> Dark -> Light theme sync WITHOUT reloading iframe
    await page.locator('[data-testid="workspace-theme-night"]').click();
    await frame.waitForFunction(() => document.documentElement.getAttribute("data-theme") === "dark", { timeout: 8_000 });
    assert.equal((await frame.textContent("#w1HitPct"))?.trim(), "0.0%", "Theme toggle must NOT reset simulator state");
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, "03-split-desktop-dark.png") });

    await page.locator('[data-testid="workspace-theme-day"]').click();
    await frame.waitForFunction(() => document.documentElement.getAttribute("data-theme") === "light", { timeout: 8_000 });
    console.log("[e2e] PASS 4: Host dark/light theme syncs seamlessly without losing widget state");

    // 6. Real browser sandbox breakout & exfiltration negative probes
    const sandboxProbe = await frame.evaluate(async () => {
      const origin = window.origin;
      let parentBlocked = false;
      try {
        void window.parent.document.title;
      } catch (err) {
        parentBlocked = true;
      }
      let cookieBlockedOrEmpty = false;
      try {
        cookieBlockedOrEmpty = document.cookie === "";
      } catch (err) {
        cookieBlockedOrEmpty = true;
      }
      let fetchBlocked = false;
      try {
        await fetch("/api/v1/auth/me");
      } catch (err) {
        fetchBlocked = true;
      }
      return { origin, parentBlocked, cookieBlockedOrEmpty, fetchBlocked };
    });
    assert.equal(sandboxProbe.origin, "null", `Expected opaque null origin, got ${sandboxProbe.origin}`);
    assert.equal(sandboxProbe.parentBlocked, true, "Iframe must not read parent.document");
    assert.equal(sandboxProbe.cookieBlockedOrEmpty, true, "Iframe must not read host cookies");
    assert.equal(sandboxProbe.fetchBlocked, true, "Iframe fetch must be blocked by connect-src 'none'");
    console.log("[e2e] PASS 5: Opaque sandbox isolation & CSP network block verified in live Chromium");

    // 7. In-iframe text selection -> postMessage -> parent popover -> Ask -> verify outgoing study_context
    await frame.evaluate(() => {
      const sec = document.getElementById("act-2");
      const p = sec ? sec.querySelector("p") : null;
      if (!p || !p.firstChild) throw new Error("Missing paragraph in #act-2");
      p.scrollIntoView({ behavior: "instant", block: "center" });
      const range = document.createRange();
      range.setStart(p.firstChild, 0);
      range.setEnd(p.firstChild, Math.min(28, p.firstChild.textContent.length));
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
      document.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
    });
    const askPopover = page.locator('[data-testid="explorable-selection-ask-popover"]');
    await askPopover.waitFor({ state: "visible", timeout: 8_000 });
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, "04-selection-popover-desktop.png") });

    await askPopover.locator('[data-testid="selection-ask-excerpt-btn"]').click();
    await page.locator('[data-testid="study-composer-quote-chip"]').waitFor({ state: "visible", timeout: 8_000 });

    let capturedStudyCtx = null;
    const sendPromise = page.waitForRequest(
      (req) => /\/api\/v1\/study\/sessions\/\d+\/messages/.test(req.url()) && req.method() === "POST",
    );
    await page.locator("textarea.ia-composer-input").fill("请结合本讲讲透这个 4-Zone 布局设计");
    await page.locator("textarea.ia-composer-input").press("Enter");
    const sendReq = await sendPromise;
    const sendPayload = sendReq.postDataJSON();
    capturedStudyCtx = sendPayload.study_context;
    assert.ok(capturedStudyCtx, "Expected study_context in outgoing chat message");
    assert.equal(capturedStudyCtx.note_id, importedNoteId);
    assert.equal(capturedStudyCtx.active_section_id, "act-2");
    assert.ok((capturedStudyCtx.selected_excerpt || "").length >= 6);
    assert.ok(!capturedStudyCtx.selected_excerpt.includes("<style"));
    const tocIds = (capturedStudyCtx.toc_outline || []).map((t) => t.id);
    assert.ok(tocIds.includes("act-1") && tocIds.includes("act-2") && tocIds.includes("act-5"), `Unexpected TOC: ${tocIds}`);
    // Wait for first chat turn to create session URL & settle before starting mastery gate
    await page.waitForURL(/\/chat\/\d+/, { timeout: 15_000 });
    await page.waitForTimeout(800);
    console.log("[e2e] PASS 6: Selection postMessage -> parent popover -> right-side AI pure semantic study_context verified");

    // 8. 3-Question Mastery Gate Anti-Peek Veil over HTML iframe
    const htmlRaw = fs.readFileSync(PILOT_05A_HTML, "utf8");
    const seedCardResp = await page.request.post(`${env.baseUrl}/api/v1/study/curriculum/import`, {
      data: {
        items: [
          {
            external_key: "05a-prefix-kv-cache",
            title: titleVal,
            order_no: 5,
            content_format: "html_explorable",
            body_html: htmlRaw,
            cards: [
              {
                external_card_key: "05a-e2e-card-1",
                question: "为什么 4-Zone 布局要求把工具 Schema 锁死在 Zone 0？",
                answer: "Prefix KV-Cache 按前缀严格匹配，Zone 0 变动会让后续全部历史与系统上下文重算。",
                knowledge_point: "4-Zone 前缀稳态",
                card_kind: "tradeoff",
                requires_dimensions: ["mechanism", "tradeoffs_or_cost"],
              },
            ],
          },
        ],
      },
    });
    assert.equal(seedCardResp.status(), 200);

    const cardsLoaded = page.waitForResponse(
      (r) => r.url().includes("/api/v1/study/cards") && r.status() === 200,
    );
    await page.locator('[data-testid="study-tab-srs"]').click();
    await cardsLoaded;
    const startGateBtn = page.locator('[data-testid="study-start-mastery-gate-btn"]');
    await startGateBtn.waitFor({ state: "visible", timeout: 10_000 });
    await page.waitForFunction(
      () => {
        const b = document.querySelector('[data-testid="study-start-mastery-gate-btn"]');
        return Boolean(b && !b.hasAttribute("disabled"));
      },
      { timeout: 10_000 },
    );
    await startGateBtn.click();
    await page.locator('[data-testid="study-mastery-active-card"]').waitFor({ state: "visible", timeout: 10_000 });
    await page.locator('[data-testid="study-tab-read"]').click();
    await page.locator('[data-testid="study-antipeek-veil"]').waitFor({ state: "visible", timeout: 8_000 });
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, "05-mastery-antipeek-desktop.png") });

    // Abort mastery gate cleanly so reader unlocks
    await page.locator('[data-testid="study-tab-srs"]').click();
    const abortBtn = page.locator('[data-testid="study-mastery-abort-btn"]');
    if (await abortBtn.isVisible().catch(() => false)) {
      await abortBtn.click();
    }
    await page.locator('[data-testid="study-tab-read"]').click();
    console.log("[e2e] PASS 7: 3-Question Mastery Gate Anti-Peek Veil cleanly covers & locks HTML iframe");

    // 9. Verify clean telemetry before mobile viewport check (ignore expected 422 from step 2 and intentional sandbox fetch probe)
    await telemetry.assertClean("desktop-explorable-flow", {
      allowHttp: [(e) => e.status === 422 && e.url.includes("/curriculum/import")],
      allowConsolePatterns: [/Refused to connect|Content Security Policy|status of 422|Failed to load resource/i],
    });

    // 10. Multi-viewport audit: iPhone 390x844 (light) & Android 360x800 (dark)
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(300);
    const mobileStudyTab = page.locator('button:has-text("教材精读"), [data-testid="mobile-study-tab-btn"]').first();
    await mobileStudyTab.waitFor({ state: "visible", timeout: 8_000 });
    await mobileStudyTab.click();
    await page.locator('[data-testid="explorable-html-iframe"]').waitFor({ state: "visible", timeout: 8_000 });
    await page.waitForTimeout(300);
    await assertNoHorizontalOverflow(page, "mobile-390-light");
    const mobileIframe390 = await page.locator('[data-testid="explorable-html-iframe"]').boundingBox();
    assert.ok(mobileIframe390 && mobileIframe390.width >= 360 && mobileIframe390.height >= 400, `Unexpected mobile 390 iframe box: ${JSON.stringify(mobileIframe390)}`);
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, "06-mobile-390-light.png") });

    await page.setViewportSize({ width: 360, height: 800 });
    await page.evaluate(() => {
      document.querySelector(".interview-app")?.setAttribute("data-interview-theme", "dark");
    });
    await page.waitForTimeout(350);
    await assertNoHorizontalOverflow(page, "mobile-360-dark");
    await page.screenshot({ path: path.join(SCREENSHOT_DIR, "07-mobile-360-dark.png") });

    console.log(`[e2e] ALL 8 SLICE-1 VERIFICATION GATES PASSED! Screenshots -> ${SCREENSHOT_DIR}`);
  } finally {
    if (browser) await browser.close().catch(() => {});
    if (server?.child) {
      try {
        server.child.kill();
      } catch {
        /* ignore */
      }
    }
    await pg.cleanup();
  }
}

main().catch((err) => {
  console.error("[e2e] FAILED:", err);
  process.exit(1);
});
