import assert from "node:assert/strict";
import {
  attachPageTelemetry,
  loginViaUi,
  runFlow,
  saveAuditScreenshot,
} from "../helpers/fullstack-helpers.mjs";
import { assertMeasureUiClean, measureUiInPage } from "../helpers/measureUiProbe.mjs";

const FIFTEEN_LINE_DRAFT = Array.from(
  { length: 15 },
  (_, idx) => `第 ${idx + 1} 行长文本草稿：对比 Hybrid RAG 检索中 BM25 词法召回与稠密向量召回在 RRF(k=60) 融合与 Cross-Encoder 精排中的延迟预算权衡。`,
).join("\n");

export async function runJourney12({ browser, env, screenshotDir }) {
  const flows = [];
  const context = await browser.newContext({
    viewport: { width: 1280, height: 720 },
    locale: "zh-CN",
  });
  const page = await context.newPage();
  const telemetry = await attachPageTelemetry(page);

  try {
    await runFlow(
      flows,
      "J12.1 Invalid login & registration validation show friendly errors and recover cleanly",
      async () => {
        // 1) Invalid registration validation (short username, then mismatched password on step 2)
        await page.goto(`${env.baseUrl}/register`, { waitUntil: "networkidle" });
        await page.locator('[data-testid="cp-register-step-1"]').waitFor({ state: "visible", timeout: 10_000 });
        await page.locator("#cp-auth-username").fill("ab");
        await page.locator('form button[type="submit"]').first().click();

        const regAlert = page.locator('[role="alert"], .cp-auth-alert, .cp-auth-error').first();
        await regAlert.waitFor({ state: "visible", timeout: 8_000 });
        assert.ok(((await regAlert.textContent()) || "").includes("3"), "Expected username length validation message");

        // Fix username -> advance to step 2 -> enter mismatched passwords
        await page.locator("#cp-auth-username").fill(`e2e_val_${Date.now().toString(36).slice(-4)}`);
        await page.locator('form button[type="submit"]').first().click();
        const pwds = page.locator('input[type="password"]');
        await pwds.first().waitFor({ state: "visible", timeout: 8_000 });
        await pwds.nth(0).fill("ValidPass123!@#");
        await pwds.nth(1).fill("MismatchPass999!");
        await page.locator('form button[type="submit"]').first().click();

        await regAlert.waitFor({ state: "visible", timeout: 8_000 });
        assert.match((await regAlert.textContent()) || "", /不一致|match/i, "Expected password mismatch alert");

        // 2) Invalid login -> friendly error -> recover with valid credentials
        await page.goto(`${env.baseUrl}/login`, { waitUntil: "networkidle" });
        await page.locator("#cp-auth-username").fill(env.accounts.developer.username);
        await page.locator("#cp-auth-password").fill("DefinitelyWrongPass999!");
        await page.locator('form button[type="submit"]').first().click();

        const loginAlert = page.locator('[role="alert"], .cp-auth-alert, .cp-auth-error').first();
        await loginAlert.waitFor({ state: "visible", timeout: 10_000 });
        assert.ok(((await loginAlert.textContent()) || "").trim().length > 0, "Expected friendly wrong-password error");

        // Recover cleanly via real login
        await loginViaUi(page, env.baseUrl, env.accounts.developer);
        await telemetry.assertClean("J12.1 invalid login/register recovery", {
          allowHttp: [(e) => e.status === 401 && e.url.includes("/api/v1/auth/login")],
          allowConsolePatterns: [/401|Unauthorized|Failed to load resource/i],
        });
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J12.2 Long 15-line draft paste & clear on 844x390 (mobile landscape): composer <= 38%, thread >= 3 lines, send clickable",
      async () => {
        telemetry.clear();
        await page.setViewportSize({ width: 844, height: 390 });
        await page.goto(`${env.baseUrl}/chat/${env.seeded.chatSessionId}`, { waitUntil: "networkidle" });
        await page.locator(".ia-chat-assistant").first().waitFor({ state: "visible", timeout: 10_000 });

        const composer = page.locator("textarea.ia-composer-input");
        await composer.waitFor({ state: "visible", timeout: 10_000 });

        const before = await measureUiInPage(page, {
          composerSelector: ".ia-chat-composer-box, .ia-chat-composer",
          threadSelector: ".ia-chat-thread, .ia-chat-scroll",
          targets: {
            composer: "textarea.ia-composer-input",
            sendBtn: 'button.ia-chat-send[type="submit"]',
          },
        });
        assertMeasureUiClean(before, "J12.2 844x390 before paste");

        // Paste 15 lines
        await composer.click();
        await composer.fill(FIFTEEN_LINE_DRAFT);
        await page.waitForTimeout(150);

        const pasted = await measureUiInPage(page, {
          composerSelector: ".ia-chat-composer-box, .ia-chat-composer",
          threadSelector: ".ia-chat-thread, .ia-chat-scroll",
          targets: {
            composer: "textarea.ia-composer-input",
            sendBtn: 'button.ia-chat-send[type="submit"]',
          },
        });
        assertMeasureUiClean(pasted, "J12.2 844x390 15-line draft", {
          maxComposerRatio: 0.38,
          minThreadLines: 3,
          requireFivePointOwn: ["sendBtn"],
        });
        await saveAuditScreenshot(page, screenshotDir, "j12_composer_15lines_844x390.png");

        // Clear and verify restoration to compact height
        await composer.fill("");
        await page.waitForTimeout(150);
        const cleared = await measureUiInPage(page, {
          composerSelector: ".ia-chat-composer-box, .ia-chat-composer",
          targets: { composer: "textarea.ia-composer-input" },
        });
        assertMeasureUiClean(cleared, "J12.2 844x390 after clear");
        assert.ok(
          cleared.composerMetrics.heightPx <= before.composerMetrics.heightPx + 8,
          `Expected cleared 844x390 composer height (${cleared.composerMetrics.heightPx}px) to restore near baseline (${before.composerMetrics.heightPx}px)`,
        );
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J12.3 Long 15-line draft paste & clear on 1280x720 (short desktop): composer <= 38%, thread >= 3 lines, send clickable",
      async () => {
        await page.setViewportSize({ width: 1280, height: 720 });
        await page.goto(`${env.baseUrl}/chat/${env.seeded.chatSessionId}`, { waitUntil: "networkidle" });
        await page.locator(".ia-chat-assistant").first().waitFor({ state: "visible", timeout: 10_000 });

        const composer = page.locator("textarea.ia-composer-input");
        await composer.waitFor({ state: "visible", timeout: 10_000 });

        const before = await measureUiInPage(page, {
          composerSelector: ".ia-chat-composer-box, .ia-chat-composer",
          threadSelector: ".ia-chat-thread, .ia-chat-scroll",
          targets: {
            composer: "textarea.ia-composer-input",
            sendBtn: 'button.ia-chat-send[type="submit"]',
          },
        });
        assertMeasureUiClean(before, "J12.3 1280x720 before paste");

        await composer.click();
        await composer.fill(FIFTEEN_LINE_DRAFT);
        await page.waitForTimeout(150);

        const pasted = await measureUiInPage(page, {
          composerSelector: ".ia-chat-composer-box, .ia-chat-composer",
          threadSelector: ".ia-chat-thread, .ia-chat-scroll",
          targets: {
            composer: "textarea.ia-composer-input",
            sendBtn: 'button.ia-chat-send[type="submit"]',
          },
        });
        assertMeasureUiClean(pasted, "J12.3 1280x720 15-line draft", {
          maxComposerRatio: 0.38,
          minThreadLines: 3,
          requireFivePointOwn: ["sendBtn"],
        });
        await saveAuditScreenshot(page, screenshotDir, "j12_composer_15lines_1280x720.png");

        await composer.fill("");
        await page.waitForTimeout(150);
        const cleared = await measureUiInPage(page, {
          composerSelector: ".ia-chat-composer-box, .ia-chat-composer",
          targets: { composer: "textarea.ia-composer-input" },
        });
        assertMeasureUiClean(cleared, "J12.3 1280x720 after clear");
        assert.ok(
          cleared.composerMetrics.heightPx <= before.composerMetrics.heightPx + 8,
          `Expected cleared 1280x720 composer height (${cleared.composerMetrics.heightPx}px) to restore near baseline (${before.composerMetrics.heightPx}px)`,
        );
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J12.4 Keyboard-only navigation: Ctrl+K CommandPalette -> /library via Enter, Escape closes, visible focus rings",
      async () => {
        await page.setViewportSize({ width: 1440, height: 900 });
        await page.goto(`${env.baseUrl}/chat`, { waitUntil: "networkidle" });

        // Open CommandPalette with keyboard shortcut, navigate to /library via Enter
        await page.keyboard.press("ControlOrMeta+KeyK");
        const dialog = page.locator('[role="dialog"][aria-modal="true"]').first();
        await dialog.waitFor({ state: "visible", timeout: 8_000 });
        const input = dialog.locator("input").first();
        await input.fill("资料库");
        await dialog.locator('[role="option"]', { hasText: "资料库" }).first().waitFor({ state: "visible", timeout: 8_000 });
        await input.press("Enter");
        await page.waitForURL(/\/library/, { timeout: 10_000 });
        await page.locator('[data-testid="library-bento-home"]').waitFor({ state: "visible", timeout: 10_000 });

        // Open CommandPalette again and verify Escape closes it cleanly
        await page.keyboard.press("ControlOrMeta+KeyK");
        await dialog.waitFor({ state: "visible", timeout: 8_000 });
        await page.keyboard.press("Escape");
        await dialog.waitFor({ state: "hidden", timeout: 8_000 });

        // Keyboard Tab focus ring visibility check on primary nav controls (require outline or box-shadow, not static border)
        await page.locator('[data-testid="hub-nav-chat"]').focus();
        const beforeFocus = await page.evaluate(() => {
          const el = document.querySelector('[data-testid="hub-nav-exam"]');
          if (!el) return null;
          const st = getComputedStyle(el);
          return { outlineStyle: st.outlineStyle, outlineWidth: st.outlineWidth, boxShadow: st.boxShadow };
        });
        await page.keyboard.press("Tab");
        const focusAudit = await page.evaluate((prev) => {
          const active = document.activeElement;
          if (!active || active === document.body) return { focused: false };
          const st = getComputedStyle(active);
          const hasOutline = st.outlineStyle !== "none" && parseFloat(st.outlineWidth) > 0;
          const hasShadow = st.boxShadow !== "none" && st.boxShadow.trim().length > 0;
          const changedFromUnfocused = prev
            ? st.outlineStyle !== prev.outlineStyle || st.outlineWidth !== prev.outlineWidth || st.boxShadow !== prev.boxShadow
            : true;
          return {
            focused: true,
            tag: active.tagName.toLowerCase(),
            outlineStyle: st.outlineStyle,
            outlineWidth: st.outlineWidth,
            boxShadow: st.boxShadow,
            hasVisibleIndicator: hasOutline || hasShadow,
            changedFromUnfocused,
          };
        }, beforeFocus);
        assert.equal(focusAudit.focused, true, "Keyboard Tab must move focus onto an interactive element");
        assert.equal(
          focusAudit.hasVisibleIndicator,
          true,
          `Focused element lacks visible focus ring (outline or box-shadow): ${JSON.stringify(focusAudit)}`,
        );
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J12.5 200% Zoom usability check (640x450 viewport): zero horizontal overflow & clickable primary controls",
      async () => {
        await page.setViewportSize({ width: 640, height: 450 });
        const zoomRoutes = [
          { path: "/chat", targets: { composer: "textarea.ia-composer-input", sendBtn: 'button.ia-chat-send[type="submit"]' } },
          { path: "/exam", targets: { stage: '[data-testid="hub-exam-stage"]' } },
          { path: "/library", targets: { importCta: '[data-testid="bento-import-materials-cta"]' } },
          { path: "/settings", targets: { modelsTab: '[data-testid="settings-tab-models"]' } },
        ];
        for (const zr of zoomRoutes) {
          await page.goto(`${env.baseUrl}${zr.path}`, { waitUntil: "networkidle" });
          await page.waitForTimeout(150);
          const report = await measureUiInPage(page, { targets: zr.targets });
          assertMeasureUiClean(report, `J12.5 200%-zoom-640x450 ${zr.path}`);
        }
        await saveAuditScreenshot(page, screenshotDir, "j12_zoom_200pct_640x450_settings.png");
        await telemetry.assertClean("J12 usability, error recovery & a11y");
      },
      { page, screenshotDir },
    );

    return { journey: "12-usability-error-recovery-and-a11y", ok: true, flows };
  } finally {
    await context.close();
  }
}
