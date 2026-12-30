import assert from "node:assert/strict";
import {
  assertNoBrokenMedia,
  assertNoHorizontalOverflow,
  attachPageTelemetry,
  loginViaUi,
  runFlow,
  saveAuditScreenshot,
} from "../helpers/fullstack-helpers.mjs";

const VIEWPORT_ROUTES = [
  { key: "chat", path: "/chat", themeTarget: "interview" },
  { key: "exam", path: "/exam", themeTarget: "interview" },
  { key: "twin", path: "/twin", themeTarget: "interview" },
  { key: "library", path: "/library", themeTarget: "interview" },
  { key: "settings", path: "/settings", themeTarget: "interview" },
  { key: "dev_telemetry", path: "/dev/telemetry", themeTarget: "dev" },
];

async function assertRouteTheme(page, route, expectedTheme, label) {
  const actual = await page.evaluate((target) => {
    if (target === "dev") {
      return document.querySelector('[data-testid="dev-telemetry-page"]')?.getAttribute("data-dev-theme") || null;
    }
    return document.querySelector(".interview-app")?.getAttribute("data-interview-theme") || null;
  }, route.themeTarget);
  assert.equal(
    actual,
    expectedTheme,
    `[${label}] Expected ${route.themeTarget === "dev" ? "data-dev-theme" : "data-interview-theme"}=${expectedTheme}, got ${actual}`,
  );
}

export async function runJourney08({ browser, env, screenshotDir }) {
  const flows = [];
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    locale: "zh-CN",
  });
  const page = await context.newPage();
  const telemetry = await attachPageTelemetry(page);

  try {
    await loginViaUi(page, env.baseUrl, env.accounts.developer);
    telemetry.clear();

    await runFlow(
      flows,
      "J8.1 Developer /dev/telemetry Overview, GenAI Span Tree drawer & /api/v1/observatory contract",
      async () => {
        const devLink = page.locator('[data-testid="owner-dev-telemetry-link"]');
        await devLink.waitFor({ state: "visible", timeout: 10_000 });
        await devLink.click();

        await page.locator('[data-testid="dev-telemetry-page"]').waitFor({ state: "visible", timeout: 15_000 });
        await page.locator('[data-testid="dev-view-overview"]').waitFor({ state: "visible", timeout: 15_000 });

        // Verify /api/v1/observatory returns 200 with real traces/spans for developer account
        const obsStatus = await page.evaluate(async () => {
          const r1 = await fetch("/api/v1/observatory", { credentials: "include" });
          const r2 = await fetch("/api/v1/observatory/traces", { credentials: "include" });
          return {
            obsOk: r1.ok,
            obsStatus: r1.status,
            tracesOk: r2.ok,
            tracesCount: r2.ok ? ((await r2.json()).items || []).length : 0,
          };
        });
        assert.equal(obsStatus.obsOk, true, `Expected /api/v1/observatory 200, got ${obsStatus.obsStatus}`);
        assert.equal(obsStatus.tracesOk, true, "Expected /api/v1/observatory/traces 200");
        assert.ok(obsStatus.tracesCount >= 1, `Expected >= 1 seeded trace, got ${obsStatus.tracesCount}`);

        // Verify Plan 3 5-Tab SOTA Observability tabs & Tab 3 Trace Inspector with GenAISpanTree
        await page.locator('[data-testid="harness-northstar-strip"]').waitFor({ state: "visible", timeout: 12_000 });
        await page.locator('[data-testid="dev-tab-cognitive"]').click();
        await page.locator('[data-testid="dev-view-cognitive"]').waitFor({ state: "visible", timeout: 12_000 });
        await page.locator('[data-testid="dev-tab-stability"]').click();
        await page.locator('[data-testid="dev-view-stability"]').waitFor({ state: "visible", timeout: 12_000 });
        await page.locator('[data-testid="dev-tab-traces"]').click();
        await page.locator('[data-testid="dev-view-traces"]').waitFor({ state: "visible", timeout: 12_000 });
        await page.locator('[data-testid="genai-span-tree"]').waitFor({ state: "visible", timeout: 12_000 });
        await saveAuditScreenshot(page, screenshotDir, "j08_dev_telemetry_genai_span_tree.png");
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J8.2 Developer RSI Lab renders 4-stage RSI Flywheel Board, Online Judge KPIs, experiments & ledger",
      async () => {
        await page.locator('[data-testid="dev-tab-rsi"]').click();
        await page.locator('[data-testid="dev-view-rsi"]').waitFor({ state: "visible", timeout: 15_000 });

        // Verify newly merged Phase 3 4-stage RSI Flywheel Board renders cleanly
        const flywheel = page.locator('[data-testid="rsi-flywheel-strip"]');
        await flywheel.waitFor({ state: "visible", timeout: 10_000 });
        const stageCount = await flywheel.locator('[data-testid^="rsi-flywheel-stage-"]').count();
        assert.equal(stageCount, 4, `Expected 4 RSI flywheel stage cards, found ${stageCount}`);

        await page.locator('[data-testid="rsi-kpi-judge"]').waitFor({ state: "visible", timeout: 10_000 });
        await page.locator('[data-testid="rsi-experiments-section"]').waitFor({ state: "visible", timeout: 10_000 });
        await page.waitForFunction(
          () => (document.querySelector('[data-testid="dev-view-rsi"]')?.textContent || "").includes("e2e-rag-rrf-k60-canary"),
          { timeout: 15_000 },
        );
        await saveAuditScreenshot(page, screenshotDir, "j08_dev_telemetry_rsi_lab.png");
        await telemetry.assertClean("J8.1-J8.2 developer telemetry & RSI Lab");
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J8.3 Viewport & Theme Matrix: Desktop 1440x900 (Light & Dark verified) across all core routes",
      async () => {
        await page.setViewportSize({ width: 1440, height: 900 });
        for (const theme of ["light", "dark"]) {
          await page.goto(`${env.baseUrl}/chat`, { waitUntil: "networkidle" });
          const targetBtn = page.locator(
            theme === "dark" ? '[data-testid="workspace-theme-night"]' : '[data-testid="workspace-theme-day"]',
          );
          await targetBtn.waitFor({ state: "visible", timeout: 10_000 });
          await targetBtn.click();
          await page.waitForFunction(
            (expected) => document.querySelector(".interview-app")?.getAttribute("data-interview-theme") === expected,
            theme,
            { timeout: 8_000 },
          );

          for (const r of VIEWPORT_ROUTES) {
            await page.goto(`${env.baseUrl}${r.path}`, { waitUntil: "networkidle" });
            await page.waitForFunction(
              ({ target, expected }) => {
                if (target === "dev") {
                  return document.querySelector('[data-testid="dev-telemetry-page"]')?.getAttribute("data-dev-theme") === expected;
                }
                return document.querySelector(".interview-app")?.getAttribute("data-interview-theme") === expected;
              },
              { target: r.themeTarget, expected: theme },
              { timeout: 10_000 },
            );
            const label = `desktop-1440-${theme}-${r.key}`;
            await assertRouteTheme(page, r, theme, label);
            await assertNoHorizontalOverflow(page, label);
            await assertNoBrokenMedia(page, label);
            await saveAuditScreenshot(page, screenshotDir, `audit_${label}.png`);
          }
        }
        await telemetry.assertClean("J8.3 desktop light+dark matrix");
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J8.4 Viewport & Theme Matrix: Mobile 390x844 (Light & Dark verified) across all core routes",
      async () => {
        await page.setViewportSize({ width: 390, height: 844 });
        for (const theme of ["light", "dark"]) {
          await page.goto(`${env.baseUrl}/chat`, { waitUntil: "networkidle" });
          const moreBtn = page.locator('[data-testid="mobile-topbar-more-trigger"]');
          await moreBtn.waitFor({ state: "visible", timeout: 10_000 });
          await moreBtn.click();

          const themeBtn = page.locator(
            theme === "dark" ? '[data-testid="mobile-more-theme-dark"]' : '[data-testid="mobile-more-theme"]',
          );
          await themeBtn.waitFor({ state: "visible", timeout: 8_000 });
          await themeBtn.click();
          await page.waitForFunction(
            (expected) => document.querySelector(".interview-app")?.getAttribute("data-interview-theme") === expected,
            theme,
            { timeout: 8_000 },
          );
          const moreSheet = page.locator('[data-testid="mobile-topbar-more-sheet"]');
          if (await moreSheet.isVisible().catch(() => false)) {
            await page.keyboard.press("Escape");
            await moreSheet.waitFor({ state: "hidden", timeout: 5_000 }).catch(() => {});
          }

          for (const r of VIEWPORT_ROUTES) {
            await page.goto(`${env.baseUrl}${r.path}`, { waitUntil: "networkidle" });
            await page.waitForFunction(
              ({ target, expected }) => {
                if (target === "dev") {
                  return document.querySelector('[data-testid="dev-telemetry-page"]')?.getAttribute("data-dev-theme") === expected;
                }
                return document.querySelector(".interview-app")?.getAttribute("data-interview-theme") === expected;
              },
              { target: r.themeTarget, expected: theme },
              { timeout: 10_000 },
            );
            const label = `mobile-390-${theme}-${r.key}`;
            await assertRouteTheme(page, r, theme, label);
            await assertNoHorizontalOverflow(page, label);
            await assertNoBrokenMedia(page, label);
            await saveAuditScreenshot(page, screenshotDir, `audit_${label}.png`);
          }
        }
        await telemetry.assertClean("J8.4 mobile light+dark matrix");
      },
      { page, screenshotDir },
    );

    return { journey: "08-developer-observatory-rsi-and-viewport-matrix", ok: true, flows };
  } finally {
    await context.close();
  }
}
