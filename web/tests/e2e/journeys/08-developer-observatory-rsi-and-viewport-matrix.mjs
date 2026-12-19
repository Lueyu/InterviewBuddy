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
  { key: "chat", path: "/chat" },
  { key: "exam", path: "/exam" },
  { key: "twin", path: "/twin" },
  { key: "library", path: "/library" },
  { key: "settings", path: "/settings" },
  { key: "dev_telemetry", path: "/dev/telemetry" },
];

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
        // Verify developer nav link is present for owner/developer account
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

        // Click a recent call row with trace_id inside DevTelemetryPage to open GenAISpanTree drawer!
        const recentCard = page.locator('[data-testid="dev-recent-calls-card"]');
        await recentCard.waitFor({ state: "visible", timeout: 12_000 });
        const traceRow = recentCard.locator("tbody tr.is-clickable").first();
        await traceRow.waitFor({ state: "visible", timeout: 10_000 });
        await traceRow.click();

        const drawer = page.locator('[data-testid="dev-inline-otel-drawer"]');
        await drawer.waitFor({ state: "visible", timeout: 12_000 });
        await drawer.locator('[data-testid="genai-span-tree"]').waitFor({ state: "visible", timeout: 12_000 });
        await saveAuditScreenshot(page, screenshotDir, "j08_dev_telemetry_genai_span_tree.png");
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J8.2 Developer RSI Lab tab renders real Online Judge KPIs, experiments & ledger",
      async () => {
        await page.locator('[data-testid="dev-tab-rsi"]').click();
        await page.locator('[data-testid="dev-view-rsi"]').waitFor({ state: "visible", timeout: 15_000 });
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
      "J8.3 Viewport & Theme Matrix: Desktop 1440x900 (Light & Dark) across all core routes",
      async () => {
        await page.setViewportSize({ width: 1440, height: 900 });
        for (const theme of ["light", "dark"]) {
          // Switch theme cleanly via real workspace UI toggle on /chat
          await page.goto(`${env.baseUrl}/chat`, { waitUntil: "networkidle" });
          const targetBtn = page.locator(
            theme === "dark" ? '[data-testid="workspace-theme-night"]' : '[data-testid="workspace-theme-day"]',
          );
          if (await targetBtn.isVisible().catch(() => false)) {
            await targetBtn.click();
            await page.waitForTimeout(250);
          }

          for (const r of VIEWPORT_ROUTES) {
            await page.goto(`${env.baseUrl}${r.path}`, { waitUntil: "networkidle" });
            await page.waitForTimeout(350);
            const label = `desktop-1440-${theme}-${r.key}`;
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
      "J8.4 Viewport & Theme Matrix: Mobile 390x844 (Light & Dark) across all core routes",
      async () => {
        await page.setViewportSize({ width: 390, height: 844 });
        for (const theme of ["light", "dark"]) {
          // Set theme via settings/appearance or localStorage theme preference on desktop/mobile toggle
          await page.goto(`${env.baseUrl}/chat`, { waitUntil: "networkidle" });
          const moreBtn = page.locator('[data-testid="mobile-topbar-more-trigger"]');
          if (await moreBtn.isVisible().catch(() => false)) {
            await moreBtn.click();
            const themeBtn = page.locator(
              theme === "dark" ? '[data-testid="mobile-more-theme-dark"]' : '[data-testid="mobile-more-theme"]',
            );
            if (await themeBtn.isVisible().catch(() => false)) {
              await themeBtn.click();
              await page.waitForTimeout(250);
            } else {
              await page.keyboard.press("Escape");
            }
          }

          for (const r of VIEWPORT_ROUTES) {
            await page.goto(`${env.baseUrl}${r.path}`, { waitUntil: "networkidle" });
            await page.waitForTimeout(350);
            const label = `mobile-390-${theme}-${r.key}`;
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
