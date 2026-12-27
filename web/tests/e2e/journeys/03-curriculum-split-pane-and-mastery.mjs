import assert from "node:assert/strict";
import {
  assertNoBrokenMedia,
  assertNoHorizontalOverflow,
  attachPageTelemetry,
  loginViaUi,
  runFlow,
  saveAuditScreenshot,
} from "../helpers/fullstack-helpers.mjs";

export async function runJourney03({ browser, env, screenshotDir }) {
  const flows = [];
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    locale: "zh-CN",
  });
  const page = await context.newPage();
  const telemetry = await attachPageTelemetry(page);

  const importedLessonJson = JSON.stringify({
    items: [
      {
        external_key: "e2e-ui-imported-lesson-03",
        title: "03 · E2E 界面导入精讲：Context Caching 与前缀稳定性",
        domain_id: "rag",
        topic_id: "prefix_cache",
        order_no: 3,
        body_markdown: [
          "## 前缀缓存核心原理 {#sec_prefix_cache}",
          "",
          "保持系统提示词与常量工具集字节一致，动态遥测仅追加在消息尾注，可大幅提升 KV-Cache 命中率。",
          "",
          "```mermaid",
          "flowchart LR",
          "  S[Static System Prompt] --> T[Constant Tools]",
          "  T --> D[Dynamic Turn Footer]",
          "```",
        ].join("\n"),
        cards: [
          {
            external_card_key: "e2e-ui-card-cache-1",
            question: "如何避免动态设备状态破坏 LLM Prefix KV-Cache 命中？",
            answer: "工具集保持会话级常量，实时遥测仅注入每轮动态尾注。",
            knowledge_point: "Prefix KV-Cache 稳定性",
            card_kind: "tradeoff",
            requires_dimensions: ["mechanism", "tradeoffs_or_cost"],
          },
        ],
      },
    ],
  });

  const personalNoteMarker = `E2E_PERSONAL_NOTE_${Date.now()}: RRF k=60 无需归一化调参，适合多路异构分数融合。`;

  try {
    await loginViaUi(page, env.baseUrl, env.accounts.developer);
    telemetry.clear();

    await runFlow(
      flows,
      "J3.1 Import interactive curriculum JSON via real Library modal",
      async () => {
        await page.goto(`${env.baseUrl}/library/materials?tab=notes`, { waitUntil: "networkidle" });
        const importBtn = page.locator('[data-testid="open-curriculum-import-btn"]');
        await importBtn.waitFor({ state: "visible", timeout: 10_000 });
        await importBtn.click();

        const modal = page.locator('[data-testid="curriculum-import-modal"]');
        await modal.waitFor({ state: "visible", timeout: 8_000 });
        await modal.locator('[data-testid="curriculum-import-textarea"]').fill(importedLessonJson);
        await modal.locator('[data-testid="curriculum-import-submit-btn"]').click();

        const receipt = modal.locator('[data-testid="curriculum-import-receipt"]');
        await receipt.waitFor({ state: "visible", timeout: 15_000 });
        await modal.locator('[data-testid="curriculum-import-close-btn"]').click();
        await modal.waitFor({ state: "detached", timeout: 5_000 });
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J3.2 Open split pane, switch lessons, verify real Mermaid SVG, annotated code & self-check reveal",
      async () => {
        await page.goto(`${env.baseUrl}/chat/${env.seeded.chatSessionId}`, { waitUntil: "networkidle" });
        const studyBtn = page.locator('[data-testid="header-study-pane-btn"]');
        await studyBtn.waitFor({ state: "visible", timeout: 10_000 });
        await studyBtn.click();

        const splitPane = page.locator('[data-testid="study-split-pane"]');
        await splitPane.waitFor({ state: "visible", timeout: 10_000 });

        // Switch explicitly to Lesson 1 (with Mermaid + annotated code + self-check)
        await splitPane.locator('[data-testid="study-lesson-switcher-btn"]').click();
        const menu = splitPane.locator('[data-testid="study-lesson-menu"]');
        await menu.waitFor({ state: "visible", timeout: 8_000 });
        await menu.locator("button", { hasText: "01 · Hybrid RAG 检索与精排架构" }).click();

        await splitPane.locator('[data-testid="study-curriculum-reader"]').waitFor({ state: "visible", timeout: 10_000 });
        await page.waitForFunction(
          () => (document.querySelector('[data-testid="study-split-pane"]')?.textContent || "").includes("检索融合架构总览"),
          { timeout: 10_000 },
        );

        // Strictly verify real Mermaid SVG rendered with non-zero bounding box and 0 fallbacks
        const mermaidSvg = splitPane.locator('[data-testid="mermaid-canvas"] .cp-mmd-svg-wrap svg').first();
        await mermaidSvg.waitFor({ state: "visible", timeout: 15_000 });
        const mermaidBox = await mermaidSvg.boundingBox();
        assert.ok(
          mermaidBox && mermaidBox.width > 20 && mermaidBox.height > 20,
          `Expected non-zero Mermaid SVG bounding box, got ${JSON.stringify(mermaidBox)}`,
        );
        assert.equal(
          await splitPane.locator('[data-testid="mermaid-fallback"]').count(),
          0,
          "Mermaid rendered fallback instead of real SVG diagram",
        );

        await splitPane.locator('[data-testid="annotated-code-block"]').first().waitFor({ state: "visible", timeout: 10_000 });

        // Click self-check reveal toggle and strictly verify revealed answer box + answer text
        const selfCheck = splitPane.locator('[data-testid="self-check-card"]').first();
        await selfCheck.waitFor({ state: "visible", timeout: 10_000 });
        await selfCheck.locator('[data-testid="self-check-toggle-btn"]').click();
        const revealedAnswer = selfCheck.locator(".cp-sc-answer-box.is-revealed");
        await revealedAnswer.waitFor({ state: "visible", timeout: 8_000 });
        const answerText = (await revealedAnswer.textContent()) || "";
        assert.ok(
          answerText.includes("余弦相似度") || answerText.includes("归一化"),
          `Revealed self-check answer missing expected text: ${answerText}`,
        );

        // Verify lesson switching to newly UI-imported Lesson 3 works
        await splitPane.locator('[data-testid="study-lesson-switcher-btn"]').click();
        await splitPane.locator('[data-testid="study-lesson-menu"] button', { hasText: "03 · E2E 界面导入精讲" }).click();
        await page.waitForFunction(
          () => (document.querySelector('[data-testid="study-split-pane"]')?.textContent || "").includes("前缀缓存核心原理"),
          { timeout: 10_000 },
        );

        // Switch back to Lesson 1 and WAIT for Lesson 1 content to hydrate before screenshotting & J3.3
        await splitPane.locator('[data-testid="study-lesson-switcher-btn"]').click();
        await splitPane.locator('[data-testid="study-lesson-menu"] button', { hasText: "01 · Hybrid RAG 检索与精排架构" }).click();
        await page.waitForFunction(
          () => (document.querySelector('[data-testid="study-split-pane"]')?.textContent || "").includes("检索融合架构总览"),
          { timeout: 10_000 },
        );
        await assertNoBrokenMedia(page, "J3.2 curriculum split pane");
        await saveAuditScreenshot(page, screenshotDir, "j03_curriculum_split_pane_desktop.png");
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J3.3 Persist personal notes across page.reload()",
      async () => {
        const splitPane = page.locator('[data-testid="study-split-pane"]');
        await splitPane.locator('[data-testid="study-tab-notes"]').click();
        const textarea = splitPane.locator('[data-testid="study-personal-notes-textarea"]');
        await textarea.waitFor({ state: "visible", timeout: 10_000 });
        await textarea.fill(personalNoteMarker);
        await splitPane.locator('[data-testid="study-save-personal-notes-btn"]').click();
        await page.waitForFunction(
          () => (document.querySelector('[data-testid="study-personal-notes-panel"]')?.textContent || "").includes("已保存"),
          { timeout: 10_000 },
        );

        await page.reload({ waitUntil: "networkidle" });
        const reopenedPane = page.locator('[data-testid="study-split-pane"]');
        if (!(await reopenedPane.isVisible().catch(() => false))) {
          await page.locator('[data-testid="header-study-pane-btn"]').click();
          await reopenedPane.waitFor({ state: "visible", timeout: 10_000 });
        }
        await reopenedPane.locator('[data-testid="study-tab-notes"]').click();
        const restoredVal = await reopenedPane.locator('[data-testid="study-personal-notes-textarea"]').inputValue();
        assert.ok(
          restoredVal.includes(personalNoteMarker),
          `Personal notes did not persist after reload. Got: ${restoredVal}`,
        );
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J3.4 Open SRS panel, launch mastery gate & verify Anti-Peek Veil + abort cleanly",
      async () => {
        const splitPane = page.locator('[data-testid="study-split-pane"]');
        await splitPane.locator('[data-testid="study-tab-srs"]').click();
        await splitPane.locator('[data-testid="study-srs-panel"]').waitFor({ state: "visible", timeout: 10_000 });

        const launchBtn = splitPane.locator('[data-testid="study-start-mastery-gate-btn"]');
        await launchBtn.waitFor({ state: "visible", timeout: 10_000 });
        await launchBtn.click();

        await splitPane.locator('[data-testid="study-mastery-active-card"]').waitFor({ state: "visible", timeout: 15_000 });

        // Switch back to Read tab — Anti-Peek Veil must cover the lesson prose!
        await splitPane.locator('[data-testid="study-tab-read"]').click();
        const veil = splitPane.locator('[data-testid="study-antipeek-veil"]');
        await veil.waitFor({ state: "visible", timeout: 10_000 });
        await saveAuditScreenshot(page, screenshotDir, "j03_mastery_antipeek_veil.png");

        // Abort mastery gate cleanly via SRS tab so future tests aren't locked
        await splitPane.locator('[data-testid="study-tab-srs"]').click();
        await splitPane.locator('[data-testid="study-mastery-abort-btn"]').click();
        await splitPane.locator('[data-testid="study-mastery-launch-card"]').waitFor({ state: "visible", timeout: 10_000 });
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J3.5 Mobile 390x844 split-pane 2-tab switcher interactive toggle & zero horizontal overflow",
      async () => {
        await page.setViewportSize({ width: 390, height: 844 });

        const chatTabBtn = page.locator('[data-testid="mobile-study-tab-chat"]');
        const readerTabBtn = page.locator('[data-testid="mobile-study-tab-reader"]');
        await chatTabBtn.waitFor({ state: "visible", timeout: 10_000 });
        await readerTabBtn.waitFor({ state: "visible", timeout: 10_000 });

        // Switch to chat tab and assert data-mobile-study-tab === "chat"
        await chatTabBtn.click();
        await page.waitForFunction(
          () => document.querySelector("[data-mobile-study-tab]")?.getAttribute("data-mobile-study-tab") === "chat",
          { timeout: 8_000 },
        );
        await assertNoHorizontalOverflow(page, "J3.5 mobile study tab=chat");

        // Switch back to reader tab and assert data-mobile-study-tab === "study"
        await readerTabBtn.click();
        await page.waitForFunction(
          () => document.querySelector("[data-mobile-study-tab]")?.getAttribute("data-mobile-study-tab") === "study",
          { timeout: 8_000 },
        );
        await assertNoHorizontalOverflow(page, "J3.5 mobile study tab=study");
        await assertNoBrokenMedia(page, "J3.5 mobile study tab=study");
        await saveAuditScreenshot(page, screenshotDir, "j03_mobile_study_switcher.png");
        await telemetry.assertClean("J3 curriculum split pane & mastery");
      },
      { page, screenshotDir },
    );

    return { journey: "03-curriculum-split-pane-and-mastery", ok: true, flows };
  } finally {
    await context.close();
  }
}
