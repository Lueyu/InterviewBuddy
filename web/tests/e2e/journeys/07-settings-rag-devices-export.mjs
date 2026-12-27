import assert from "node:assert/strict";
import fs from "node:fs";
import {
  attachPageTelemetry,
  loginViaUi,
  runFlow,
  saveAuditScreenshot,
} from "../helpers/fullstack-helpers.mjs";

export async function runJourney07({ browser, env, screenshotDir }) {
  const flows = [];
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    locale: "zh-CN",
    acceptDownloads: true,
  });
  const page = await context.newPage();
  const telemetry = await attachPageTelemetry(page);

  try {
    await loginViaUi(page, env.baseUrl, env.accounts.developer);
    telemetry.clear();

    await runFlow(
      flows,
      "J7.1 Navigate /settings and switch across Models, Devices & Account tabs",
      async () => {
        await page.locator('[data-testid="cp-account-profile-trigger"]').click();
        await page.locator('[data-testid="settings-two-level-layout"]').waitFor({ state: "visible", timeout: 10_000 });
        await page.locator('[data-testid="settings-panel-models"]').waitFor({ state: "visible", timeout: 10_000 });

        await page.locator('[data-testid="settings-tab-devices"]').click();
        await page.locator('[data-testid="devices-panel"]').waitFor({ state: "visible", timeout: 10_000 });

        await page.locator('[data-testid="settings-tab-account"]').click();
        await page.locator('[data-testid="settings-panel-account"]').waitFor({ state: "visible", timeout: 10_000 });
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J7.2 Deep-link /settings?tab=models&focus=rag verifies scroll & data-focused='true'",
      async () => {
        await page.goto(`${env.baseUrl}/settings?tab=models&focus=rag`, { waitUntil: "networkidle" });
        const ragSection = page.locator('#rag[data-focused="true"], [data-testid="rag-settings-section"][data-focused="true"], [data-testid="rag-settings-cloud-readonly"][data-focused="true"]').first();
        await ragSection.waitFor({ state: "visible", timeout: 12_000 });
        const focusedAttr = await ragSection.getAttribute("data-focused");
        assert.equal(focusedAttr, "true", `Expected RAG section data-focused='true', got ${focusedAttr}`);
        await saveAuditScreenshot(page, screenshotDir, "j07_settings_rag_focused.png");
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J7.3 Devices & Cloud Source Policy opt-in card renders & toggle persists across reload",
      async () => {
        await page.goto(`${env.baseUrl}/settings?tab=devices`, { waitUntil: "networkidle" });
        const policyCard = page.locator('[data-testid="cloud-source-policy-card"]');
        await policyCard.waitFor({ state: "visible", timeout: 10_000 });

        const toggle = policyCard.locator('[data-testid="cloud-source-policy-toggle"]');
        await toggle.waitFor({ state: "visible", timeout: 10_000 });
        const initialChecked = await toggle.isChecked();
        await policyCard.locator('[data-testid="cloud-source-policy-toggle-wrap"]').click();

        await page.waitForFunction(
          (expected) => {
            const el = document.querySelector('[data-testid="cloud-source-policy-toggle"]');
            if (!el) return false;
            return "checked" in el ? el.checked === expected : el.getAttribute("aria-checked") === String(expected);
          },
          !initialChecked,
          { timeout: 10_000 },
        );

        // Reload and verify DB persistence
        await page.reload({ waitUntil: "networkidle" });
        const reloadedToggle = page.locator('[data-testid="cloud-source-policy-toggle"]');
        await reloadedToggle.waitFor({ state: "visible", timeout: 10_000 });
        assert.equal(
          await reloadedToggle.isChecked(),
          !initialChecked,
          "Cloud source policy opt-in toggle did not persist after reload!",
        );

        // Toggle back to clean default state
        await page.locator('[data-testid="cloud-source-policy-toggle-wrap"]').click();
        await page.waitForFunction(
          (expected) => {
            const el = document.querySelector('[data-testid="cloud-source-policy-toggle"]');
            if (!el) return false;
            return "checked" in el ? el.checked === expected : el.getAttribute("aria-checked") === String(expected);
          },
          initialChecked,
          { timeout: 10_000 },
        );
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J7.4 Workspace data export triggers valid JSON download with zero crash",
      async () => {
        await page.goto(`${env.baseUrl}/settings?tab=account`, { waitUntil: "networkidle" });
        const exportBtn = page.locator('button:has-text("导出个人数据")').first();
        await exportBtn.waitFor({ state: "visible", timeout: 10_000 });

        const [download] = await Promise.all([
          page.waitForEvent("download", { timeout: 20_000 }),
          exportBtn.click(),
        ]);
        const suggested = download.suggestedFilename();
        assert.match(suggested, /\.json$/i, `Expected .json export filename, got ${suggested}`);
        const filePath = await download.path();
        assert.ok(filePath, "Download path was empty");
        const raw = fs.readFileSync(filePath, "utf8");
        const parsed = JSON.parse(raw);
        assert.ok(parsed && typeof parsed === "object", "Exported workspace backup is not valid JSON object");
        assert.equal(
          parsed.workspace?.slug,
          "personal",
          `Expected exported workspace.slug === "personal", got ${JSON.stringify(parsed.workspace)}`,
        );
        assert.ok(
          typeof parsed.exported_at === "string" && parsed.exported_at.length > 0,
          "Expected non-empty exported_at timestamp",
        );
        assert.ok(
          Array.isArray(parsed.memory) && parsed.memory.length >= 2,
          `Expected exported memory array with >= 2 items, got ${Array.isArray(parsed.memory) ? parsed.memory.length : typeof parsed.memory}`,
        );
        assert.ok(
          Array.isArray(parsed.exams) && parsed.exams.length >= 1,
          `Expected exported exams array with >= 1 item, got ${Array.isArray(parsed.exams) ? parsed.exams.length : typeof parsed.exams}`,
        );

        await telemetry.assertClean("J7 settings, RAG focus, cloud policy & JSON export");
      },
      { page, screenshotDir },
    );

    return { journey: "07-settings-rag-devices-export", ok: true, flows };
  } finally {
    await context.close();
  }
}
