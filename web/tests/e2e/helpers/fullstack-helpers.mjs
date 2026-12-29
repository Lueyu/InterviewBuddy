import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

/**
 * Attach passive telemetry collectors (pageerror, console.error, HTTP >= 400,
 * and CSP `securitypolicyviolation` events) to a Playwright Page.
 */
export async function attachPageTelemetry(page) {
  const state = {
    pageErrors: [],
    consoleErrors: [],
    httpErrors: [],
    allResponses: [],
  };

  await page.addInitScript(() => {
    window.__e2eCspViolations = [];
    document.addEventListener("securitypolicyviolation", (event) => {
      window.__e2eCspViolations.push({
        violatedDirective: event.violatedDirective,
        effectiveDirective: event.effectiveDirective,
        blockedURI: event.blockedURI,
        sourceFile: event.sourceFile,
        lineNumber: event.lineNumber,
      });
    });
  });

  page.on("pageerror", (err) => {
    state.pageErrors.push(err?.message || String(err));
  });
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      state.consoleErrors.push(msg.text());
    }
  });
  page.on("response", (response) => {
    const status = response.status();
    const url = response.url();
    const method = response.request().method();
    state.allResponses.push({ status, url, method });
    if (status >= 400) {
      state.httpErrors.push({ status, url, method });
    }
  });

  return {
    state,
    clear() {
      state.pageErrors.length = 0;
      state.consoleErrors.length = 0;
      state.httpErrors.length = 0;
      state.allResponses.length = 0;
    },
    async clearCsp() {
      try {
        await page.evaluate(() => {
          window.__e2eCspViolations = [];
        });
      } catch {
        /* page may not have loaded yet */
      }
    },
    async getCspViolations() {
      try {
        return (await page.evaluate(() => window.__e2eCspViolations || [])) || [];
      } catch {
        return [];
      }
    },
    async assertClean(label, options = {}) {
      const {
        allowHttp = [],
        allowConsolePatterns = [],
        allowCspAttrProbe = false,
      } = options;

      const csp = await this.getCspViolations();
      const unexpectedCsp = allowCspAttrProbe
        ? csp.filter((v) => v.effectiveDirective !== "script-src-attr")
        : csp;
      assert.deepEqual(
        unexpectedCsp,
        [],
        `[${label}] Expected 0 CSP violations, got: ${JSON.stringify(unexpectedCsp)}`,
      );

      assert.deepEqual(
        state.pageErrors,
        [],
        `[${label}] Expected 0 pageerror events, got: ${JSON.stringify(state.pageErrors)}`,
      );

      const unexpectedConsole = state.consoleErrors.filter((msg) => {
        if (
          allowCspAttrProbe &&
          msg.startsWith("Executing inline event handler violates the following Content Security Policy directive")
        ) {
          return false;
        }
        return !allowConsolePatterns.some((re) => re.test(msg));
      });
      assert.deepEqual(
        unexpectedConsole,
        [],
        `[${label}] Expected 0 console.error messages, got: ${JSON.stringify(unexpectedConsole)}`,
      );

      const unexpectedHttp = state.httpErrors.filter(
        (entry) => !allowHttp.some((rule) => rule(entry)),
      );
      assert.deepEqual(
        unexpectedHttp,
        [],
        `[${label}] Expected 0 unexpected HTTP >= 400 responses, got: ${JSON.stringify(unexpectedHttp)}`,
      );
    },
  };
}

export function assertH5SecurityHeaders(response, label = "document") {
  assert.ok(response && response.ok(), `[${label}] Expected HTTP 200, got ${response?.status()}`);
  const headers = response.headers();
  const csp = headers["content-security-policy"] || "";
  assert.ok(csp.includes("default-src 'self'"), `[${label}] Missing default-src 'self' in CSP: ${csp}`);
  assert.ok(
    csp.includes("script-src 'self' 'wasm-unsafe-eval' 'sha256-"),
    `[${label}] Expected SHA-256 hashed script-src in CSP: ${csp}`,
  );
  assert.ok(
    !csp.includes("script-src 'self' 'unsafe-inline'") && !csp.includes("'unsafe-eval'"),
    `[${label}] CSP must disallow unsafe-inline scripts & unsafe-eval: ${csp}`,
  );
  assert.equal(headers["x-content-type-options"], "nosniff", `[${label}] Missing nosniff header`);
  assert.equal(headers["x-frame-options"], "DENY", `[${label}] Missing X-Frame-Options DENY`);
}

/**
 * Sign in via the real AuthGate login form (HttpOnly session cookie).
 */
export async function loginViaUi(page, baseUrl, { username, password, developerToken }) {
  const resp = await page.goto(`${baseUrl}/login`, { waitUntil: "networkidle" });
  assertH5SecurityHeaders(resp, "GET /login");
  const userInput = page.locator("#cp-auth-username");
  await userInput.waitFor({ state: "visible", timeout: 15_000 });
  await userInput.fill(username);
  await page.locator("#cp-auth-password").fill(password);
  if (developerToken) {
    const devToggle = page.locator('button:has-text("开发者令牌"), button:has-text("Dev token")').first();
    if (await devToggle.isVisible().catch(() => false)) {
      await devToggle.click();
    }
    const devInput = page.locator("#cp-auth-dev-token");
    await devInput.waitFor({ state: "visible", timeout: 8_000 });
    await devInput.fill(developerToken);
  }
  const submitBtn = page.locator('form button[type="submit"]').first();
  await submitBtn.click();
  try {
    await page.waitForURL((url) => !url.pathname.startsWith("/login") && !url.pathname.startsWith("/register"), {
      timeout: 15_000,
    });
  } catch (err) {
    const alertText = (await page.locator('[role="alert"], .cp-auth-error').first().textContent().catch(() => "")) || "";
    throw new Error(`loginViaUi failed for ${username} (alert=${JSON.stringify(alertText.trim())}): ${err instanceof Error ? err.message : String(err)}`);
  }
  // Wait for authenticated workspace chrome or chat composer
  await page.locator('[data-testid="hub-nav-chat"], [data-testid="mobile-tab-bar"], textarea.ia-composer-input').filter({ visible: true }).first().waitFor({
    state: "visible",
    timeout: 15_000,
  });
}

export async function assertNoHorizontalOverflow(page, label) {
  const metrics = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
    bodyScrollWidth: document.body?.scrollWidth ?? 0,
  }));
  assert.ok(
    metrics.scrollWidth <= metrics.clientWidth + 1,
    `[${label}] Horizontal overflow detected: scrollWidth=${metrics.scrollWidth} > clientWidth=${metrics.clientWidth} (body=${metrics.bodyScrollWidth})`,
  );
}

export async function assertNoBrokenMedia(page, label) {
  const issues = await page.evaluate(() => {
    const brokenImgs = [];
    for (const img of document.querySelectorAll("img")) {
      const style = window.getComputedStyle(img);
      if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") continue;
      const rect = img.getBoundingClientRect();
      if (rect.width === 0 && rect.height === 0) continue;
      if (!img.complete || img.naturalWidth === 0) {
        brokenImgs.push({ src: img.getAttribute("src"), alt: img.getAttribute("alt") });
      }
    }
    const brokenSvgs = [];
    for (const svg of document.querySelectorAll("svg")) {
      const hasGraphics = Array.from(svg.children).some(
        (el) => !["defs", "title", "desc", "metadata", "style", "symbol"].includes(el.tagName.toLowerCase()),
      );
      if (!hasGraphics) continue;
      const isVisible =
        typeof svg.checkVisibility === "function"
          ? svg.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })
          : (() => {
              let cur = svg;
              while (cur && cur.nodeType === 1) {
                const st = window.getComputedStyle(cur);
                if (st.display === "none" || st.visibility === "hidden" || st.opacity === "0") {
                  return false;
                }
                cur = cur.parentElement;
              }
              return true;
            })();
      if (!isVisible) continue;
      const parentRect = svg.parentElement?.getBoundingClientRect();
      if (parentRect && parentRect.width === 0 && parentRect.height === 0) continue;
      const rect = svg.getBoundingClientRect();
      if (rect.width === 0 || rect.height === 0) {
        brokenSvgs.push({
          className: svg.getAttribute("class") || "",
          viewBox: svg.getAttribute("viewBox") || "",
          width: rect.width,
          height: rect.height,
        });
      }
    }
    return { brokenImgs, brokenSvgs };
  });
  assert.deepEqual(
    issues.brokenImgs,
    [],
    `[${label}] Broken <img> elements found: ${JSON.stringify(issues.brokenImgs)}`,
  );
  assert.deepEqual(
    issues.brokenSvgs,
    [],
    `[${label}] Collapsed/broken visible <svg> elements found: ${JSON.stringify(issues.brokenSvgs)}`,
  );
}

export async function saveAuditScreenshot(page, screenshotDir, filename) {
  if (!screenshotDir) return null;
  fs.mkdirSync(screenshotDir, { recursive: true });
  const target = path.join(screenshotDir, filename.endsWith(".png") ? filename : `${filename}.png`);
  await page.screenshot({ path: target, fullPage: false });
  return target;
}

export async function runFlow(flows, name, fn, { page, screenshotDir } = {}) {
  const started = Date.now();
  try {
    const detail = (await fn()) ?? {};
    flows.push({ name, ok: true, durationMs: Date.now() - started, detail });
    console.log(`  [PASS] ${name} (${Date.now() - started}ms)`);
  } catch (err) {
    let shot = null;
    if (page && screenshotDir) {
      const safe = name.replace(/[^a-zA-Z0-9_-]+/g, "_").slice(0, 64);
      try {
        shot = await saveAuditScreenshot(page, screenshotDir, `FAIL_${safe}.png`);
      } catch {
        /* ignore screenshot failure */
      }
    }
    const message = err instanceof Error ? err.message : String(err);
    flows.push({ name, ok: false, durationMs: Date.now() - started, error: message, screenshot: shot });
    console.error(`  [FAIL] ${name}: ${message}`);
    throw err;
  }
}
