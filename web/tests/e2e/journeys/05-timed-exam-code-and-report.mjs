import assert from "node:assert/strict";
import {
  attachPageTelemetry,
  loginViaUi,
  runFlow,
  saveAuditScreenshot,
} from "../helpers/fullstack-helpers.mjs";

async function readQuestionPosition(page) {
  return page.evaluate(() => {
    const activeStep = document.querySelector('[aria-current="step"]');
    const stepLabel = activeStep?.getAttribute("aria-label") || activeStep?.textContent || "";
    const bodyMatch = (document.body?.textContent || "").match(/第\s*(\d+)\s*\/\s*(\d+)\s*题|Q(\d+)\s*\/\s*(\d+)/);
    return {
      stepLabel: stepLabel.trim(),
      counter: bodyMatch ? bodyMatch[0] : "",
    };
  });
}

export async function runJourney05({ browser, env, screenshotDir }) {
  const flows = [];
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    locale: "zh-CN",
  });
  const page = await context.newPage();
  const telemetry = await attachPageTelemetry(page);

  let examUrl = "";
  let reportUrl = "";

  try {
    await loginViaUi(page, env.baseUrl, env.accounts.developer);
    telemetry.clear();

    await runFlow(
      flows,
      "J5.1 Configure and start real timed exam via /exam UI clicks",
      async () => {
        await page.locator('[data-testid="hub-nav-exam"]').click();
        await page.locator('[data-testid="hub-exam-stage"]').waitFor({ state: "visible", timeout: 10_000 });

        // Explicitly require 15m duration pill to be visible and clickable
        const pill15 = page.locator('[data-testid="exam-duration-pills"] button', { hasText: "15m" }).first();
        await pill15.waitFor({ state: "visible", timeout: 8_000 });
        await pill15.click();

        const startBtn = page.locator("button.ib-v32-exam-submit-btn");
        await startBtn.waitFor({ state: "visible", timeout: 10_000 });
        await startBtn.click();

        // Wait for live exam generation + redirect into /exam/:attemptId
        const deadline = Date.now() + 45_000;
        while (Date.now() < deadline) {
          if (/\/exam\/\d+$/.test(new URL(page.url()).pathname)) break;
          const openPaperBtn = page
            .locator('a[href^="/exam/"], button:has-text("进入考场"), button:has-text("开始作答")')
            .first();
          if (await openPaperBtn.isVisible().catch(() => false)) {
            await openPaperBtn.click();
          }
          await page.waitForTimeout(300);
        }
        examUrl = page.url();
        assert.match(examUrl, /\/exam\/\d+$/, `Expected navigation to /exam/:id, got ${examUrl}`);
        // Newly generated papers pause at the pre-exam Ready Gate until the examinee clicks Start Exam
        const readyStartBtn = page.locator('[data-testid="start-exam-btn"]');
        await readyStartBtn.waitFor({ state: "visible", timeout: 15_000 });
        await readyStartBtn.click();
        // Wait for question runner UI to mount
        await page.locator('[aria-current="step"], button:has-text("下一题"), button:has-text("交卷")').first().waitFor({
          state: "visible",
          timeout: 15_000,
        });
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J5.2 Answer all questions including real CodeEditor interaction & submit exam",
      async () => {
        let sawCodeEditor = false;
        let safetySteps = 0;

        while (safetySteps < 15) {
          safetySteps += 1;
          const posBefore = await readQuestionPosition(page);

          // 1. Code question: CodeMirror editor inside [data-testid="exam-code-mini-ide"]
          const codeIde = page.locator('[data-testid="exam-code-mini-ide"]');
          if (await codeIde.isVisible().catch(() => false)) {
            sawCodeEditor = true;
            const cmContent = codeIde.locator(".cm-content").first();
            await cmContent.waitFor({ state: "visible", timeout: 10_000 });
            await cmContent.click();
            await page.keyboard.press("ControlOrMeta+End");
            await page.keyboard.type(
              "\n    for rank, doc_id in enumerate(bm25_ids, 1):\n        scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)\n    for rank, doc_id in enumerate(dense_ids, 1):\n        scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)\n    return sorted(scores, key=scores.get, reverse=True)\n",
              { delay: 2 },
            );
            await saveAuditScreenshot(page, screenshotDir, "j05_timed_exam_code_editor.png");
          } else {
            // 2. Radio / checkbox choices (single_choice / multi_choice / spot_bug)
            const radios = page.locator('input[type="radio"]');
            const checkboxes = page.locator('input[type="checkbox"]');
            const textInputs = page.locator('input[type="text"]:visible');
            const textareas = page.locator("textarea:visible");

            if ((await radios.count()) > 0 && (await radios.first().isVisible().catch(() => false))) {
              await radios.first().click({ force: true });
            }
            if ((await checkboxes.count()) > 0 && (await checkboxes.first().isVisible().catch(() => false))) {
              await checkboxes.first().click({ force: true });
            }
            const tCount = await textInputs.count();
            for (let i = 0; i < tCount; i += 1) {
              await textInputs.nth(i).fill("60");
            }
            const taCount = await textareas.count();
            for (let i = 0; i < taCount; i += 1) {
              await textareas.nth(i).fill(
                "BM25 词法召回与稠密向量检索并行召回后，经 RRF(k=60) 倒数秩融合消除量纲偏差，再送入 Cross-Encoder 精排控制 Top-N 延迟预算；同时前端输出必须经 DOMPurify 白名单清洗防 XSS。",
              );
            }
          }

          // Check Next vs Submit button; wait deterministically for question counter advance
          const nextBtn = page.locator('button:has-text("下一题")').first();
          if (await nextBtn.isVisible().catch(() => false)) {
            await nextBtn.click();
            await page.waitForFunction(
              (prev) => {
                const activeStep = document.querySelector('[aria-current="step"]');
                const stepLabel = (activeStep?.getAttribute("aria-label") || activeStep?.textContent || "").trim();
                const m = (document.body?.textContent || "").match(/第\s*(\d+)\s*\/\s*(\d+)\s*题|Q(\d+)\s*\/\s*(\d+)/);
                const counter = m ? m[0] : "";
                return (
                  (Boolean(prev.counter) && counter !== prev.counter) ||
                  (Boolean(prev.stepLabel) && stepLabel !== prev.stepLabel)
                );
              },
              posBefore,
              { timeout: 8_000 },
            );
            continue;
          }
          const submitBtn = page.locator('button:has-text("交卷并生成报告"), button:has-text("交卷")').first();
          await submitBtn.waitFor({ state: "visible", timeout: 8_000 });
          await submitBtn.click();
          break;
        }

        assert.ok(sawCodeEditor, "Expected timed exam to include a real CodeEditor coding question");

        // Confirm submission dialog
        const confirmBtn = page.locator('button:has-text("交卷并评分"), button:has-text("确认交卷")').first();
        await confirmBtn.waitFor({ state: "visible", timeout: 8_000 });
        await confirmBtn.click();

        // Wait for report route & real backend worker grading to complete
        await page.waitForURL(/\/exam\/\d+\/report/, { timeout: 25_000 });
        reportUrl = page.url();
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J5.3 Verify real graded ExamReport, strict CSP, DOMPurify XSS sanitization & reload persistence",
      async () => {
        // Wait until scoring reaches COMPLETED (all questions graded, score & reference available)
        await page.waitForFunction(
          () => {
            const pane = document.querySelector('[data-testid^="exam-review-pane-"]');
            if (!pane) return false;
            const txt = pane.textContent || "";
            const cards = document.querySelectorAll('[data-testid^="review-question-card-"]');
            return (
              cards.length > 0 &&
              !txt.includes("正在评分") &&
              !txt.includes("排队评分") &&
              !txt.includes("等待重试") &&
              !txt.includes("评分暂时受阻") &&
              !txt.includes("评分中") &&
              (txt.includes("满分") || txt.includes("得分") || txt.includes("通过") || txt.includes("部分"))
            );
          },
          { timeout: 45_000 },
        );

        // Expand every review question card sequentially and verify zero XSS & clean sanitized output
        const cards = page.locator('[data-testid^="review-question-card-"]');
        const cardCount = await cards.count();
        assert.ok(cardCount > 0, "Expected graded review question cards in ExamReport");
        let sawReferenceBlock = false;
        for (let i = 0; i < cardCount; i += 1) {
          const card = cards.nth(i);
          await card.locator(".cp-report-item-toggle").first().click();
          const accordion = card.locator('[data-testid^="review-question-accordion-"]');
          await accordion.waitFor({ state: "visible", timeout: 8_000 });
          const accText = (await accordion.textContent()) || "";
          if (accText.includes("标准答案对比") || accText.includes("参考答案")) {
            sawReferenceBlock = true;
          }
          const check = await page.evaluate(() => {
            const pane = document.querySelector('[data-testid^="exam-review-pane-"]');
            return {
              xssFlag: window.__examReportXss ?? null,
              scripts: pane?.querySelectorAll("script").length ?? -1,
              onerrors: pane?.querySelectorAll("img[onerror]").length ?? -1,
              jsLinks: pane?.querySelectorAll('a[href^="javascript:"]').length ?? -1,
              hasEvilClass: Boolean(pane?.querySelector(".evil-injected")),
            };
          });
          assert.equal(check.xssFlag, null, "ExamReport review HTML XSS must NEVER execute");
          assert.equal(check.scripts, 0, "ExamReport review HTML must have 0 <script> nodes");
          assert.equal(check.onerrors, 0, "ExamReport review HTML must have 0 <img onerror> nodes");
          assert.equal(check.jsLinks, 0, "ExamReport review HTML must strip javascript: hrefs");
          assert.equal(check.hasEvilClass, false, "ExamReport DOMPurify must strip disallowed .evil-injected class");
        }
        assert.ok(sawReferenceBlock, "Expected graded ExamReport cards to display reference answer sections");
        await saveAuditScreenshot(page, screenshotDir, "j05_exam_report_sanitized.png");

        // Reload live report page and verify persisted DB score & review cards
        await page.reload({ waitUntil: "networkidle" });
        await page.locator('[data-testid^="review-question-card-"]').first().waitFor({ state: "visible", timeout: 15_000 });
        assert.equal(page.url(), reportUrl, "Report URL should persist cleanly on reload");

        // Enforce STRICT CSP (0 violations of any kind) BEFORE opening the intentional raw-HTML XSS probe
        await telemetry.assertClean("J5.1-J5.3 live exam & report strict CSP", {
          allowCspAttrProbe: false,
        });

        // Open seeded historical completed exam containing raw unescaped XSS probe in DB answer_html
        // to prove in-browser DOMPurify strips <script>, <img onerror>, javascript:, and .evil-injected
        await page.goto(`${env.baseUrl}/exam/${env.seeded.wrongExamId}/report`, { waitUntil: "networkidle" });
        const xssCard = page.locator('[data-testid="review-question-card-2"]');
        await xssCard.waitFor({ state: "visible", timeout: 12_000 });
        const scoreConsistency = await page.evaluate(async (examId) => {
          const r = await fetch(`/api/v1/exams/${examId}/report`, { credentials: "include" });
          const data = await r.json();
          const sumPoints = (data.questions || []).reduce((acc, q) => acc + (q.answer?.points ?? 0), 0);
          const sumMax = (data.questions || []).reduce((acc, q) => acc + (q.answer?.max_points ?? 0), 0);
          return {
            ok: r.ok,
            score: data.score,
            gained: data.gained_points,
            total: data.total_points,
            sumPoints,
            sumMax,
            expectedScore: sumMax > 0 ? Math.round((1000 * sumPoints) / sumMax) / 10 : 0,
            pctText: document.querySelector(".cp-score-ribbon-pct")?.textContent?.trim() || "",
            metaText: document.querySelector(".cp-score-ribbon-meta")?.textContent?.trim() || "",
            breakdownPct: data.skill_breakdown?.length === 1 ? data.skill_breakdown[0].percentage : null,
          };
        }, env.seeded.wrongExamId);
        assert.equal(scoreConsistency.ok, true, "Seeded wrong exam report API must return 200");
        assert.equal(scoreConsistency.gained, scoreConsistency.sumPoints, "Seeded wrongExamId gained_points must match sum(answer.points)");
        assert.equal(scoreConsistency.total, scoreConsistency.sumMax, "Seeded wrongExamId total_points must match sum(answer.max_points)");
        assert.equal(scoreConsistency.score, scoreConsistency.expectedScore, "Seeded wrongExamId score must match gained_points/total_points");
        assert.equal(scoreConsistency.breakdownPct, scoreConsistency.score, "Seeded wrongExamId breakdown % must match header score %");
        assert.equal(scoreConsistency.pctText, `${scoreConsistency.expectedScore}%`);
        assert.ok(scoreConsistency.metaText.includes(`得分 ${scoreConsistency.sumPoints} / ${scoreConsistency.sumMax}`), `Unexpected score meta: ${scoreConsistency.metaText}`);
        await xssCard.locator(".cp-report-item-toggle").first().click();
        const xssAcc = xssCard.locator('[data-testid="review-question-accordion-2"]');
        await xssAcc.waitFor({ state: "visible", timeout: 8_000 });
        const domPurifyAudit = await page.evaluate(() => {
          const box = document.querySelector('[data-testid="review-question-accordion-2"] .ia-exam-answer-html');
          return {
            found: Boolean(box),
            text: box?.textContent || "",
            xssFlag: window.__examReportXss ?? null,
            hasAllowedClass: Boolean(box?.querySelector(".ans-tldr")),
            hasEvilClass: Boolean(box?.querySelector(".evil-injected")),
            scripts: box?.querySelectorAll("script").length ?? -1,
            imgs: box?.querySelectorAll("img").length ?? -1,
            jsLinks: box?.querySelectorAll('a[href^="javascript:"]').length ?? -1,
          };
        });
        assert.equal(domPurifyAudit.found, true, "Expected .ia-exam-answer-html in seeded ExamReport");
        assert.ok(
          domPurifyAudit.text.includes("DOMPurify 清洗后的真实后端参考解析"),
          `Expected sanitized reference text, got: ${domPurifyAudit.text}`,
        );
        assert.equal(domPurifyAudit.xssFlag, null, "Raw DB answer_html XSS must never execute");
        assert.equal(domPurifyAudit.hasAllowedClass, true, "DOMPurify must preserve allowed .ans-tldr class");
        assert.equal(domPurifyAudit.hasEvilClass, false, "DOMPurify must strip disallowed .evil-injected class");
        assert.equal(domPurifyAudit.scripts, 0, "DOMPurify must strip <script>");
        assert.equal(domPurifyAudit.imgs, 0, "DOMPurify must strip <img onerror>");
        assert.equal(domPurifyAudit.jsLinks, 0, "DOMPurify must strip javascript: links");

        await telemetry.assertClean("J5.3 seeded XSS DOMPurify probe", {
          allowCspAttrProbe: true,
        });
      },
      { page, screenshotDir },
    );

    return { journey: "05-timed-exam-code-and-report", ok: true, flows };
  } finally {
    await context.close();
  }
}
