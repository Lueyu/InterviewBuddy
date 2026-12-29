import assert from "node:assert/strict";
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

export async function runJourney10({ browser, env, screenshotDir }) {
  const flows = [];
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    locale: "zh-CN",
  });
  const page = await context.newPage();
  const telemetry = await attachPageTelemetry(page);

  let reportUrl = "";
  const caseMarker = `华东精品超市盈利止血诊断_${Date.now().toString(36).slice(-4)}`;
  const editedCaseMarker = `已补充单店毛利与外卖扣点测算_${Date.now().toString(36).slice(-4)}`;

  try {
    await loginViaUi(page, env.baseUrl, env.accounts.consulting);
    telemetry.clear();

    await runFlow(
      flows,
      "J10.1 Consulting Chat empty hero shows MECE / Market Sizing / PEI starter cards & zero coding prompts",
      async () => {
        await page.goto(`${env.baseUrl}/chat?new=1`, { waitUntil: "networkidle" });
        const starterWrap = page.locator('[data-testid="consulting-starter-cards"]');
        await starterWrap.waitFor({ state: "visible", timeout: 12_000 });
        await page.locator('[data-testid="consulting-starter-mece"]').waitFor({ state: "visible", timeout: 8_000 });
        await page.locator('[data-testid="consulting-starter-sizing"]').waitFor({ state: "visible", timeout: 8_000 });
        await page.locator('[data-testid="consulting-starter-pei"]').waitFor({ state: "visible", timeout: 8_000 });

        const heroText = (await page.locator('[data-testid="minimal-chat-hero"], main').first().textContent()) || "";
        for (const forbidden of ["Python", "RAG", "GitHub", "代码仓库", "粘贴一段代码"]) {
          assert.ok(
            !heroText.includes(forbidden),
            `Consulting Chat empty hero must not leak coding term "${forbidden}": ${heroText.slice(0, 300)}`,
          );
        }
        await saveAuditScreenshot(page, screenshotDir, "j10_consulting_chat_hero.png");
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J10.2 Consulting multi-turn real SSE streaming (/case MECE & /pei behavioral probe) + reload persistence",
      async () => {
        // Turn 1: click MECE starter card -> pre-fills or sends consulting case prompt
        await page.locator('[data-testid="consulting-starter-mece"]').click();
        const composer = page.locator("textarea.ia-composer-input");
        await composer.waitFor({ state: "visible", timeout: 8_000 });
        const draftVal = await composer.inputValue();
        if (draftVal.trim().length > 0) {
          await page.locator('button.ia-chat-send[type="submit"]').click();
        } else {
          // Starter card may have auto-submitted; wait for user bubble or send explicitly if still empty
          const userCount = await page.locator(".ia-chat-user").count();
          if (userCount === 0) {
            await composer.fill("/case 请作为咨询面试官，带我演练一道 MECE 盈利能力案例模拟题。");
            await page.locator('button.ia-chat-send[type="submit"]').click();
          }
        }

        // Wait for progressive consulting SSE completion
        await page.waitForFunction(
          (mFinal) => {
            const done = document.querySelector('.ia-chat-assistant [data-status="completed"]');
            const proses = document.querySelectorAll(".ia-chat-assistant .ia-chat-prose");
            const latest = proses[proses.length - 1];
            return Boolean(done && latest && (latest.textContent || "").includes(mFinal));
          },
          env.markers.consultingFinal,
          { timeout: 25_000 },
        );

        const reply1 = (await page.locator(".ia-chat-assistant .ia-chat-prose").last().textContent()) || "";
        assert.ok(reply1.includes(env.markers.consultingChunk1), "Consulting Turn 1 missing chunk 1");
        assert.ok(reply1.includes("MECE"), `Consulting Turn 1 expected MECE framing, got: ${reply1}`);
        assert.ok(!reply1.includes("BM25") && !reply1.includes("Cross-Encoder"), "Consulting reply leaked RAG jargon");

        // Turn 2: /pei slash skill multi-turn probe
        await composer.fill("/pei 请围绕我推动华东区渠道降本项目的跨部门冲突经历做 PEI 领导力追问。");
        await page.locator('button.ia-chat-send[type="submit"]').click();

        await page.waitForFunction(
          ({ expectedCount, mFinal }) => {
            const proses = document.querySelectorAll(".ia-chat-assistant .ia-chat-prose");
            if (proses.length < expectedCount) return false;
            const completed = document.querySelectorAll('.ia-chat-assistant [data-status="completed"]');
            const latest = proses[proses.length - 1];
            return completed.length >= expectedCount && Boolean(latest && (latest.textContent || "").includes(mFinal));
          },
          { expectedCount: 2, mFinal: env.markers.consultingFinal },
          { timeout: 25_000 },
        );

        const reply2 = (await page.locator(".ia-chat-assistant .ia-chat-prose").last().textContent()) || "";
        assert.ok(reply2.includes("PEI"), `Consulting Turn 2 expected PEI probe, got: ${reply2}`);
        await saveAuditScreenshot(page, screenshotDir, "j10_consulting_chat_multiturn_sse.png");

        // Reload and confirm both turns persisted in PostgreSQL
        await page.reload({ waitUntil: "networkidle" });
        await page.locator(".ia-chat-assistant .ia-chat-prose").nth(1).waitFor({ state: "visible", timeout: 12_000 });
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J10.3 Consulting /exam hides code & spot_bug formats and launches real AI Live Case Proposal exam",
      async () => {
        await page.locator('[data-testid="hub-nav-exam"]').click();
        await page.locator('[data-testid="hub-exam-stage"]').waitFor({ state: "visible", timeout: 10_000 });

        // Must show case_proposal and MUST NOT show code or spot_bug
        await page.locator('[data-format="case_proposal"]').waitFor({ state: "visible", timeout: 8_000 });
        assert.equal(await page.locator('[data-format="code"]').count(), 0, "Consulting exam must not expose code format");
        assert.equal(await page.locator('[data-format="spot_bug"]').count(), 0, "Consulting exam must not expose spot_bug format");

        const pill15 = page.locator('[data-testid="exam-duration-pills"] button', { hasText: "15m" }).first();
        await pill15.waitFor({ state: "visible", timeout: 8_000 });
        await pill15.click();

        await saveAuditScreenshot(page, screenshotDir, "j10_consulting_exam_config.png");

        await page.locator("button.ib-v32-exam-submit-btn").click();
        const deadline = Date.now() + 45_000;
        while (Date.now() < deadline) {
          if (/\/exam\/\d+$/.test(new URL(page.url()).pathname)) break;
          const openBtn = page
            .locator('a[href^="/exam/"], button:has-text("进入考场"), button:has-text("开始作答")')
            .first();
          if (await openBtn.isVisible().catch(() => false)) {
            await openBtn.click();
          }
          await page.waitForTimeout(300);
        }
        assert.match(page.url(), /\/exam\/\d+$/, `Expected navigation to /exam/:id, got ${page.url()}`);
        const readyStartBtn = page.locator('[data-testid="start-exam-btn"]');
        await readyStartBtn.waitFor({ state: "visible", timeout: 15_000 });
        await readyStartBtn.click();
        await page.locator('[aria-current="step"], button:has-text("下一题"), button:has-text("交卷")').first().waitFor({
          state: "visible",
          timeout: 15_000,
        });
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J10.4 Answer all consulting questions including structured 3-section case_proposal (zero CodeEditor) & submit",
      async () => {
        let sawCaseProposal = false;
        let safetySteps = 0;

        while (safetySteps < 15) {
          safetySteps += 1;
          const posBefore = await readQuestionPosition(page);

          // Strictly verify ZERO CodeEditor appears on any consulting question
          assert.equal(
            await page.locator('[data-testid="exam-code-mini-ide"]').count(),
            0,
            "Consulting exam must NEVER render CodeEditor",
          );

          const caseStudio = page.locator('[data-testid="cp-case-proposal-studio"]');
          if (await caseStudio.isVisible().catch(() => false)) {
            sawCaseProposal = true;
            const secTextareas = caseStudio.locator("textarea.cp-case-textarea");
            const count = await secTextareas.count();
            assert.ok(count >= 3, `Expected 3 structured sections in case_proposal studio, got ${count}`);
            await secTextareas.nth(0).fill(
              "核心界定：近两季度单店净利下滑 22% 主要由外卖渠道占比抬升（28%→44%）叠加生鲜品控损耗上升（4.2%→7.6%）导致。",
            );
            await secTextareas.nth(1).fill(
              "MECE 拆解：收入端堂食与外卖客单价分化，成本端外卖平台佣金与履约费率达 21%，生鲜日清损耗新增 3.4pct 净利吞噬。",
            );
            await secTextareas.nth(2).fill(
              "90 天止血方案：外卖设 38 元起送与阶梯满减压降履约费率 4pct，生鲜启用晚间动态打折将损耗压回 4.5% 以内，目标净利恢复 >=15%。",
            );
            await saveAuditScreenshot(page, screenshotDir, "j10_consulting_case_proposal_studio.png");
          } else {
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
              await textInputs.nth(i).fill("NRR");
            }
            const taCount = await textareas.count();
            for (let i = 0; i < taCount; i += 1) {
              await textareas.nth(i).fill(
                "结论先行：核心假设为大促高折扣导致均价稀释与高毛利品类占比下滑。建议按品类结构、渠道扣点与退货率做 MECE 验证并实施分层控折。",
              );
            }
          }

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

        assert.ok(sawCaseProposal, "Consulting timed exam must include a real structured case_proposal question");

        const confirmBtn = page.locator('button:has-text("交卷并评分"), button:has-text("确认交卷")').first();
        await confirmBtn.waitFor({ state: "visible", timeout: 8_000 });
        await confirmBtn.click();
        await page.waitForURL(/\/exam\/\d+\/report/, { timeout: 25_000 });
        reportUrl = page.url();
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J10.5 Consulting ExamReport completes grading, displays '商业案例推演' (zero '架构方案推演' / raw enums) & persists",
      async () => {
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

        const paneText = (await page.locator('[data-testid^="exam-review-pane-"]').first().textContent()) || "";
        assert.ok(
          paneText.includes("商业案例推演"),
          `Expected consulting ExamReport to show "商业案例推演", got: ${paneText.slice(0, 400)}`,
        );
        assert.ok(!paneText.includes("架构方案推演"), "Consulting ExamReport must not show '架构方案推演'");
        for (const aiLeak of ["RRF", "BM25", "ReAct Agent", "Cross-Encoder", "Python"]) {
          assert.ok(
            !paneText.includes(aiLeak),
            `Consulting AI Live Exam leaked AI-engineering question term "${aiLeak}" into ExamReport!`,
          );
        }
        for (const rawEnum of RAW_INTERNAL_ENUMS) {
          assert.ok(!paneText.includes(rawEnum), `Raw enum "${rawEnum}" leaked into consulting ExamReport`);
        }

        // Expand first card to inspect structured submitted answer & rubric
        const firstCard = page.locator('[data-testid^="review-question-card-"]').first();
        await firstCard.locator(".cp-report-item-toggle").first().click();
        await firstCard.locator('[data-testid^="review-question-accordion-"]').waitFor({ state: "visible", timeout: 8_000 });
        await saveAuditScreenshot(page, screenshotDir, "j10_consulting_exam_report.png");

        await page.reload({ waitUntil: "networkidle" });
        await page.locator('[data-testid^="review-question-card-"]').first().waitFor({ state: "visible", timeout: 12_000 });
        assert.equal(page.url(), reportUrl);
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J10.6 Twin & Case Portfolio: zero GitHub/repo/.zip UI + real add/edit/delete business case persistence",
      async () => {
        // 1) Twin checks (ExamReport is full-screen outside InterviewShell, so click Back to chat then Twin nav)
        const backToChatBtn = page.locator('a:has-text("返回聊天")').first();
        if (await backToChatBtn.isVisible().catch(() => false)) {
          await backToChatBtn.click();
          await page.locator('[data-testid="hub-nav-twin"]').waitFor({ state: "visible", timeout: 10_000 });
        }
        await page.locator('[data-testid="hub-nav-twin"]').click();
        await page.locator('[data-testid="hub-twin-profile"]').waitFor({ state: "visible", timeout: 10_000 });
        const twinPageText = (await page.locator('[data-testid="hub-twin-profile"]').textContent()) || "";
        assert.ok(
          !twinPageText.includes("Track: management-consulting"),
          `Consulting /twin header leaked raw Track slug: ${twinPageText.slice(0, 300)}`,
        );
        const checklistEl = page.locator('[data-testid="cp-getting-started-checklist"]');
        if (await checklistEl.isVisible().catch(() => false)) {
          const clText = (await checklistEl.textContent()) || "";
          assert.ok(!clText.includes("数字分身"), `Consulting sidebar checklist leaked '数字分身': ${clText}`);
        }
        const twinAccept = (await page.locator('[data-testid="twin-direct-upload-input"]').getAttribute("accept")) || "";
        assert.ok(!twinAccept.includes(".zip"), `Consulting Twin upload accept must exclude .zip, got: ${twinAccept}`);

        await page.locator('[data-testid="twin-tab-projects"]').click();
        await page.locator('[data-testid="twin-projects-tab"]').waitFor({ state: "visible", timeout: 8_000 });
        assert.equal(
          await page.locator('[data-testid="twin-remote-deep-research-btn"]').count(),
          0,
          "Consulting Twin must not render code sync button",
        );
        const twinTabText = (await page.locator('[data-testid="twin-projects-tab"]').textContent()) || "";
        assert.ok(!twinTabText.includes(".zip") && !twinTabText.includes("GitHub"), "Consulting Twin leaked repo/.zip copy");
        await saveAuditScreenshot(page, screenshotDir, "j10_consulting_twin_cases.png");

        // 2) Case Portfolio (/library/projects): add, edit, delete a manual business case
        await page.goto(`${env.baseUrl}/library/projects`, { waitUntil: "networkidle" });
        await page.locator('[data-testid="project-paste-box"]').waitFor({ state: "visible", timeout: 10_000 });
        assert.equal(await page.locator('[data-testid="project-url-input"]').count(), 0, "Consulting Case Portfolio must hide repo URL scanner");
        const projAccept = (await page.locator('[data-testid="project-ephemeral-file"]').getAttribute("accept")) || "";
        assert.ok(!projAccept.includes(".zip"), `Consulting Case Portfolio file accept must exclude .zip, got: ${projAccept}`);

        // Add manual business case via paste form
        await page.locator('[data-testid="project-paste-textarea"]').fill(
          `${caseMarker}：负责华东区 40 家连锁门店盈利诊断，通过 MECE 拆解识别外卖佣金率偏高与生鲜损耗问题，90 天内推动单店净利率回升 3.2pct。`,
        );
        await page.locator('[data-testid="project-paste-submit"]').click();

        const createdCard = page.locator('[data-testid^="project-card-"]', { hasText: caseMarker }).first();
        await createdCard.waitFor({ state: "visible", timeout: 15_000 });

        // Reload to confirm PostgreSQL persistence, bind stable data-testid before inline editing
        await page.reload({ waitUntil: "networkidle" });
        const matchedCard = page.locator('[data-testid^="project-card-"]', { hasText: caseMarker }).first();
        await matchedCard.waitFor({ state: "visible", timeout: 12_000 });
        const cardTestId = await matchedCard.getAttribute("data-testid");
        assert.ok(cardTestId, "Expected stable data-testid on created consulting case card");
        const persistedCard = page.locator(`[data-testid="${cardTestId}"]`);

        // Edit summary & consulting tags (verify non-coding label)
        await persistedCard.locator('button:has-text("编辑摘要")').click();
        const editForm = persistedCard.locator("form.cp-proj-inline-form");
        await editForm.waitFor({ state: "visible", timeout: 8_000 });
        const formText = (await editForm.textContent()) || "";
        assert.ok(!formText.includes("技术栈"), `Consulting edit form must not show '技术栈', got: ${formText}`);
        await editForm.locator("textarea").fill(editedCaseMarker);
        await editForm.locator("input").fill("MECE盈利拆解, 零售渠道");
        await editForm.locator('button[type="submit"]').click();

        await page.waitForFunction(
          (needle) => (document.body?.textContent || "").includes(needle),
          editedCaseMarker,
          { timeout: 10_000 },
        );

        // Reload & verify edit persisted, then archive/delete
        await page.reload({ waitUntil: "networkidle" });
        const editedCard = page.locator('[data-testid^="project-card-"]', { hasText: editedCaseMarker }).first();
        await editedCard.waitFor({ state: "visible", timeout: 12_000 });
        await editedCard.locator('button:has-text("归档")').click();
        await page.locator('.cp-proj-archive-confirm button:has-text("归档案例"), .cp-proj-archive-confirm button:has-text("归档项目"), .cp-proj-archive-confirm button:has-text("确认归档")').first().click();

        await page.waitForFunction(
          (needle) => !(document.body?.textContent || "").includes(needle),
          editedCaseMarker,
          { timeout: 10_000 },
        );
        await page.reload({ waitUntil: "networkidle" });
        assert.equal(
          await page.locator('[data-testid^="project-card-"]', { hasText: editedCaseMarker }).count(),
          0,
          "Archived business case must not reappear after reload",
        );
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J10.7 Consulting Library (briefcase icon, clean search, zero Dreaming/coding jargon), Wrong Book & Podcasts",
      async () => {
        await page.goto(`${env.baseUrl}/library`, { waitUntil: "networkidle" });
        await page.locator('[data-testid="library-bento-home"]').waitFor({ state: "visible", timeout: 10_000 });

        const bentoText = (await page.locator('[data-testid="library-bento-home"]').textContent()) || "";
        assert.ok(bentoText.includes("商业案例"), "Consulting Library Bento must label projects tile '商业案例'");
        assert.ok(!bentoText.includes("夜间整理 · Dreaming"), "Consulting Library Bento must not show '夜间整理 · Dreaming'");
        assert.ok(!bentoText.includes("Dreaming"), "Consulting Library Bento must not leak 'Dreaming' jargon");

        // Verify '商业案例' tile renders briefcase <rect> icon (NOT terminal polyline [>_])
        const iconAudit = await page.evaluate(() => {
          const tile = document.querySelector('[data-testid="bento-asset-projects"]');
          const svg = tile?.querySelector("svg");
          return {
            hasRect: Boolean(svg?.querySelector("rect")),
            hasTerminalChevron: Boolean(svg?.querySelector('polyline[points="9 14 11 12 9 10"]')),
          };
        });
        assert.equal(iconAudit.hasRect, true, "Consulting '商业案例' tile should render briefcase icon (<rect>)");
        assert.equal(iconAudit.hasTerminalChevron, false, "Consulting '商业案例' tile must not render terminal [>_] icon");
        await saveAuditScreenshot(page, screenshotDir, "j10_consulting_library_bento.png");

        // Materials docs tab: clean consulting copy & no .zip / 源码文件
        await page.goto(`${env.baseUrl}/library/materials?tab=docs`, { waitUntil: "networkidle" });
        const kbPanel = page.locator(".cp-kb-panel");
        await kbPanel.waitFor({ state: "visible", timeout: 10_000 });
        const kbText = (await kbPanel.textContent()) || "";
        assert.ok(kbText.includes("商业参考资料库"), "Consulting docs tab must show '商业参考资料库'");
        assert.ok(!kbText.includes("源码文件") && !kbText.includes("ZIP"), `Consulting docs tab leaked coding/ZIP pills: ${kbText.slice(0, 300)}`);
        const kbAccept = (await kbPanel.locator('input[type="file"]').getAttribute("accept")) || "";
        assert.ok(!kbAccept.includes(".zip") && !kbAccept.includes(".py"), `Consulting KB file accept leaked code/.zip: ${kbAccept}`);

        // Wrong Book: seeded consulting case renders cleanly with zero raw enums
        await page.goto(`${env.baseUrl}/library/questions?tab=wrong`, { waitUntil: "networkidle" });
        const wbPanel = page.locator('[data-testid="wrong-book-panel"]');
        await wbPanel.waitFor({ state: "visible", timeout: 10_000 });
        await wbPanel.locator('[data-testid="wrong-book-list"]').waitFor({ state: "visible", timeout: 10_000 });
        const wbText = (await wbPanel.textContent()) || "";
        assert.ok(wbText.includes("茶饮") || wbText.includes("MECE"), `Expected seeded consulting wrong case, got: ${wbText.slice(0, 300)}`);
        for (const rawEnum of RAW_INTERNAL_ENUMS) {
          assert.ok(!wbText.includes(rawEnum), `Raw enum "${rawEnum}" leaked into consulting Wrong Book`);
        }

        // Podcasts: seeded consulting episode renders cleanly
        await page.goto(`${env.baseUrl}/library/podcasts`, { waitUntil: "networkidle" });
        const podWs = page.locator('[data-testid="podcasts-pillar-workspace"]');
        await podWs.waitFor({ state: "visible", timeout: 10_000 });
        const podText = (await podWs.textContent()) || "";
        assert.ok(
          podText.includes("零售盈利下滑") && podText.includes("MECE"),
          `Seeded consulting podcast missing: ${podText.slice(0, 300)}`,
        );

        await telemetry.assertClean("J10 consulting full lifecycle");
      },
      { page, screenshotDir },
    );

    return { journey: "10-consulting-full-lifecycle", ok: true, flows };
  } finally {
    await context.close();
  }
}
