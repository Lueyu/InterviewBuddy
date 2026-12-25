import assert from "node:assert/strict";
import {
  attachPageTelemetry,
  loginViaUi,
  runFlow,
  saveAuditScreenshot,
} from "../helpers/fullstack-helpers.mjs";
import { assertMeasureUiClean, measureUiInPage } from "../helpers/measureUiProbe.mjs";

const SEVEN_VIEWPORTS = [
  { key: "320x568", width: 320, height: 568 },
  { key: "360x680", width: 360, height: 680 },
  { key: "390x844", width: 390, height: 844 },
  { key: "844x390", width: 844, height: 390 },
  { key: "768x1024", width: 768, height: 1024 },
  { key: "1280x720", width: 1280, height: 720 },
  { key: "1440x900", width: 1440, height: 900 },
];

const APP_ROUTES = [
  {
    key: "chat",
    path: "/chat",
    readySelector: "textarea.ia-composer-input",
    targets: {
      composer: "textarea.ia-composer-input",
      primaryAction: 'button.ia-chat-send[type="submit"], [data-testid="composer-voice-btn"]',
    },
    requirePresent: ["composer", "primaryAction"],
    requireFivePointOwn: ["composer", "primaryAction"],
  },
  {
    key: "exam",
    path: "/exam",
    readySelector: '[data-testid="hub-exam-stage"]',
    targets: {
      stage: '[data-testid="hub-exam-stage"]',
      submitOrStart: 'button.ib-v32-exam-submit-btn, [data-testid="mobile-exam-tab-cards"]',
    },
    requirePresent: ["stage", "submitOrStart"],
    requireFivePointOwn: ["submitOrStart"],
  },
  {
    key: "library",
    path: "/library",
    readySelector: '[data-testid="library-bento-home"]',
    targets: {
      importCta: '[data-testid="bento-import-materials-cta"]',
      materialsCard: '[data-testid="bento-card-materials"]',
    },
    requirePresent: ["importCta", "materialsCard"],
    requireFivePointOwn: ["importCta"],
  },
  {
    key: "twin",
    path: "/twin",
    readySelector: '[data-testid="hub-twin-profile"]',
    targets: {
      importBtn: '[data-testid="twin-header-import-btn"]',
      overviewTab: '[data-testid="twin-tab-overview"]',
    },
    requirePresent: ["importBtn", "overviewTab"],
    requireFivePointOwn: ["overviewTab"],
  },
  {
    key: "settings",
    path: "/settings",
    readySelector: '[data-testid="settings-two-level-layout"]',
    targets: {
      modelsTab: '[data-testid="settings-tab-models"]',
      switchLink: '[data-testid="settings-header-switch-account-link"]',
    },
    requirePresent: ["modelsTab", "switchLink"],
    requireFivePointOwn: ["modelsTab"],
  },
  {
    key: "onboarding",
    path: "/onboarding",
    readySelector: '[data-testid="cp-onboarding-wizard"]',
    targets: {
      nextCta: "button.cp-ob-cta-btn",
      skipBtn: "button.cp-ob-skip-btn",
    },
    requirePresent: ["nextCta", "skipBtn"],
    requireFivePointOwn: ["skipBtn"],
  },
];

async function applyTheme(page, baseUrl, theme, isMobile) {
  await page.goto(`${baseUrl}/chat`, { waitUntil: "networkidle" });
  if (isMobile) {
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
  } else {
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
  }
}

async function auditRoutesAtViewport(page, baseUrl, vp, trackKey, theme, routes, screenshotDir, shotRoutes = []) {
  await page.setViewportSize({ width: vp.width, height: vp.height });
  for (const r of routes) {
    await page.goto(`${baseUrl}${r.path}`, { waitUntil: "networkidle" });
    await page.locator(r.readySelector).first().waitFor({ state: "visible", timeout: 12_000 });
    await page.waitForTimeout(120);
    const label = `${trackKey}-${vp.key}-${theme}-${r.key}`;
    const report = await measureUiInPage(page, { targets: r.targets });
    // Enforce 5-point edge occlusion on controls guaranteed inside the viewport; short landscape (844x390) scrolls some below-fold CTAs
    const fivePointKeys =
      vp.height < 500
        ? (r.requireFivePointOwn || []).filter((k) => k === "composer" || k === "primaryAction" || k === "skipBtn")
        : (r.requireFivePointOwn || []);
    assertMeasureUiClean(report, label, {
      requirePresent: r.requirePresent || [],
      requireFivePointOwn: fivePointKeys,
    });
    if (shotRoutes.includes(r.key)) {
      await saveAuditScreenshot(page, screenshotDir, `j13_${label}.png`);
    }
  }
}

export async function runJourney13({ browser, env, screenshotDir }) {
  const flows = [];

  // Part A: Management Consulting across all 7 viewports + Light/Dark on 390x844 & 1440x900
  const mcCtx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "zh-CN" });
  const mcPage = await mcCtx.newPage();
  const mcTel = await attachPageTelemetry(mcPage);

  try {
    await loginViaUi(mcPage, env.baseUrl, env.accounts.consulting);
    mcTel.clear();

    await runFlow(
      flows,
      "J13.1 Consulting 320x568 & 844x390 (small mobile + mobile landscape) measure-ui audit across 6 routes",
      async () => {
        await auditRoutesAtViewport(mcPage, env.baseUrl, SEVEN_VIEWPORTS[0], "mc", "light", APP_ROUTES, screenshotDir, ["chat", "onboarding"]);
        await auditRoutesAtViewport(mcPage, env.baseUrl, SEVEN_VIEWPORTS[3], "mc", "light", APP_ROUTES, screenshotDir, ["chat", "exam"]);
        await mcTel.assertClean("J13.1 consulting 320x568 & 844x390");
      },
      { page: mcPage, screenshotDir },
    );

    await runFlow(
      flows,
      "J13.2 Consulting 390x844 (Light + Dark) measure-ui audit across 6 routes",
      async () => {
        await mcPage.setViewportSize({ width: 390, height: 844 });
        await applyTheme(mcPage, env.baseUrl, "light", true);
        await auditRoutesAtViewport(mcPage, env.baseUrl, SEVEN_VIEWPORTS[2], "mc", "light", APP_ROUTES, screenshotDir, ["chat", "library"]);
        await applyTheme(mcPage, env.baseUrl, "dark", true);
        await auditRoutesAtViewport(mcPage, env.baseUrl, SEVEN_VIEWPORTS[2], "mc", "dark", APP_ROUTES, screenshotDir, ["chat", "settings"]);
        await applyTheme(mcPage, env.baseUrl, "light", true);
        await mcTel.assertClean("J13.2 consulting 390x844 light+dark");
      },
      { page: mcPage, screenshotDir },
    );

    await runFlow(
      flows,
      "J13.3 Consulting 768x1024 & 1280x720 (tablet + short desktop) measure-ui audit across 6 routes",
      async () => {
        await auditRoutesAtViewport(mcPage, env.baseUrl, SEVEN_VIEWPORTS[4], "mc", "light", APP_ROUTES, screenshotDir, ["chat", "twin"]);
        await auditRoutesAtViewport(mcPage, env.baseUrl, SEVEN_VIEWPORTS[5], "mc", "light", APP_ROUTES, screenshotDir, ["chat", "exam"]);
        await mcTel.assertClean("J13.3 consulting 768x1024 & 1280x720");
      },
      { page: mcPage, screenshotDir },
    );

    await runFlow(
      flows,
      "J13.4 Consulting 1440x900 (Light + Dark) measure-ui audit across 6 routes",
      async () => {
        await mcPage.setViewportSize({ width: 1440, height: 900 });
        await applyTheme(mcPage, env.baseUrl, "light", false);
        await auditRoutesAtViewport(mcPage, env.baseUrl, SEVEN_VIEWPORTS[6], "mc", "light", APP_ROUTES, screenshotDir, ["chat", "library", "onboarding"]);
        await applyTheme(mcPage, env.baseUrl, "dark", false);
        await auditRoutesAtViewport(mcPage, env.baseUrl, SEVEN_VIEWPORTS[6], "mc", "dark", APP_ROUTES, screenshotDir, ["chat", "exam", "settings"]);
        await applyTheme(mcPage, env.baseUrl, "light", false);
        await mcTel.assertClean("J13.4 consulting 1440x900 light+dark");
      },
      { page: mcPage, screenshotDir },
    );
  } finally {
    await mcCtx.close();
  }

  // Part B: AI Engineering across all 7 viewports + Light/Dark on 390x844 & 1440x900
  const aiCtx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "zh-CN" });
  const aiPage = await aiCtx.newPage();
  const aiTel = await attachPageTelemetry(aiPage);

  try {
    await loginViaUi(aiPage, env.baseUrl, env.accounts.standard);
    aiTel.clear();

    await runFlow(
      flows,
      "J13.5 AI Engineering 320x568 & 844x390 measure-ui audit across 6 routes",
      async () => {
        await auditRoutesAtViewport(aiPage, env.baseUrl, SEVEN_VIEWPORTS[0], "ai", "light", APP_ROUTES, screenshotDir, ["chat", "settings"]);
        await auditRoutesAtViewport(aiPage, env.baseUrl, SEVEN_VIEWPORTS[3], "ai", "light", APP_ROUTES, screenshotDir, ["chat"]);
        await aiTel.assertClean("J13.5 AI 320x568 & 844x390");
      },
      { page: aiPage, screenshotDir },
    );

    await runFlow(
      flows,
      "J13.5b AI Engineering 360x680 Android real-device computed-style parity (/library, /library/podcasts, /settings)",
      async () => {
        await auditRoutesAtViewport(aiPage, env.baseUrl, SEVEN_VIEWPORTS[1], "ai", "light", APP_ROUTES, screenshotDir, ["library", "settings"]);
        await aiPage.setViewportSize({ width: 360, height: 680 });
        await aiPage.goto(`${env.baseUrl}/library`, { waitUntil: "networkidle" });
        await aiPage.locator('[data-testid="library-bento-home"]').waitFor({ state: "visible", timeout: 10_000 });
        const libReport = await measureUiInPage(aiPage, {
          targets: {
            assetGrid: ".cp-bento-asset-grid",
            row57: ".cp-bento-row-5-7",
            ragSettings: '[data-testid="bento-rag-settings-link"]',
            dueBtn: '[data-testid="library-curriculum-due-btn"]',
          },
        });
        assertMeasureUiClean(libReport, "J13.5b-360x680-library", {
          requirePresent: ["assetGrid", "row57", "ragSettings"],
          requireFivePointOwn: ["ragSettings"],
        });
        assert.equal(libReport.targets.assetGrid?.style?.gridCols, 2, "360px Android must keep 2x2 asset grid");
        assert.equal(libReport.targets.row57?.style?.gridCols, 2, "360px Android must keep 2-col memory+podcasts row");
        assert.equal(libReport.targets.ragSettings?.state, "inside", "Ghost RAG link must be visibly inside viewport");
        assert.deepEqual(libReport.targets.ragSettings?.style?.borders, [0, 0, 0, 0], "Ghost RAG link must have 0px borders");
        assert.equal(libReport.targets.ragSettings?.style?.boxShadow, undefined, "Ghost RAG link must stay borderless (no mobile-controls inset shadow)");
        if (libReport.targets.dueBtn?.state === "inside") {
          const borders = libReport.targets.dueBtn.style?.borders ?? [];
          assert.equal(borders[1], 0, "dueBtn must have 0px right border (no stub)");
          assert.equal(borders[3], 0, "dueBtn must have 0px left border (no stub)");
        }

        // Verify /library/podcasts unified mobile toggle + expand/collapse cycle
        await aiPage.goto(`${env.baseUrl}/library/podcasts`, { waitUntil: "networkidle" });
        await aiPage.locator('[data-testid="podcasts-pillar-workspace"]').waitFor({ state: "visible", timeout: 10_000 });
        const podReport = await measureUiInPage(aiPage, {
          targets: { synthToggle: '[data-testid="mobile-commute-synth-toggle"]' },
        });
        assertMeasureUiClean(podReport, "J13.5b-360x680-podcasts", {
          requirePresent: ["synthToggle"],
          requireFivePointOwn: ["synthToggle"],
        });
        const synthToggle = aiPage.locator('[data-testid="mobile-commute-synth-toggle"]');
        assert.equal(await synthToggle.getAttribute("aria-expanded"), "false");
        await synthToggle.click();
        await aiPage.locator('[data-testid="commute-topic-input"]').waitFor({ state: "visible", timeout: 6_000 });
        assert.equal(await synthToggle.getAttribute("aria-expanded"), "true");
        await synthToggle.click();
        await aiPage.locator('[data-testid="commute-topic-input"]').waitFor({ state: "hidden", timeout: 6_000 });
        assert.equal(await synthToggle.getAttribute("aria-expanded"), "false");

        // Verify /library/podcasts?compose=1 opens expanded and CAN be collapsed without snapping back
        await aiPage.goto(`${env.baseUrl}/library/podcasts?compose=1`, { waitUntil: "networkidle" });
        await aiPage.locator('[data-testid="commute-topic-input"]').waitFor({ state: "visible", timeout: 10_000 });
        await synthToggle.click();
        await aiPage.locator('[data-testid="commute-topic-input"]').waitFor({ state: "hidden", timeout: 6_000 });
        assert.equal(await synthToggle.getAttribute("aria-expanded"), "false", "?compose=1 must stay collapsed after toggle");

        await aiTel.assertClean("J13.5b AI 360x680 real-device parity");
      },
      { page: aiPage, screenshotDir },
    );

    await runFlow(
      flows,
      "J13.6 AI Engineering 390x844 (Light + Dark) measure-ui audit across 6 routes",
      async () => {
        await aiPage.setViewportSize({ width: 390, height: 844 });
        await applyTheme(aiPage, env.baseUrl, "light", true);
        await auditRoutesAtViewport(aiPage, env.baseUrl, SEVEN_VIEWPORTS[2], "ai", "light", APP_ROUTES, screenshotDir, ["chat"]);
        await applyTheme(aiPage, env.baseUrl, "dark", true);
        await auditRoutesAtViewport(aiPage, env.baseUrl, SEVEN_VIEWPORTS[2], "ai", "dark", APP_ROUTES, screenshotDir, ["chat"]);
        await applyTheme(aiPage, env.baseUrl, "light", true);
        await aiTel.assertClean("J13.6 AI 390x844 light+dark");
      },
      { page: aiPage, screenshotDir },
    );

    await runFlow(
      flows,
      "J13.7 AI Engineering 768x1024 & 1280x720 measure-ui audit across 6 routes",
      async () => {
        await auditRoutesAtViewport(aiPage, env.baseUrl, SEVEN_VIEWPORTS[4], "ai", "light", APP_ROUTES, screenshotDir, ["exam"]);
        await auditRoutesAtViewport(aiPage, env.baseUrl, SEVEN_VIEWPORTS[5], "ai", "light", APP_ROUTES, screenshotDir, ["library"]);
        await aiTel.assertClean("J13.7 AI 768x1024 & 1280x720");
      },
      { page: aiPage, screenshotDir },
    );

    await runFlow(
      flows,
      "J13.8 AI Engineering 1440x900 (Light + Dark) measure-ui audit across 6 routes",
      async () => {
        await aiPage.setViewportSize({ width: 1440, height: 900 });
        await applyTheme(aiPage, env.baseUrl, "light", false);
        await auditRoutesAtViewport(aiPage, env.baseUrl, SEVEN_VIEWPORTS[6], "ai", "light", APP_ROUTES, screenshotDir, ["chat", "onboarding"]);
        await applyTheme(aiPage, env.baseUrl, "dark", false);
        await auditRoutesAtViewport(aiPage, env.baseUrl, SEVEN_VIEWPORTS[6], "ai", "dark", APP_ROUTES, screenshotDir, ["twin", "settings"]);
        await applyTheme(aiPage, env.baseUrl, "light", false);
        await aiTel.assertClean("J13.8 AI 1440x900 light+dark");
      },
      { page: aiPage, screenshotDir },
    );

    await runFlow(
      flows,
      "J13.9 /register?switch_track=1&pack=management-consulting across ALL 7 viewports (zero overflow & unoccluded controls)",
      async () => {
        for (const vp of SEVEN_VIEWPORTS) {
          await aiPage.setViewportSize({ width: vp.width, height: vp.height });
          await aiPage.goto(`${env.baseUrl}/register?switch_track=1&pack=management-consulting`, {
            waitUntil: "networkidle",
          });
          await aiPage.locator('[data-testid="cp-register-step-1"]').waitFor({ state: "visible", timeout: 10_000 });
          await aiPage.waitForTimeout(100);
          const report = await measureUiInPage(aiPage, {
            targets: {
              mcPill: '[data-testid="register-pack-management-consulting"]',
              username: "#cp-auth-username",
              submitBtn: 'form button[type="submit"]',
            },
          });
          assertMeasureUiClean(report, `J13.9 register-switch-track-${vp.key}`, {
            requirePresent: ["mcPill", "username", "submitBtn"],
            requireFivePointOwn: vp.height >= 500 ? ["mcPill", "username"] : ["mcPill"],
          });
          assert.equal(
            await aiPage.locator('[data-testid="register-pack-management-consulting"]').getAttribute("aria-checked"),
            "true",
            `Expected management-consulting pre-selected at ${vp.key}`,
          );
          if (vp.key === "320x568" || vp.key === "844x390" || vp.key === "1440x900") {
            await saveAuditScreenshot(aiPage, screenshotDir, `j13_register_switch_${vp.key}.png`);
          }
        }
        await aiTel.assertClean("J13.9 register switch-track 6 viewports");
      },
      { page: aiPage, screenshotDir },
    );
  } finally {
    await aiCtx.close();
  }

  return { journey: "13-responsive-measure-ui-6-viewports", ok: true, flows };
}
