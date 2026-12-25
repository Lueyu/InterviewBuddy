import assert from "node:assert/strict";
import {
  attachPageTelemetry,
  loginViaUi,
  runFlow,
  saveAuditScreenshot,
} from "../helpers/fullstack-helpers.mjs";

export async function runJourney02({ browser, env, screenshotDir }) {
  const flows = [];
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    locale: "zh-CN",
  });
  const page = await context.newPage();
  const telemetry = await attachPageTelemetry(page);

  const prompt = "请使用知识库工具检索 Hybrid RAG 与 RRF 融合原理，并结合工程权衡拆解给我。";
  let createdSessionUrl = "";

  try {
    await loginViaUi(page, env.baseUrl, env.accounts.developer);
    telemetry.clear();

    await runFlow(
      flows,
      "J2.1 Create new chat session + real SSE progressive streaming + real ReAct tool call + XSS safety",
      async () => {
        const newChatBtn = page
          .locator('button:has-text("新对话"), a[href="/chat"]:has-text("新对话"), [data-testid="hub-nav-chat"]')
          .first();
        await newChatBtn.click();

        const composer = page.locator("textarea.ia-composer-input");
        await composer.waitFor({ state: "visible", timeout: 15_000 });

        // Passive read-only DOM mutation observer to prove progressive streaming
        await page.evaluate(() => {
          window.__e2eStreamSnaps = [];
          let last = "";
          const obs = new MutationObserver(() => {
            const proses = document.querySelectorAll(".ia-chat-assistant .ia-chat-prose");
            const latest = proses[proses.length - 1];
            const txt = (latest?.textContent || "").trim();
            if (txt && txt !== last) {
              last = txt;
              window.__e2eStreamSnaps.push({ len: txt.length, txt, at: performance.now() });
            }
          });
          obs.observe(document.body, { childList: true, subtree: true, characterData: true });
          window.__e2eStreamObs = obs;
        });

        await composer.fill(prompt);
        await page.locator('button.ia-chat-send[type="submit"]').click();

        // Wait for progressive first marker before or during completion
        await page.waitForFunction(
          (m1) => {
            const proses = document.querySelectorAll(".ia-chat-assistant .ia-chat-prose");
            const latest = proses[proses.length - 1];
            return Boolean(latest && (latest.textContent || "").includes(m1));
          },
          env.markers.chunk1,
          { timeout: 25_000 },
        );

        // Wait for terminal completed state with final marker
        await page.waitForFunction(
          (mFinal) => {
            const done = document.querySelector('.ia-chat-assistant [data-status="completed"]');
            const proses = document.querySelectorAll(".ia-chat-assistant .ia-chat-prose");
            const latest = proses[proses.length - 1];
            return Boolean(done && latest && (latest.textContent || "").includes(mFinal));
          },
          env.markers.final,
          { timeout: 25_000 },
        );

        const snaps = await page.evaluate(() => {
          window.__e2eStreamObs?.disconnect?.();
          return window.__e2eStreamSnaps || [];
        });
        const sawPartial = snaps.some(
          (s) => s.txt.includes(env.markers.chunk1) && !s.txt.includes(env.markers.final),
        );
        assert.ok(
          sawPartial || snaps.length >= 2,
          `Expected progressive SSE updates, got snapshots=${JSON.stringify(snaps.map((s) => s.len))}`,
        );

        // Verify Antigravity compact rail rendered the real ReAct tool call and expandable Observation
        const timeline = page.locator('[data-testid="process-timeline"]').last();
        await timeline.waitFor({ state: "visible", timeout: 10_000 });
        const timelineToggle = timeline.locator('[data-testid="process-timeline-toggle"]');
        if ((await timelineToggle.count()) > 0) {
          await timelineToggle.click();
        }
        const toolItem = timeline.locator('[data-testid="process-timeline-tool"][data-tool-name="search_knowledge"]');
        await toolItem.waitFor({ state: "visible", timeout: 8_000 });
        await toolItem.locator("button").first().click();
        await toolItem.locator('[data-testid="process-timeline-observation"]').waitFor({ state: "visible", timeout: 5_000 });

        // Verify in-chat XSS safety
        const xssState = await page.evaluate(() => ({
          flag: window.__chatXss ?? null,
          scripts: document.querySelectorAll(".ia-chat-assistant script").length,
          onerrors: document.querySelectorAll(".ia-chat-assistant img[onerror]").length,
        }));
        assert.equal(xssState.flag, null, "Injected chat <script>/<img> must never execute");
        assert.equal(xssState.scripts, 0, "0 <script> tags allowed inside assistant reply");
        assert.equal(xssState.onerrors, 0, "0 <img onerror> allowed inside assistant reply");

        createdSessionUrl = page.url();
        assert.match(createdSessionUrl, /\/chat\/\d+$/, `Expected /chat/:id URL, got ${createdSessionUrl}`);
        await saveAuditScreenshot(page, screenshotDir, "j02_chat_stream_tool_timeline.png");
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J2.2 Reload persistence + real feedback thumbs-down, reason chip & comment DB persistence",
      async () => {
        await page.reload({ waitUntil: "networkidle" });
        await page.locator(".ia-chat-user").last().waitFor({ state: "visible", timeout: 10_000 });
        const userText = (await page.locator(".ia-chat-user").last().textContent()) || "";
        assert.ok(userText.includes("Hybrid RAG"), `Persisted user prompt missing: ${userText}`);

        const assistText = (await page.locator(".ia-chat-assistant .ia-chat-prose").last().textContent()) || "";
        assert.ok(assistText.includes(env.markers.final), "Persisted assistant reply missing final chunk");

        // Submit thumbs-down feedback + mandatory reason chip + mandatory comment textarea
        const fbBar = page.locator('[data-testid^="msg-feedback-"]').filter({ has: page.locator("button") }).first();
        await fbBar.waitFor({ state: "visible", timeout: 10_000 });
        const downBtn = fbBar
          .locator('button[aria-label="待改进"], button[aria-label="Needs work"], button:has-text("待改进")')
          .first();
        await downBtn.click();

        const drawer = page.locator('[data-testid^="msg-feedback-drawer-"]').first();
        await drawer.waitFor({ state: "visible", timeout: 8_000 });
        const reasonBtn = drawer.locator('button:has-text("不准确"), button:has-text("格式问题")').first();
        await reasonBtn.waitFor({ state: "visible", timeout: 5_000 });
        await reasonBtn.click();

        const noteInput = drawer.locator("textarea, input[type='text']").first();
        await noteInput.waitFor({ state: "visible", timeout: 5_000 });
        await noteInput.fill("E2E 反馈回归测试：补充 RRF k 值灵敏度分析。");

        const confirmBtn = drawer.locator('button:has-text("确认提交"), button:has-text("提交"), button[type="submit"]').first();
        await confirmBtn.waitFor({ state: "visible", timeout: 5_000 });
        await confirmBtn.click();

        const receipt = page.locator('[data-testid^="msg-feedback-receipt-"]').first();
        await receipt.waitFor({ state: "visible", timeout: 10_000 });
        const liveReceiptText = (await receipt.textContent()) || "";
        assert.match(liveReceiptText, /已记录|待改进/, `Unexpected feedback receipt text: ${liveReceiptText}`);

        // Reload and strictly verify the feedback receipt persisted from PostgreSQL
        await page.reload({ waitUntil: "networkidle" });
        const reloadedReceipt = page.locator('[data-testid^="msg-feedback-receipt-"]').first();
        await reloadedReceipt.waitFor({ state: "visible", timeout: 12_000 });
        const persistedReceiptText = (await reloadedReceipt.textContent()) || "";
        assert.match(
          persistedReceiptText,
          /已记录|待改进/,
          `Persisted feedback receipt missing expected confirmation: ${persistedReceiptText}`,
        );
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J2.3 Real HITL PolicyDecisionCard T2 approve & reject flows with PostgreSQL reload persistence",
      async () => {
        const composer = page.locator("textarea.ia-composer-input");
        const sendBtn = page.locator('button.ia-chat-send[type="submit"]');

        // 1) Approve flow: real propose_resource_change(kind='note', op='propose') -> T2 PolicyDecisionCard
        await composer.fill("请把今天总结的 RRF 审批经验整理并提案写入学习笔记 [HITL_APPROVE_NOTE]");
        await sendBtn.click();

        const approveCard = page
          .locator('.cp-pdc-card[data-risk-tier="T2"]')
          .filter({ hasText: env.markers.hitlNoteTitle })
          .last();
        await approveCard.waitFor({ state: "visible", timeout: 25_000 });
        const approveBtn = approveCard.locator("button.cp-hitl-btn--approve");
        await approveBtn.waitFor({ state: "visible", timeout: 10_000 });
        await approveBtn.click();

        const approvedResult = approveCard.locator(".cp-pdc-result");
        await approvedResult.waitFor({ state: "visible", timeout: 12_000 });
        const approvedText = (await approvedResult.textContent()) || "";
        assert.match(approvedText, /已保存|已批准执行/, `Expected approved receipt text, got: ${approvedText}`);

        // 2) Reject flow: real propose_resource_change(kind='plan_task', op='create') -> T2 PolicyDecisionCard
        await composer.fill("请创建一个练习任务用于验证审批驳回流程 [HITL_REJECT_TASK]");
        await sendBtn.click();

        const rejectCard = page
          .locator('.cp-pdc-card[data-risk-tier="T2"]')
          .filter({ hasText: env.markers.hitlTaskTitle })
          .last();
        await rejectCard.waitFor({ state: "visible", timeout: 25_000 });
        const rejectBtn = rejectCard.locator("button.cp-hitl-btn--reject");
        await rejectBtn.waitFor({ state: "visible", timeout: 10_000 });
        await rejectBtn.click();

        const rejectedResult = rejectCard.locator(".cp-pdc-result--rejected");
        await rejectedResult.waitFor({ state: "visible", timeout: 12_000 });
        assert.match((await rejectedResult.textContent()) || "", /已驳回/);

        await saveAuditScreenshot(page, screenshotDir, "j02_hitl_approve_and_reject.png");

        // 3) Reload and verify both HITL states persisted from DB (no stale PENDING buttons)
        await page.reload({ waitUntil: "networkidle" });
        const reloadedApproveCard = page
          .locator('.cp-pdc-card[data-risk-tier="T2"]')
          .filter({ hasText: env.markers.hitlNoteTitle })
          .last();
        await reloadedApproveCard.locator(".cp-pdc-result").waitFor({ state: "visible", timeout: 12_000 });
        assert.match((await reloadedApproveCard.locator(".cp-pdc-result").textContent()) || "", /已保存|已批准执行/);
        assert.equal(await reloadedApproveCard.locator("button.cp-hitl-btn--approve").count(), 0);

        const reloadedRejectCard = page
          .locator('.cp-pdc-card[data-risk-tier="T2"]')
          .filter({ hasText: env.markers.hitlTaskTitle })
          .last();
        await reloadedRejectCard.locator(".cp-pdc-result--rejected").waitFor({ state: "visible", timeout: 12_000 });
        assert.match((await reloadedRejectCard.locator(".cp-pdc-result--rejected").textContent()) || "", /已驳回/);
        assert.equal(await reloadedRejectCard.locator("button.cp-hitl-btn--reject").count(), 0);
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J2.4 Sidebar session switching & reload persistence",
      async () => {
        const seededLink = page.locator('aside a[href^="/chat/"]', { hasText: "Hybrid RAG 检索与 RRF 预习" }).first();
        await seededLink.waitFor({ state: "visible", timeout: 10_000 });
        await seededLink.click();
        await page.waitForURL(new RegExp(`/chat/${env.seeded.chatSessionId}$`), { timeout: 10_000 });
        await page.locator(".ia-chat-assistant").first().waitFor({ state: "visible", timeout: 10_000 });
        const seededAssist = (await page.locator(".ia-chat-assistant").first().textContent()) || "";
        assert.ok(seededAssist.includes("倒数秩平滑融合"), `Seeded session reply mismatch: ${seededAssist}`);

        // Switch back via sidebar link to our created session and reload to verify persistence
        const createdId = createdSessionUrl.match(/\/chat\/(\d+)$/)?.[1];
        assert.ok(createdId, `Missing created session id in ${createdSessionUrl}`);
        const createdLink = page.locator(`aside a[href="/chat/${createdId}"]`).first();
        await createdLink.waitFor({ state: "visible", timeout: 10_000 });
        await createdLink.click();
        await page.waitForURL(new RegExp(`/chat/${createdId}$`), { timeout: 10_000 });
        await page.reload({ waitUntil: "networkidle" });
        await page.locator(".ia-chat-assistant .ia-chat-prose").first().waitFor({ state: "visible", timeout: 10_000 });
        await telemetry.assertClean("J2 chat streaming, tools, feedback, HITL & session switching");
      },
      { page, screenshotDir },
    );

    return { journey: "02-chat-streaming-tools-hitl", ok: true, flows };
  } finally {
    await context.close();
  }
}
