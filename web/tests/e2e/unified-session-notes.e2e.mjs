import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";
import { requireChromiumExecutable } from "./chromium.mjs";
import { measureUiInPage } from "./helpers/measureUiProbe.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = path.resolve(__dirname, "..", "..");
const DIST_DIR = path.join(WEB_ROOT, "dist");
const SCREENSHOT_DIR = process.env.QA_SCREENSHOT_DIR || "";

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".woff2": "font/woff2",
  ".woff": "font/woff",
  ".ttf": "font/ttf",
};

function readJsonBody(req) {
  return new Promise((resolve) => {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      try {
        resolve(JSON.parse(Buffer.concat(chunks).toString("utf-8") || "{}"));
      } catch {
        resolve({});
      }
    });
  });
}

function buildLongMessages(turns = 8) {
  const out = [];
  let id = 100;
  for (let i = 1; i <= turns; i += 1) {
    out.push({
      id: id++,
      role: "user",
      agent_role: "coach",
      content: `第 ${i} 轮追问：高并发 RAG 在 2C2G 上如何权衡 BM25、向量召回与 Cross-Encoder 精排候选池？`,
      status: "completed",
      attempt: 1,
      created_at: `2026-12-28T10:0${i % 10}:00Z`,
    });
    out.push({
      id: id++,
      role: "assistant",
      agent_role: "coach",
      content: `第 ${i} 轮架构拆解：\n\n1. 先通过 PostgreSQL BM25 与远程 Embedding 做双路召回，避免 2C2G 常驻 ONNX 模型。\n2. RRF 按 \`1 / (k + rank)\` 融合双路排名，推荐先在隔离 DEV 集标定 \`k=60\`。\n3. 精排池控制在 Top-20 以守住 P99 延迟边界。`,
      status: "completed",
      attempt: 1,
      model: "deepseek-chat",
      created_at: `2026-12-28T10:0${i % 10}:12Z`,
    });
  }
  return out;
}

function startMockServer() {
  const messages = buildLongMessages(8);
  let noteJobs = [];
  let pollHits = 0;
  let nextJobId = 500;
  let noteExists = false;
  let coveredIds = [];
  let forceFullSeen = false;
  let requestIdsSeen = [];

  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url || "/", "http://127.0.0.1");
    const pathname = url.pathname;
    const method = (req.method || "GET").toUpperCase();

    if (!pathname.startsWith("/api/v1/")) {
      const cleanRel = pathname.replace(/^\/+/, "");
      const target = cleanRel ? path.join(DIST_DIR, cleanRel) : path.join(DIST_DIR, "index.html");
      const filePath =
        fs.existsSync(target) && fs.statSync(target).isFile()
          ? target
          : path.join(DIST_DIR, "index.html");
      const ext = path.extname(filePath);
      res.writeHead(200, { "Content-Type": MIME[ext] || "application/octet-stream" });
      fs.createReadStream(filePath).pipe(res);
      return;
    }

    const sendJson = (obj, status = 200) => {
      res.writeHead(status, { "Content-Type": "application/json; charset=utf-8" });
      res.end(JSON.stringify(obj));
    };

    if (pathname === "/api/v1/auth/providers") return sendJson({ local_enabled: true, oauth_providers: [] });
    if (pathname === "/api/v1/auth/me") {
      return sendJson({
        authenticated: true,
        account: { id: 1, display_name: "Standard Learner", email: "learner@example.local", is_owner: false },
        workspace: { id: 1, slug: "personal", name: "个人工作空间", is_demo: false },
        identities: [],
        requires_onboarding: false,
        require_account: false,
        demo_readonly: false,
      });
    }
    if (pathname === "/api/v1/onboarding/state") {
      return sendJson({
        onboarding: {
          version: 2,
          total_steps: 3,
          steps_status: { profile: true, model: true, pair: true },
          wizard_completed_at: "2026-01-01T00:00:00Z",
          tour_completed_at: "2026-01-01T00:00:00Z",
          checklist_dismissed: true,
          should_show_wizard: false,
          should_show_tour: false,
          show_checklist: false,
          account_registered: true,
        },
        workspace: {
          id: 1,
          slug: "personal",
          name: "个人工作空间",
          pack_id: "ai-engineering",
          industry_key: "tech_ai",
          default_practical_format: "code",
          show_repo_connector: true,
          target_role: "AI Agent 工程师",
          target_level: "senior",
          is_demo: false,
          has_existing_profile: true,
        },
        llm: { configured: true, source: "byok", provider: "deepseek", model: "deepseek-chat" },
        checklist: { completed_count: 4, total_count: 4 },
      });
    }
    if (pathname === "/api/v1/settings/overview") {
      return sendJson({
        account: { display_name: "Standard Learner", email: "learner@example.local" },
        workspace: { id: 1, slug: "personal", name: "个人工作空间", is_demo: false, created_at: "2026-01-01T00:00:00Z" },
        members: [],
        counts: { evidence: 2, memory: 1, tasks: 0, questions: 4, imports_review: 0, exams: 0, drafts: 0, publications: 0 },
        connections: { llm: { active: true, provider: "deepseek", model: "deepseek-chat" } },
      });
    }
    if (pathname === "/api/v1/settings/models") {
      return sendJson({
        default_model_id: "deepseek::deepseek-chat",
        fast_model_id: "deepseek::deepseek-chat",
        models: [
          {
            id: "deepseek::deepseek-chat",
            model: "deepseek-chat",
            label: "DeepSeek Chat",
            provider_id: "deepseek",
            provider: "deepseek",
            enabled: true,
            has_key: true,
            capabilities: { vision: false, native_pdf: false, reasoning: false },
          },
        ],
        providers: [],
      });
    }
    if (pathname === "/api/v1/settings/llm" || pathname === "/api/v1/settings/llm/readiness") {
      return sendJson({ active: true, ready: true, configured: true, provider: "deepseek", model: "deepseek-chat" });
    }
    if (pathname === "/api/v1/packs") {
      return sendJson({
        default_pack_id: "ai-engineering",
        packs: [{ id: "ai-engineering", name: "AI 工程", capabilities: { repo_scan: true, sandbox: true } }],
      });
    }
    if (pathname === "/api/v1/runtime/capabilities") {
      return sendJson({
        topology: "self_hosted",
        security_tier: "standard",
        require_account: false,
        demo_readonly: false,
        paired_device_ids: [],
      });
    }
    if (pathname === "/api/v1/devices") return sendJson({ items: [], total_count: 0, online_count: 0, queued_tasks_count: 0 });
    if (pathname === "/api/v1/devices/approvals/pending") return sendJson({ items: [], total_count: 0 });
    if (pathname === "/api/v1/tasks") return sendJson({ concurrency: { active: 0, limit: 3 }, tasks: [] });
    if (pathname === "/api/v1/audio/capabilities") return sendJson({ tts_configured: false, asr_configured: false, browser_fallback: true });
    if (pathname === "/api/v1/study/skills") return sendJson({ items: [] });

    if (pathname === "/api/v1/study/sessions" && method === "GET") {
      return sendJson({
        items: [{ id: 1, title: "RAG 混合检索与重排架构深挖（生产级长标题压力测试）", is_generating: false }],
      });
    }
    if (pathname === "/api/v1/study/sessions/1" && method === "GET") {
      return sendJson({
        id: 1,
        title: "RAG 混合检索与重排架构深挖（生产级长标题压力测试）",
        status: "active",
        active_mode: "free",
        context: {},
        messages,
      });
    }

    if (pathname === "/api/v1/study/sessions/1/note-jobs" && method === "GET") {
      const activeIds = messages.map((m) => m.id);
      const coveredSet = new Set(coveredIds);
      const newMsgs = noteExists ? messages.filter((m) => !coveredSet.has(m.id)) : messages;
      const newTurnCount = newMsgs.filter((m) => m.role === "assistant").length;
      return sendJson({
        items: noteJobs,
        session_summary: {
          has_note: noteExists,
          note_id: noteExists ? 88 : null,
          note_title: noteExists ? "RAG 混合检索与重排架构复盘" : null,
          version_id: noteExists ? 12 : null,
          updated_at: noteExists ? "2026-12-28T10:30:00Z" : null,
          active_message_count: activeIds.length,
          covered_message_count: coveredIds.length,
          new_message_count: newMsgs.length,
          new_turn_count: newTurnCount,
          can_organize: true,
        },
      });
    }

    if (pathname === "/api/v1/study/sessions/1/note-jobs" && method === "POST") {
      const body = await readJsonBody(req);
      requestIdsSeen.push(body.request_id);
      if (body.force_full) forceFullSeen = true;
      pollHits = 0;
      const job = {
        id: nextJobId++,
        session_id: 1,
        status: "RUNNING",
        stage: "synthesizing",
        note_id: 88,
        version_id: null,
        request_id: body.request_id,
        conflict: false,
        message_ids: messages.map((m) => m.id),
        error: null,
      };
      noteJobs = [job, ...noteJobs];
      return sendJson(job, 202);
    }

    const jobMatch = /^\/api\/v1\/study\/note-jobs\/(\d+)$/.exec(pathname);
    if (jobMatch && method === "GET") {
      const jid = Number(jobMatch[1]);
      const job = noteJobs.find((j) => j.id === jid);
      if (!job) return sendJson({ detail: "Not found" }, 404);
      pollHits += 1;
      if (pollHits >= 2) {
        job.status = "SUCCEEDED";
        job.stage = null;
        job.version_id = 12;
        noteExists = true;
        coveredIds = messages.map((m) => m.id);
      }
      return sendJson(job);
    }

    // Fallback for any auxiliary library/context fetches
    return sendJson({ items: [] });
  });

  return {
    server,
    addNewTurns(n = 2) {
      let nextId = messages[messages.length - 1].id + 1;
      for (let i = 0; i < n; i += 1) {
        messages.push({
          id: nextId++,
          role: "user",
          agent_role: "coach",
          content: `补充追问 ${i + 1}：无 Key 本地模式下如何降级？`,
          status: "completed",
          attempt: 1,
          created_at: "2026-12-28T10:40:00Z",
        });
        messages.push({
          id: nextId++,
          role: "assistant",
          agent_role: "coach",
          content: `补充回答 ${i + 1}：降级为 PostgreSQL BM25 词法召回 + 覆盖率双门控。`,
          status: "completed",
          attempt: 1,
          model: "deepseek-chat",
          created_at: "2026-12-28T10:40:10Z",
        });
      }
    },
    getMetrics() {
      return { forceFullSeen, requestIdsSeen };
    },
  };
}

async function run() {
  assert.ok(fs.existsSync(path.join(DIST_DIR, "index.html")), "web/dist missing; run npm run build first");
  const mock = startMockServer();
  await new Promise((resolve) => mock.server.listen(0, "127.0.0.1", resolve));
  const { port } = mock.server.address();
  const baseUrl = `http://127.0.0.1:${port}`;

  const browser = await chromium.launch({ executablePath: requireChromiumExecutable(), headless: true });
  try {
    // 1. Desktop 1440x900 Light & Dark: sticky bar stays pinned after scrolling, 4-state note flow, overflow menu, zero per-message SaveNote
    const desktopCtx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "zh-CN" });
    const page = await desktopCtx.newPage();
    const consoleErrors = [];
    page.on("pageerror", (e) => consoleErrors.push(String(e)));

    await page.goto(`${baseUrl}/chat/1`, { waitUntil: "networkidle" });
    await page.waitForSelector('[data-testid="chat-session-sticky-header"]');
    await page.waitForSelector('[data-testid="session-header-note-btn"]');

    // Zero per-message SaveNote buttons
    assert.equal(await page.locator(".ia-chat-note").count(), 0, "Per-message SaveNote must be retired");
    assert.equal(await page.locator('[data-testid^="message-synthesize-note-btn-"]').count(), 0);

    // Scroll chat container all the way to the bottom -> sticky header MUST remain visible at top!
    await page.evaluate(() => {
      const el = document.querySelector(".ia-chat-scroll");
      if (el) el.scrollTop = el.scrollHeight;
    });
    const headerBoxAfterScroll = await page.locator('[data-testid="chat-session-sticky-header"]').boundingBox();
    assert.ok(headerBoxAfterScroll && headerBoxAfterScroll.y >= 40 && headerBoxAfterScroll.y <= 70, `Sticky header scrolled away: ${JSON.stringify(headerBoxAfterScroll)}`);

    // Click primary Compile Notes -> RUNNING ("提炼结构…") -> SUCCEEDED ("查看笔记")
    const noteBtn = page.locator('[data-testid="session-header-note-btn"]');
    assert.match(await noteBtn.innerText(), /整理笔记/);
    await noteBtn.click();
    await page.waitForFunction(() => {
      const btn = document.querySelector('[data-testid="session-header-note-btn"]');
      return btn && /提炼结构|整理中/.test(btn.textContent || "");
    });
    await page.waitForFunction(
      () => {
        const btn = document.querySelector('[data-testid="session-header-note-btn"]');
        return btn && /查看笔记/.test(btn.textContent || "");
      },
      { timeout: 10000 },
    );

    // Simulate +2 new conversation turns -> button switches to "更新笔记 +2"
    mock.addNewTurns(2);
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector('[data-testid="session-header-note-btn"]');
    assert.match(await noteBtn.innerText(), /更新笔记 \+2/);

    // Measure Desktop Light geometry & 5-point hit-testing
    const desktopLightMeasure = await measureUiInPage(page, {
      targets: {
        stickyHeader: '[data-testid="chat-session-sticky-header"]',
        noteBtn: '[data-testid="session-header-note-btn"]',
        voiceBtn: '[data-testid="header-voice-companion-btn"]',
        studyBtn: '[data-testid="header-study-pane-btn"]',
        moreBtn: '[data-testid="session-header-more-btn"]',
      },
    });
    assert.equal(desktopLightMeasure.viewport.overflowX, 0, "Desktop Light has horizontal overflow");
    assert.equal(desktopLightMeasure.targets.noteBtn.hits.center, "own");
    assert.equal(desktopLightMeasure.targets.moreBtn.hits.center, "own");

    // Open overflow menu -> verify items & click forceFull
    await page.locator('[data-testid="session-header-more-btn"]').click();
    await page.waitForSelector('[data-testid="session-header-more-menu"]');
    assert.equal(await page.locator('[data-testid="session-more-open-note"]').count(), 1);
    assert.equal(await page.locator('[data-testid="session-more-force-full-note"]').count(), 1);
    assert.equal(await page.locator('[data-testid="header-delete-session-btn"]').count(), 1);
    if (SCREENSHOT_DIR) {
      await page.screenshot({ path: path.join(SCREENSHOT_DIR, "qa-desktop-1440-light.png") });
    }
    await page.locator('[data-testid="session-more-force-full-note"]').click();
    await page.waitForFunction(() => {
      const btn = document.querySelector('[data-testid="session-header-note-btn"]');
      return btn && /提炼结构|整理中/.test(btn.textContent || "");
    });
    assert.equal(mock.getMetrics().forceFullSeen, true, "Overflow menu force_full did not send force_full: true");
    await page.waitForFunction(
      () => /查看笔记/.test(document.querySelector('[data-testid="session-header-note-btn"]')?.textContent || ""),
      { timeout: 10000 },
    );

    // Switch to Dark mode (Pine-Soot) & capture screenshot
    await page.locator('[data-testid="workspace-theme-night"]').click();
    await page.waitForTimeout(200);
    if (SCREENSHOT_DIR) {
      await page.screenshot({ path: path.join(SCREENSHOT_DIR, "qa-desktop-1440-dark.png") });
    }
    assert.equal(consoleErrors.length, 0, `Desktop console/page errors: ${consoleErrors.join("; ")}`);
    await desktopCtx.close();

    // 2. Mobile Viewports: 360x680 Android 扣栏, 390x700 iPhone 扣栏, 320x568 ultra-narrow (Light & Dark)
    mock.addNewTurns(1); // so mobile badge shows "+1"
    const mobileSpecs = [
      { name: "mobile-360-light", width: 360, height: 680, dark: false },
      { name: "mobile-360-dark", width: 360, height: 680, dark: true },
      { name: "mobile-390-light", width: 390, height: 700, dark: false },
      { name: "mobile-390-dark", width: 390, height: 700, dark: true },
      { name: "mobile-320-light", width: 320, height: 568, dark: false },
    ];

    for (const spec of mobileSpecs) {
      const ctx = await browser.newContext({
        viewport: { width: spec.width, height: spec.height },
        hasTouch: true,
        isMobile: true,
        locale: "zh-CN",
      });
      const mPage = await ctx.newPage();
      await mPage.goto(`${baseUrl}/chat/1`, { waitUntil: "networkidle" });
      await mPage.waitForSelector('[data-testid="mobile-topbar-note-btn"]');
      if (spec.dark) {
        // Switch to genuine Pine-Soot Dark theme via the real MobileMoreSheet theme control
        await mPage.locator('[data-testid="mobile-topbar-more-trigger"]').click();
        await mPage.waitForSelector('[data-testid="mobile-topbar-more-sheet"]');
        await mPage.locator('[data-testid="mobile-topbar-more-sheet"] button:has-text("松烟")').click();
        await mPage.waitForFunction(() => document.querySelector(".interview-app")?.getAttribute("data-interview-theme") === "dark");
        await mPage.locator('[data-testid="mobile-topbar-more-sheet"] button[aria-label*="关闭"]').click();
        await mPage.waitForTimeout(150);
      }

      // Assert ZERO second sticky header on mobile normal chat!
      assert.equal(
        await mPage.locator('[data-testid="chat-session-sticky-header"]').count(),
        0,
        `${spec.name}: must NOT render second sticky header on mobile`,
      );

      const probe = await measureUiInPage(mPage, {
        targets: {
          topbar: ".ia-topbar",
          noteBtn: '[data-testid="mobile-topbar-note-btn"]',
          moreBtn: '[data-testid="mobile-topbar-more-trigger"]',
          chatScroll: ".ia-chat-scroll",
        },
      });
      assert.equal(probe.viewport.overflowX, 0, `${spec.name}: horizontal overflow ${probe.viewport.overflowX}px`);
      assert.ok(probe.targets.topbar.box.h <= 56, `${spec.name}: topbar too tall (${probe.targets.topbar.box.h}px)`);
      assert.ok(probe.targets.noteBtn.box.h >= 44, `${spec.name}: note touch target < 44px (${probe.targets.noteBtn.box.h}px)`);
      assert.equal(probe.targets.noteBtn.style.borders[1], 0, `${spec.name}: right border whisker detected`);
      assert.equal(probe.targets.noteBtn.style.borders[3], 0, `${spec.name}: left border whisker detected`);
      assert.equal(probe.targets.noteBtn.hits.center, "own", `${spec.name}: noteBtn center hit blocked`);
      const contentPct = (probe.targets.chatScroll.box.h / spec.height) * 100;
      assert.ok(contentPct >= 50, `${spec.name}: chat content above-fold ratio ${contentPct.toFixed(1)}% < 50%`);

      if (SCREENSHOT_DIR && (spec.width === 360 || spec.width === 390)) {
        await mPage.screenshot({ path: path.join(SCREENSHOT_DIR, `qa-${spec.name}.png`) });
      }

      // Open MobileMoreSheet -> verify Current Session group renders cleanly
      if (spec.width === 390) {
        await mPage.locator('[data-testid="mobile-topbar-more-trigger"]').click();
        await mPage.waitForSelector('[data-testid="mobile-more-session-section"]');
        assert.equal(await mPage.locator('[data-testid="mobile-more-session-note"]').count(), 1);
        assert.equal(await mPage.locator('[data-testid="mobile-more-session-study"]').count(), 1);
        assert.equal(await mPage.locator('[data-testid="mobile-more-session-delete"]').count(), 1);
        if (SCREENSHOT_DIR) {
          await mPage.screenshot({ path: path.join(SCREENSHOT_DIR, `qa-${spec.name}-sheet.png`) });
        }
      }
      await ctx.close();
    }

    console.log(
      JSON.stringify(
        {
          ok: true,
          desktop_overflow_x: desktopLightMeasure.viewport.overflowX,
          desktop_sticky_y: Math.round(headerBoxAfterScroll.y),
          mobile_viewports_verified: mobileSpecs.map((s) => s.name),
          force_full_verified: mock.getMetrics().forceFullSeen,
        },
        null,
        2,
      ),
    );
  } finally {
    await browser.close();
    mock.server.close();
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
