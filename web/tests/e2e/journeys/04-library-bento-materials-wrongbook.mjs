import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {
  attachPageTelemetry,
  loginViaUi,
  runFlow,
  saveAuditScreenshot,
} from "../helpers/fullstack-helpers.mjs";

const RAW_INTERNAL_ENUMS = [
  "single_choice",
  "multi_choice",
  "fill_blank",
  "spot_bug",
  "case_proposal",
  "senior_3_5",
  "USER_PRIVATE",
  "PUBLIC_LICENSED",
];

export async function runJourney04({ browser, env, screenshotDir }) {
  const flows = [];
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    locale: "zh-CN",
  });
  const page = await context.newPage();
  const telemetry = await attachPageTelemetry(page);

  const tmpMdDir = fs.mkdtempSync(path.join(os.tmpdir(), "ib-e2e-md-"));
  const mdFile = path.join(tmpMdDir, "e2e-hybrid-rag-guide.md");
  fs.writeFileSync(
    mdFile,
    [
      "# E2E Hybrid RAG 实战笔记",
      "",
      "## 召回与融合",
      "- BM25 词法检索保障专有名词精确召回",
      "- Dense 向量检索保障语义泛化",
      "- RRF(k=60) 倒数秩融合避免分数尺度不一致",
      "- Cross-Encoder 精排控制 Top-K 延迟预算",
    ].join("\n"),
    "utf8",
  );

  try {
    await loginViaUi(page, env.baseUrl, env.accounts.developer);
    telemetry.clear();

    await runFlow(
      flows,
      "J4.1 Navigate Library 4-pillar Bento Hub, wait for hydrated counts, and enter Materials",
      async () => {
        await page.locator('[data-testid="hub-nav-library"]').click();
        await page.locator('[data-testid="library-bento-home"]').waitFor({ state: "visible", timeout: 10_000 });
        await page.locator('[data-testid="bento-card-materials"]').waitFor({ state: "visible", timeout: 8_000 });
        await page.locator('[data-testid="bento-card-questions"]').waitFor({ state: "visible", timeout: 8_000 });
        await page.locator('[data-testid="bento-card-memory"]').waitFor({ state: "visible", timeout: 8_000 });
        await page.locator('[data-testid="bento-card-podcasts"]').waitFor({ state: "visible", timeout: 8_000 });

        // Wait for Bento Hub summary counts to hydrate before screenshotting
        await page.waitForFunction(
          () => {
            const pill = document.querySelector('[data-testid="bento-rag-ready-pill"]')?.textContent || "";
            const qCard = document.querySelector('[data-testid="bento-card-questions"]')?.textContent || "";
            const readyMatch = pill.match(/(\d+)\s*份/);
            const readyCount = readyMatch ? Number(readyMatch[1]) : 0;
            return readyCount > 0 && !pill.includes("0 份就绪") && !qCard.includes("- 题");
          },
          { timeout: 15_000 },
        );
        await saveAuditScreenshot(page, screenshotDir, "j04_library_bento_hub.png");

        // Click into Materials via Bento card
        await page.locator('[data-testid="bento-asset-docs"]').click();
        await page.locator('[data-testid="materials-hub-header"]').waitFor({ state: "visible", timeout: 10_000 });
        await page.locator('[data-testid="materials-tab-docs"]').waitFor({ state: "visible", timeout: 8_000 });
        await page.locator('[data-testid="materials-tab-notes"]').waitFor({ state: "visible", timeout: 8_000 });
        await page.locator('[data-testid="materials-tab-jds"]').waitFor({ state: "visible", timeout: 8_000 });
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J4.2 Upload real .md study material via <input type='file'> and verify READY ingest & persistence",
      async () => {
        const fileInput = page.locator('.cp-kb-panel input[type="file"]').first();
        await fileInput.setInputFiles(mdFile);

        // Wait strictly for real READY status or open-doc button (never accept generic category label!)
        await page.waitForFunction(
          () => {
            const panel = document.querySelector(".cp-kb-panel");
            if (!panel) return false;
            const text = panel.textContent || "";
            const hasDoc = text.includes("e2e-hybrid-rag-guide");
            const isReady = text.includes("准备就绪") || Boolean(panel.querySelector('[data-testid^="kb-open-doc-"]'));
            return hasDoc && isReady;
          },
          { timeout: 25_000 },
        );
        assert.equal(
          await page.locator(".cp-kb-panel .is-failed").count(),
          0,
          "Uploaded .md document must not render .is-failed ingest status",
        );

        await page.reload({ waitUntil: "networkidle" });
        await page.waitForFunction(
          () => {
            const panel = document.querySelector(".cp-kb-panel");
            if (!panel) return false;
            const text = panel.textContent || "";
            return (
              text.includes("e2e-hybrid-rag-guide") &&
              (text.includes("准备就绪") || Boolean(panel.querySelector('[data-testid^="kb-open-doc-"]')))
            );
          },
          { timeout: 15_000 },
        );
        assert.equal(await page.locator(".cp-kb-panel .is-failed").count(), 0);
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J4.3 Inspect Notes & Shortlisted JDs tabs in Materials",
      async () => {
        await page.locator('[data-testid="materials-tab-notes"]').click();
        await page.locator('[data-testid="open-curriculum-import-btn"]').waitFor({ state: "visible", timeout: 10_000 });

        await page.locator('[data-testid="materials-tab-jds"]').click();
        const jdPanel = page.locator('[data-testid="shortlisted-jds-panel"]');
        await jdPanel.waitFor({ state: "visible", timeout: 10_000 });
        await page.waitForFunction(
          () => {
            const el = document.querySelector('[data-testid="shortlisted-jds-panel"]');
            return Boolean(
              el &&
                !(el.textContent || "").includes("正在加载") &&
                !el.querySelector('[aria-busy="true"]'),
            );
          },
          { timeout: 12_000 },
        );
        const jdText = (await jdPanel.textContent()) || "";
        assert.ok(jdText.includes("星辰 AI 实验室"), `Seeded JD missing in ShortlistedJdsPanel: ${jdText}`);
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J4.4 Open Wrong Book, verify filter transitions & assert zero raw internal enums",
      async () => {
        await page.goto(`${env.baseUrl}/library/questions`, { waitUntil: "networkidle" });
        await page.locator('[data-testid="questions-tab-wrong"]').click();
        const wbPanel = page.locator('[data-testid="wrong-book-panel"]');
        await wbPanel.waitFor({ state: "visible", timeout: 10_000 });
        await wbPanel.locator('[data-testid="wrong-book-list"]').waitFor({ state: "visible", timeout: 10_000 });

        const wbText = (await wbPanel.textContent()) || "";
        assert.ok(
          wbText.includes("Hybrid RAG"),
          `Expected seeded wrong questions in Wrong Book, got: ${wbText.slice(0, 300)}`,
        );
        for (const rawEnum of RAW_INTERNAL_ENUMS) {
          assert.ok(
            !wbText.includes(rawEnum),
            `Raw internal enum "${rawEnum}" leaked into Wrong Book UI!`,
          );
        }

        // Toggle filter to resolved and strictly assert unresolved seeded items disappear
        await wbPanel.locator('[data-testid="wrong-book-filter-resolved"]').click();
        await page.waitForFunction(
          () => {
            const panel = document.querySelector('[data-testid="wrong-book-panel"]');
            return Boolean(panel && !(panel.textContent || "").includes("Hybrid RAG"));
          },
          { timeout: 10_000 },
        );

        // Toggle back to unresolved and verify items return
        await wbPanel.locator('[data-testid="wrong-book-filter-unresolved"]').click();
        await page.waitForFunction(
          () => {
            const panel = document.querySelector('[data-testid="wrong-book-panel"]');
            return Boolean(panel && (panel.textContent || "").includes("Hybrid RAG"));
          },
          { timeout: 10_000 },
        );
        await saveAuditScreenshot(page, screenshotDir, "j04_wrong_book.png");
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J4.5 Open Podcasts pillar view and verify seeded episode renders cleanly",
      async () => {
        await page.goto(`${env.baseUrl}/library/podcasts`, { waitUntil: "networkidle" });
        const podWs = page.locator('[data-testid="podcasts-pillar-workspace"]');
        await podWs.waitFor({ state: "visible", timeout: 10_000 });
        const podText = (await podWs.textContent()) || "";
        assert.ok(
          podText.includes("EP01") || podText.includes("Hybrid RAG"),
          `Seeded podcast episode missing in Podcasts view: ${podText.slice(0, 300)}`,
        );
        await telemetry.assertClean("J4 library bento, upload, wrong book, JDs & podcasts");
      },
      { page, screenshotDir },
    );

    return { journey: "04-library-bento-materials-wrongbook", ok: true, flows };
  } finally {
    fs.rmSync(tmpMdDir, { recursive: true, force: true });
    await context.close();
  }
}
