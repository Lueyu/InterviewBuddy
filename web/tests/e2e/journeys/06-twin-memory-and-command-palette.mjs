import assert from "node:assert/strict";
import {
  attachPageTelemetry,
  loginViaUi,
  runFlow,
  saveAuditScreenshot,
} from "../helpers/fullstack-helpers.mjs";

export async function runJourney06({ browser, env, screenshotDir }) {
  const flows = [];
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    locale: "zh-CN",
  });
  const page = await context.newPage();
  const telemetry = await attachPageTelemetry(page);

  const createdContent = `E2E_MEM_ADD_${Date.now()}：熟悉 MCP 协议边界与 ReAct 多代理预算隔离。`;
  const editedContent = `E2E_MEM_EDIT_${Date.now()}：已升级为多代理并发信号量背压与 25% 主代理综合预留。`;

  try {
    await loginViaUi(page, env.baseUrl, env.accounts.developer);
    telemetry.clear();

    await runFlow(
      flows,
      "J6.1 Navigate /twin, inspect overview/competency radar and switch to Memory tab",
      async () => {
        await page.locator('[data-testid="hub-nav-twin"]').click();
        await page.locator('[data-testid="hub-twin-profile"]').waitFor({ state: "visible", timeout: 10_000 });
        await page.locator('[data-testid="twin-overview-tab"]').waitFor({ state: "visible", timeout: 10_000 });
        await saveAuditScreenshot(page, screenshotDir, "j06_twin_overview.png");

        await page.locator('[data-testid="twin-tab-memory"]').click();
        await page.locator('[data-testid="twin-memory-tab"]').waitFor({ state: "visible", timeout: 10_000 });
        await page.locator('[data-testid="twin-core-dossier"]').waitFor({ state: "visible", timeout: 10_000 });
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J6.2 Add, reload-verify, edit, reload-verify, and delete a real MemoryItem",
      async () => {
        // Add new memory item
        await page.locator('[data-testid="core-dossier-add-btn"]').click();
        await page.locator('[data-testid="core-dossier-add-form"]').waitFor({ state: "visible", timeout: 8_000 });
        await page.locator('[data-testid="core-dossier-add-input"]').fill(createdContent);
        await page.locator('[data-testid="core-dossier-add-submit"]').click();

        await page.waitForFunction(
          (needle) => (document.querySelector('[data-testid="twin-core-dossier"]')?.textContent || "").includes(needle),
          createdContent,
          { timeout: 10_000 },
        );

        // Reload and verify add persisted in PostgreSQL
        await page.reload({ waitUntil: "networkidle" });
        await page.locator('[data-testid="twin-tab-memory"]').click();
        await page.locator('[data-testid="twin-core-dossier"]').waitFor({ state: "visible", timeout: 10_000 });
        const row = page.locator('[data-testid^="core-dossier-row-"]', { hasText: createdContent }).first();
        await row.waitFor({ state: "visible", timeout: 10_000 });
        const rowTestId = await row.getAttribute("data-testid");
        const memId = rowTestId?.replace("core-dossier-row-", "");
        assert.ok(memId, `Could not parse memory id from ${rowTestId}`);

        // Edit the memory item
        await page.locator(`[data-testid="core-fact-edit-${memId}"]`).click();
        const editInput = page.locator(`[data-testid="core-fact-input-${memId}"]`);
        await editInput.waitFor({ state: "visible", timeout: 8_000 });
        await editInput.fill(editedContent);
        await page.locator(`[data-testid="core-fact-save-${memId}"]`).click();

        await page.waitForFunction(
          (needle) => (document.querySelector('[data-testid="twin-core-dossier"]')?.textContent || "").includes(needle),
          editedContent,
          { timeout: 10_000 },
        );

        // Reload and verify edit persisted in PostgreSQL
        await page.reload({ waitUntil: "networkidle" });
        await page.locator('[data-testid="twin-tab-memory"]').click();
        const editedRow = page.locator('[data-testid^="core-dossier-row-"]', { hasText: editedContent }).first();
        await editedRow.waitFor({ state: "visible", timeout: 10_000 });
        const editedId = (await editedRow.getAttribute("data-testid"))?.replace("core-dossier-row-", "");
        assert.ok(editedId, "Missing edited memory row id");

        // Delete the memory item (2-step inline confirmation)
        await page.locator(`[data-testid="core-fact-delete-${editedId}"]`).click();
        const inlineConfirmBtn = page.locator(`[data-testid="core-fact-delete-confirm-${editedId}"]`);
        if (await inlineConfirmBtn.isVisible().catch(() => false)) {
          await inlineConfirmBtn.click();
        } else {
          const confirmBtn = page.locator('[role="dialog"] button:has-text("确认"), [role="dialog"] button:has-text("删除")').first();
          if (await confirmBtn.isVisible().catch(() => false)) {
            await confirmBtn.click();
          }
        }
        await page.waitForFunction(
          (needle) => !(document.querySelector('[data-testid="twin-core-dossier"]')?.textContent || "").includes(needle),
          editedContent,
          { timeout: 10_000 },
        );

        // Reload and verify deletion persisted
        await page.reload({ waitUntil: "networkidle" });
        await page.locator('[data-testid="twin-tab-memory"]').click();
        await page.locator('[data-testid="twin-core-dossier"]').waitFor({ state: "visible", timeout: 10_000 });
        const finalDossierText = (await page.locator('[data-testid="twin-core-dossier"]').textContent()) || "";
        assert.ok(!finalDossierText.includes(editedContent), "Deleted memory item reappeared after reload!");
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J6.3 Open CommandPalette (Ctrl+K), search & jump to Library -> Settings -> Chat",
      async () => {
        const jumpViaPalette = async (queryText, expectedUrlRe) => {
          await page.keyboard.press("ControlOrMeta+KeyK");
          const dialog = page.locator('[role="dialog"][aria-modal="true"]').first();
          await dialog.waitFor({ state: "visible", timeout: 8_000 });
          const input = dialog.locator("input").first();
          await input.fill(queryText);
          // Wait for search option to appear
          await dialog.locator('[role="option"]').first().waitFor({ state: "visible", timeout: 8_000 });
          await input.press("Enter");
          await page.waitForURL(expectedUrlRe, { timeout: 10_000 });
        };

        // Direct /library hub quick command added in Wave 5B, plus Settings & Chat quick commands.
        await jumpViaPalette("资料库与题库", /\/library/);
        await jumpViaPalette("本地设备", /\/settings/);
        await jumpViaPalette("新建对话", /\/chat/);
        await telemetry.assertClean("J6 twin memory CRUD & CommandPalette");
      },
      { page, screenshotDir },
    );

    return { journey: "06-twin-memory-and-command-palette", ok: true, flows };
  } finally {
    await context.close();
  }
}
