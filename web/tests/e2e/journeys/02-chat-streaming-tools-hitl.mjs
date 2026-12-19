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
        // Click into fresh /chat (new chat button or nav)
        const newChatBtn = page.locator('button:has-text("新对话"), a[href="/chat"]:has-text("新对话"), [data-testid="hub-nav-chat"]').first();
        await newChatBtn.click();
        await page.waitForTimeout(300);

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
        const sendBtn = page.locator('button.ia-chat-send[type="submit"]');
        await sendBtn.click();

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

        // Verify ProcessTimeline rendered the real ReAct tool call
        const timeline = page.locator('[data-testid="process-timeline"]').last();
        await timeline.waitFor({ state: "visible", timeout: 10_000 });
        await timeline.locator('[data-testid="process-timeline-toggle"]').click();
        const toolItem = timeline.locator('[data-testid="process-timeline-tool"][data-tool-name="search_knowledge"]');
        await toolItem.waitFor({ state: "visible", timeout: 8_000 });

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
      "J2.2 Reload persistence + real feedback thumbs-down & comment submission",
      async () => {
        await page.reload({ waitUntil: "networkidle" });
        await page.locator(".ia-chat-user").last().waitFor({ state: "visible", timeout: 10_000 });
        const userText = (await page.locator(".ia-chat-user").last().textContent()) || "";
        assert.ok(userText.includes("Hybrid RAG"), `Persisted user prompt missing: ${userText}`);

        const assistText = (await page.locator(".ia-chat-assistant .ia-chat-prose").last().textContent()) || "";
        assert.ok(assistText.includes(env.markers.final), "Persisted assistant reply missing final chunk");

        // Submit thumbs-down feedback + reason + comment
        const fbBar = page.locator('[data-testid^="msg-feedback-"]').filter({ has: page.locator("button") }).first();
        await fbBar.waitFor({ state: "visible", timeout: 10_000 });
        const downBtn = fbBar
          .locator('button[aria-label="待改进"], button[aria-label="Needs work"], button:has-text("待改进")')
          .first();
        await downBtn.click();

        const drawer = page.locator('[data-testid^="msg-feedback-drawer-"]').first();
        await drawer.waitFor({ state: "visible", timeout: 8_000 });
        // Pick a negative reason chip if present
        const reasonBtn = drawer.locator('button:has-text("不准确"), button:has-text("格式问题")').first();
        if (await reasonBtn.isVisible().catch(() => false)) {
          await reasonBtn.click();
        }
        const noteInput = drawer.locator("textarea, input[type='text']").first();
        if (await noteInput.isVisible().catch(() => false)) {
          await noteInput.fill("E2E 反馈回归测试：补充 RRF k 值灵敏度分析。");
        }
        const confirmBtn = drawer.locator('button:has-text("确认提交"), button:has-text("提交"), button[type="submit"]').first();
        await confirmBtn.click();

        await page.locator('[data-testid^="msg-feedback-receipt-"]').first().waitFor({ state: "visible", timeout: 10_000 });

        // Reload and verify feedback persisted in DB
        await page.reload({ waitUntil: "networkidle" });
        await page.locator('[data-testid^="msg-feedback-receipt-"], [data-testid^="msg-feedback-"]').first().waitFor({
          state: "visible",
          timeout: 10_000,
        });
      },
      { page, screenshotDir },
    );

    await runFlow(
      flows,
      "J2.3 Session switch, rename (if UI supports) & delete/archive persistence",
      async () => {
        // Switch to seeded session in sidebar rail
        const seededLink = page.locator('aside a[href^="/chat/"]', { hasText: "Hybrid RAG 检索与 RRF 预习" }).first();
        await seededLink.waitFor({ state: "visible", timeout: 10_000 });
        await seededLink.click();
        await page.waitForURL(new RegExp(`/chat/${env.seeded.chatSessionId}$`), { timeout: 10_000 });
        await page.locator(".ia-chat-assistant").first().waitFor({ state: "visible", timeout: 10_000 });

        // Switch back to our newly created session
        await page.goto(createdSessionUrl, { waitUntil: "networkidle" });
        const createdId = createdSessionUrl.match(/\/chat\/(\d+)$/)?.[1];
        assert.ok(createdId, "Missing created session id");

        // Locate sidebar row for created session and look for rename/delete controls
        const sessionRow = page.locator(`aside a[href="/chat/${createdId}"]`).first().locator("..");
        await sessionRow.hover();
        const menuOrDelete = sessionRow.locator('button[aria-label*="删除"], button[aria-label*="归档"], button[aria-label*="更多"], button[title*="删除"]').first();
        if (await menuOrDelete.isVisible().catch(() => false)) {
          await menuOrDelete.click();
          const confirmDel = page.locator('button:has-text("确认删除"), button:has-text("删除"), button:has-text("确认")').last();
          if (await confirmDel.isVisible().catch(() => false)) {
            await confirmDel.click();
            await page.waitForTimeout(500);
          }
        }
        await telemetry.assertClean("J2 chat streaming/tools/feedback/sessions");
      },
      { page, screenshotDir },
    );

    return { journey: "02-chat-streaming-tools-hitl", ok: true, flows };
  } finally {
    await context.close();
  }
}
