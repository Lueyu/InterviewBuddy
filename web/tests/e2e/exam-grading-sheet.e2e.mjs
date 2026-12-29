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
const SAVE_SCREENSHOTS_DIR = process.env.SAVE_SCREENSHOTS_DIR || "";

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

function createExamFixtures() {
  const aiPack = {
    id: "ai-engineering",
    version: "1.0.0",
    name_zh: "互联网技术 / AI",
    name_en: "Tech & AI Engineering",
    description_zh: "后端、全栈、AI Agent 与大模型应用研发",
    description_en: "Backend, Full-stack, AI Agent & LLM engineering",
    industry_key: "tech_ai",
    legacy_industry_aliases: ["general"],
    default_practical_format: "code",
    is_default: true,
    tracks: [
      {
        id: "ai_agent",
        name_zh: "AI Agent 应用开发工程师",
        name_en: "AI Agent Application Engineer",
        description_zh: "Agent 编排、RAG 检索与评测",
        description_en: "Agent orchestration, RAG & evaluation",
        default_level: "senior",
        focus_domains: ["rag", "agent_orchestration"],
      },
    ],
    allowed_tools: ["search_knowledge"],
    workflows: ["exam", "grill", "mock"],
    pack_skills: ["sysdesign"],
    skills: [],
    ui_capabilities: {
      code_ide: true,
      repo_scan: true,
      docker_sandbox: true,
      sandbox: true,
      case_exhibit: false,
      pptx_redaction: false,
      voice_asr: true,
      online_podcast: true,
    },
    project_dimensions: ["architecture", "tradeoffs"],
    settings_defaults: {},
  };

  // Exam 501: Exact replica of user screenshot scenario (AI-live unassigned, 5 Qs, 6.9375/25, multi-choice + open + single + fill-blank + unanswered code)
  const report501 = {
    id: 501,
    title: "模拟考试 (AI 实时出卷) · 租户企业客服与编程助手多轮 Agent 的 Prefix KV-Cache 失效排查、4-Zone 上下文与动态权限治理",
    kind: "ai_live",
    status: "COMPLETED",
    score: 27.8,
    gained_points: 6.9375,
    total_points: 25,
    started_at: "2026-12-29T01:00:00Z",
    submitted_at: "2026-12-29T01:15:00Z",
    origin_session_id: 10,
    skill_breakdown: [
      {
        skill_key: "",
        skill_name: "未归属能力域",
        q_count: 5,
        earned: 6.9375,
        max: 25,
        ratio: 0.2775,
        percentage: 27.8,
        order_nos: [1, 2, 3, 4, 5],
      },
    ],
    questions: [
      {
        order_no: 1,
        short_code: "LIVE-01",
        title: "某多租户企业客服 + 编程助手 Agent 上线后，Prefix KV-Cache 命中率长期低于 20%。排查 prompt 组装链路时，以下哪些改动会破坏「前缀逐字节一致」从而导致缓存失效？（多选）",
        qtype: "multi_choice",
        answer_format: "multi_choice",
        skill: "未归属能力域",
        skill_key: "",
        ai_live: true,
        options: [
          "在 system 段首注入 `当前时间: {now}` 与随机 `request_id`，每轮请求文本都不同",
          "工具清单按本轮鉴权结果动态过滤后序列化，且 tools 数组顺序随权限集合变化而变化",
          "会话超长时从最早的历史消息开始裁剪，或用摘要替换头部若干轮消息",
          "在每轮对话末尾追加新的 user 消息与工具返回结果，历史前缀保持原样",
          "对工具参数 schema 做 canonical JSON 序列化并绑定固定版本号",
        ],
        correct_choice_indices: [0, 1, 2],
        reference_answer:
          "<p>正确选项为 A、B、C。Prefix KV-Cache 命中要求「从第一个 token 起逐字节相同」：时间戳/随机 ID 位于最前缀会让整段缓存全量失效；动态过滤的 tools 若排在稳定前缀区且顺序不稳定，等价于每轮换前缀；从头部裁剪或用摘要替换早期历史会改写前缀中段，其后所有 token 缓存全部作废。选项 D 只在尾部追加，前缀不变；选项 E 的 canonical 序列化 + 版本绑定是提升命中率的治理手段。</p>",
        provenance: { source: "ai_live", ai_live: true, question_version: "qv-501-1", rubric_version: "mcq-multi-v1" },
        frozen: { rubric: { rubric_version: "mcq-multi-v1", max_points: 5, criteria: [] } },
        answer: {
          structured_answer: { choice_indices: [0, 1] },
          points: 3.3333,
          max_points: 5,
          verdict: "PARTIAL",
          feedback: { judge_reasoning: "按冻结的选择题正确选项确定性比较。" },
        },
      },
      {
        order_no: 2,
        short_code: "LIVE-02",
        title: "多租户场景下如何做到动态工具权限控制，同时维持 Prefix KV-Cache 命中率稳定在 85% 以上？",
        qtype: "open",
        answer_format: "open",
        skill: "未归属能力域",
        skill_key: "",
        ai_live: true,
        reference_answer:
          "<p>保持会话级常量工具集与固定 System 前缀不变，将实时租户权限、设备遥测放进每轮末尾动态尾注，并在 Tool Dispatch 执行层实施强权限校验。</p>",
        provenance: { source: "ai_live", ai_live: true, question_version: "qv-501-2", rubric_version: "open-v2" },
        answer: {
          text_answer: "把当前用户的权限表拼进 system prompt 头部，每轮根据角色重新组装 tools 列表，超过上下文上限就截断最早两轮对话。",
          points: 1.1042,
          max_points: 5,
          verdict: "WRONG",
          feedback: {
            judge_reasoning: "把动态权限放入前缀并动态重排工具集会导致缓存全量失效。",
            missed_points: [
              "常量工具集 + 执行层鉴权",
              "动态状态放尾部尾注而非前缀",
            ],
            criterion_scores: [
              {
                criterion_id: "c_const_tools",
                title: "常量工具集 + 执行层鉴权",
                score: 0.5,
                max_score: 2.5,
                reasoning_summary: "原答提议每轮重排 tools 数组，导致 prefix hash 每次变化。",
                why_not_higher: "未提出在 tool dispatch 执行层做权限拦截。",
              },
            ],
          },
        },
      },
      {
        order_no: 3,
        short_code: "LIVE-03",
        title: "4-Zone 上下文架构中，哪一类信息应放在最尾部动态区以保护前序缓存？",
        qtype: "single_choice",
        answer_format: "single_choice",
        skill: "未归属能力域",
        skill_key: "",
        ai_live: true,
        options: [
          "全局系统提示词与安全红线协议",
          "全量固定排序的 Function Calling Schema 定义",
          "当前轮次设备在线状态、时间戳与权限动态尾注",
          "已沉淀的只读领域知识库核心规约",
        ],
        correct_choice_index: 2,
        reference_answer: "<p>选 C：尾部动态尾注不改动前序字节流，保护前 3 个 Zone 的 KV-Cache。</p>",
        provenance: { source: "ai_live", ai_live: true },
        answer: {
          choice_index: 1,
          points: 0,
          max_points: 5,
          verdict: "WRONG",
          feedback: { judge_reasoning: "按冻结的选择题正确选项确定性比较。" },
        },
      },
      {
        order_no: 4,
        short_code: "LIVE-04",
        title: "KV-Cache 命中依赖前缀 {{blank_0}}，而动态权限应下沉至 {{blank_1}} 执行。",
        qtype: "fill_blank",
        answer_format: "fill_blank",
        blanks_count: 2,
        skill: "未归属能力域",
        skill_key: "",
        ai_live: true,
        correct_blanks: [
          { label: "空 1", accepted_keywords: ["逐字节一致", "字节一致"] },
          { label: "空 2", accepted_keywords: ["工具执行层", "执行层"] },
        ],
        reference_answer: "<p>第 1 空为逐字节一致，第 2 空为工具执行层。</p>",
        provenance: { source: "ai_live", ai_live: true },
        answer: {
          structured_answer: { blanks: ["逐字节一致", "Prompt 模板层"] },
          points: 2.5,
          max_points: 5,
          verdict: "WRONG",
          feedback: { judge_reasoning: "第 1 空准确，第 2 空误放到了 Prompt 模板层。" },
        },
      },
      {
        order_no: 5,
        short_code: "LIVE-05",
        title: "实现一个保证工具参数 canonical JSON 序列化的签名函数，并处理嵌套字典键排序。",
        qtype: "code",
        answer_format: "code",
        code_language: "python",
        skill: "未归属能力域",
        skill_key: "",
        ai_live: true,
        reference_answer: "def canonical_json(obj):\n    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(',', ':'))",
        provenance: { source: "ai_live", ai_live: true },
        answer: {
          text_answer: "",
          points: 0,
          max_points: 5,
          verdict: "WRONG",
          feedback: {},
        },
      },
    ],
  };

  // Exam 502: Multi-skill full desktop report
  const report502 = {
    ...report501,
    id: 502,
    title: "Prefix KV-Cache 失效排查与 4-Zone 上下文治理（多能力域）",
    skill_breakdown: [
      { skill_key: "kv_cache", skill_name: "上下文工程与 KV-Cache", q_count: 2, earned: 4.6, max: 10, ratio: 0.46, percentage: 46, order_nos: [1, 4] },
      { skill_key: "tenant_sec", skill_name: "多租户权限与安全隔离", q_count: 2, earned: 1.6, max: 10, ratio: 0.16, percentage: 16, order_nos: [2, 3] },
      { skill_key: "schema_gov", skill_name: "工具 Schema 契约治理", q_count: 1, earned: 4.0, max: 5, ratio: 0.8, percentage: 80, order_nos: [5] },
    ],
    questions: report501.questions.map((q, i) => ({
      ...q,
      skill_key: i === 0 || i === 3 ? "kv_cache" : i === 1 || i === 2 ? "tenant_sec" : "schema_gov",
      skill: i === 0 || i === 3 ? "上下文工程与 KV-Cache" : i === 1 || i === 2 ? "多租户权限与安全隔离" : "工具 Schema 契约治理",
    })),
  };

  const session10 = {
    id: 10,
    title: "Prefix KV-Cache 改卷复盘",
    status: "active",
    active_mode: "free",
    context: { sources: [] },
    messages: [
      {
        id: 101,
        role: "user",
        request_id: "req-exam-10",
        content: "帮我结合刚交卷的第 1 题拆解一下 KV-Cache 失效根因。",
        status: "completed",
        sources: [],
      },
      {
        id: 102,
        role: "assistant",
        request_id: "req-exam-10",
        content: "右侧批改单已标出第 1 题你的作答（选对 A、B，漏选 C）。我们先聚焦你漏选的 C：为什么从头部裁剪历史会击穿整段前缀缓存？",
        status: "completed",
        sources: [],
      },
    ],
  };

  return {
    authProviders: {
      session_cookie_present: true,
      registration_enabled: true,
      has_any_account: true,
      require_account: false,
      demo_readonly: false,
      oauth: [],
      password_rules: { min_length: 8, max_length: 128, require_mixed_classes: false },
    },
    authMe: {
      authenticated: true,
      auth_method: "password",
      is_owner: false,
      account: {
        id: 1,
        username: "std_learner",
        display_name: "Standard Learner",
        is_owner: false,
        account_tier: "standard",
        has_password: true,
        workspace_id: 1,
        workspace_slug: "personal",
        workspace_name: "个人工作空间",
      },
      workspace: { id: 1, slug: "personal", name: "个人工作空间", is_demo: false },
      identities: [],
      requires_onboarding: false,
      require_account: false,
      demo_readonly: false,
    },
    onboardingState: {
      onboarding: {
        version: 2,
        total_steps: 3,
        steps_status: { profile: true, model: true, pair: true },
        wizard_completed_at: "2026-01-01T00:00:00Z",
        tour_completed_at: "2026-01-01T00:00:00Z",
        checklist_dismissed: true,
        focus_domains: ["rag", "agent_orchestration"],
        should_show_wizard: false,
        should_show_tour: false,
        show_checklist: false,
        account_registered: true,
        experience_imported: false,
        device_paired: true,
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
      workspace_skills: [],
      industries: [],
      seniority_levels: [],
      llm: { configured: true, source: "byok", provider: "qwen", model: "qwen4-max", presets: [] },
      checklist: { completed_count: 4, total_count: 4 },
    },
    packs: { default_pack_id: "ai-engineering", packs: [aiPack] },
    runtimeCapabilities: {
      topology: "self_hosted",
      security_tier: "standard",
      require_account: false,
      demo_readonly: false,
      paired_device_ids: ["dev-local-1"],
      sandbox_execution_supported: true,
      device_execution_available: true,
    },
    settingsModels: {
      default_model_id: "qwen::qwen4-max",
      fast_model_id: "qwen::qwen4-max",
      models: [{ id: "qwen::qwen4-max", model: "qwen4-max", label: "qwen4-max", provider_id: "qwen", provider: "qwen", enabled: true, has_key: true, capabilities: { vision: false, native_pdf: false, reasoning: true } }],
      providers: [],
    },
    reports: { 501: report501, 502: report502 },
    session10,
  };
}

function startStaticAndApiServer(fixtures) {
  const indexHtml = fs.readFileSync(path.join(DIST_DIR, "index.html"), "utf-8");
  const server = http.createServer((req, res) => {
    const urlObj = new URL(req.url || "/", "http://127.0.0.1");
    const pathname = urlObj.pathname;
    const json = (body, status = 200) => {
      res.writeHead(status, { "Content-Type": "application/json; charset=utf-8" });
      res.end(JSON.stringify(body));
    };

    if (pathname.startsWith("/api/v1/")) {
      const apiPath = pathname.slice("/api/v1".length);
      if (apiPath === "/auth/providers") return json(fixtures.authProviders);
      if (apiPath === "/auth/me") return json(fixtures.authMe);
      if (apiPath === "/onboarding/state") return json(fixtures.onboardingState);
      if (apiPath === "/packs") return json(fixtures.packs);
      if (apiPath === "/runtime/capabilities") return json(fixtures.runtimeCapabilities);
      if (apiPath === "/settings/models") return json(fixtures.settingsModels);
      if (apiPath === "/devices" || apiPath === "/devices/approvals" || apiPath === "/tasks" || apiPath === "/study/notes" || apiPath === "/projects") {
        return json({ items: [], devices: [], approvals: [], tasks: [] });
      }
      if (apiPath === "/study/sessions") return json({ items: [fixtures.session10], sessions: [fixtures.session10] });
      if (apiPath === "/study/sessions/10") return json(fixtures.session10);
      if (apiPath === "/study/sessions/10/messages") return json({ messages: fixtures.session10.messages });
      if (apiPath === "/exams") return json({ history: Object.values(fixtures.reports) });
      const mReport = /^\/exams\/(\d+)\/report$/.exec(apiPath);
      if (mReport && fixtures.reports[Number(mReport[1])]) return json(fixtures.reports[Number(mReport[1])]);
      const mExam = /^\/exams\/(\d+)$/.exec(apiPath);
      if (mExam && fixtures.reports[Number(mExam[1])]) return json(fixtures.reports[Number(mExam[1])]);
      return json({ items: [] });
    }

    const rel = pathname === "/" ? "index.html" : pathname.replace(/^\/+/, "");
    const candidate = path.join(DIST_DIR, rel);
    if (candidate.startsWith(DIST_DIR) && fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
      const ext = path.extname(candidate);
      res.writeHead(200, { "Content-Type": MIME[ext] || "application/octet-stream" });
      fs.createReadStream(candidate).pipe(res);
      return;
    }
    res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
    res.end(indexHtml);
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      resolve({ server, baseUrl: `http://127.0.0.1:${addr.port}` });
    });
  });
}

async function setTheme(page, theme) {
  await page.addInitScript((t) => {
    localStorage.setItem("interviewbuddy-theme", t);
    localStorage.setItem("cp_interview_theme", t);
    localStorage.setItem("ib-interview-theme", t);
    localStorage.setItem("interview-theme", t);
  }, theme);
}

async function applyLiveTheme(page, theme) {
  await page.evaluate((t) => {
    const app = document.querySelector(".interview-app");
    if (app) app.setAttribute("data-interview-theme", t);
    document.documentElement.setAttribute("data-theme", t);
    document.documentElement.setAttribute("data-ib-theme", t === "dark" ? "night" : "day");
  }, theme);
  await page.waitForTimeout(120);
}

async function run() {
  assert.ok(fs.existsSync(path.join(DIST_DIR, "index.html")), "dist/index.html must exist before running E2E");
  if (SAVE_SCREENSHOTS_DIR) fs.mkdirSync(SAVE_SCREENSHOTS_DIR, { recursive: true });

  const fixtures = createExamFixtures();
  const { server, baseUrl } = await startStaticAndApiServer(fixtures);
  const executablePath = requireChromiumExecutable();
  const browser = await chromium.launch({ executablePath, headless: true });

  const metricsSummary = {};

  try {
    // 1. Desktop Chat Split Pane (1440x900) — Dark & Light (exact user screenshot scenario!)
    {
      const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
      await setTheme(ctx, "dark");
      const page = await ctx.newPage();
      const errors = [];
      page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
      page.on("console", (m) => { if (m.type() === "error") errors.push(`console.error: ${m.text()}`); });
      page.on("response", (r) => {
        if (r.url().includes("/ops/") || r.url().includes("/dev/telemetry")) errors.push(`privileged leak: ${r.url()}`);
        if (r.status() >= 400) errors.push(`http ${r.status()}: ${r.url()}`);
      });

      await page.goto(`${baseUrl}/chat/10?report=501&focus=1`, { waitUntil: "networkidle" });
      await page.locator('[data-testid="exam-review-pane-501"]').waitFor({ state: "visible", timeout: 15_000 });
      await applyLiveTheme(page, "dark");

      // Verify inline options A-E & zero boilerplate & clean score formatting & standard-user zero ShadowJudgePanel leak
      assert.equal(await page.locator('[data-testid="shadow-judge-panel"]').count(), 0, "Standard account must never mount ShadowJudgePanel");
      const paneText = (await page.locator('[data-testid="exam-review-pane-501"]').textContent()) || "";
      assert.ok(paneText.includes("6.9 / 25"), `Expected 6.9 / 25, got: ${paneText.slice(0, 300)}`);
      assert.ok(!paneText.includes("6.9375"), "Raw 6.9375 leaked!");
      assert.ok(!paneText.includes("按冻结的选择题"), "Machine boilerplate leaked!");
      assert.ok(!paneText.includes("这次评分没有逐项引用原答"), "Objective no-quote noise leaked!");
      assert.ok(!paneText.includes("未归属能力域"), "Unassigned noise leaked!");
      assert.equal(await page.locator('[data-testid="review-options-1"] > li').count(), 5);
      assert.equal(await page.locator('[data-testid="review-options-3"] > li').count(), 4);
      assert.equal(await page.locator('[data-testid="review-blanks-4"] > li').count(), 2);
      assert.equal(await page.locator('[data-testid="review-inline-answer-2"]').isVisible(), true);
      assert.equal(await page.locator('[data-testid="review-inline-answer-5"]').isVisible(), true);

      // Verify compact header stays single-row (actions do NOT wrap below title)
      const headAudit = await page.evaluate(() => {
        const head = document.querySelector(".cp-review-pane-head");
        const title = document.querySelector(".cp-review-pane-title-copy h2");
        const actions = document.querySelector(".cp-review-pane-head-actions");
        const opt = document.querySelector('[data-testid="review-options-1"] > li');
        const ans = document.querySelector('[data-testid="review-inline-answer-2"]');
        return {
          headH: head?.getBoundingClientRect().height ?? 999,
          sameBand: Math.abs((title?.getBoundingClientRect().top ?? 0) - (actions?.getBoundingClientRect().top ?? 999)) < 24,
          optBorderLeft: parseFloat(getComputedStyle(opt).borderLeftWidth),
          ansBorderLeft: parseFloat(getComputedStyle(ans).borderLeftWidth),
        };
      });
      assert.ok(headAudit.headH <= 68, `Compact header too tall (${headAudit.headH}px)`);
      assert.ok(headAudit.sameBand, "Compact header actions wrapped below title!");
      assert.ok(headAudit.optBorderLeft <= 1, `Decorative left border detected on option (${headAudit.optBorderLeft}px)`);
      assert.ok(headAudit.ansBorderLeft <= 1, `Decorative left border detected on answer box (${headAudit.ansBorderLeft}px)`);

      const mDark = await measureUiInPage(page, {
        targets: {
          pane: '[data-testid="exam-review-pane-501"]',
          ribbon: ".cp-score-ribbon",
          q1: '[data-testid="review-question-card-1"]',
          q1Opts: '[data-testid="review-options-1"]',
        },
        rows: '[data-testid^="review-question-card-"]',
      });
      assert.equal(mDark.viewport.overflowX, 0, "Desktop split dark overflowX must be 0");
      metricsSummary.splitDark = { overflowX: mDark.viewport.overflowX, headH: headAudit.headH, ribbonH: mDark.targets.ribbon.box?.h, aboveFoldPct: mDark.rows?.aboveFoldPct };

      if (SAVE_SCREENSHOTS_DIR) {
        await page.locator('[data-testid="exam-review-pane-501"]').screenshot({ path: path.join(SAVE_SCREENSHOTS_DIR, "live-01-split-dark.png") });
      }

      // Switch to Light theme and capture
      await applyLiveTheme(page, "light");
      if (SAVE_SCREENSHOTS_DIR) {
        await page.locator('[data-testid="exam-review-pane-501"]').screenshot({ path: path.join(SAVE_SCREENSHOTS_DIR, "live-02-split-light.png") });
      }

      // Real user click: filter to 失分 (4), verify Q1 (PARTIAL) disappears, then back to 全部
      await page.locator(".cp-filter-pill.is-wrong").click();
      assert.equal(await page.locator('[data-testid="review-question-card-1"]').count(), 0);
      assert.equal(await page.locator('[data-testid="review-question-card-2"]').count(), 1);
      await page.locator(".cp-filter-pill.is-neutral").click();
      assert.equal(await page.locator('[data-testid="review-question-card-1"]').count(), 1);

      assert.deepEqual(errors, [], `Split desktop errors: ${errors.join("; ")}`);
      await ctx.close();
    }

    // 2. Desktop Full Report (1440x900) — Multi-skill Light & Dark
    {
      const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
      await setTheme(ctx, "light");
      const page = await ctx.newPage();
      const errors = [];
      page.on("pageerror", (e) => errors.push(e.message));
      page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });

      await page.goto(`${baseUrl}/exam/502/report`, { waitUntil: "networkidle" });
      await page.locator('[data-testid="exam-review-pane-502"]').waitFor({ state: "visible", timeout: 15_000 });
      await applyLiveTheme(page, "light");

      // Expand Q1 and Q2 via real clicks
      await page.locator('[data-testid="review-question-card-1"] .cp-report-item-toggle').click();
      await page.locator('[data-testid="review-question-accordion-1"]').waitFor({ state: "visible" });
      await page.locator('[data-testid="review-question-card-2"] .cp-report-item-toggle').click();
      await page.locator('[data-testid="review-question-accordion-2"]').waitFor({ state: "visible" });

      assert.equal(await page.locator('[data-testid="exam-skill-breakdown"]').isVisible(), true);
      const mFull = await measureUiInPage(page, {
        targets: {
          ribbon: ".cp-score-ribbon",
          skills: '[data-testid="exam-skill-breakdown"]',
          q1: '[data-testid="review-question-card-1"]',
        },
        rows: '[data-testid^="review-question-card-"]',
      });
      assert.equal(mFull.viewport.overflowX, 0, "Desktop full light overflowX must be 0");
      metricsSummary.desktopFullLight = { overflowX: mFull.viewport.overflowX, ribbonH: mFull.targets.ribbon.box?.h, aboveFoldPct: mFull.rows?.aboveFoldPct };

      if (SAVE_SCREENSHOTS_DIR) {
        await page.screenshot({ path: path.join(SAVE_SCREENSHOTS_DIR, "live-03-desktop-light.png"), fullPage: true });
      }
      assert.deepEqual(errors, [], `Desktop full errors: ${errors.join("; ")}`);
      await ctx.close();
    }

    // 3. Mobile Android Cropped Viewport (360x680, hasTouch: true) — Dark
    {
      const ctx = await browser.newContext({ viewport: { width: 360, height: 680 }, hasTouch: true, isMobile: true });
      await setTheme(ctx, "dark");
      const page = await ctx.newPage();
      const errors = [];
      page.on("pageerror", (e) => errors.push(e.message));
      page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });

      await page.goto(`${baseUrl}/exam/501/report`, { waitUntil: "networkidle" });
      await page.locator('[data-testid="exam-review-pane-501"]').waitFor({ state: "visible", timeout: 15_000 });
      await applyLiveTheme(page, "dark");

      const mAnd = await measureUiInPage(page, {
        targets: {
          ribbon: ".cp-score-ribbon",
          filterAll: ".cp-filter-pill.is-neutral",
          q1: '[data-testid="review-question-card-1"]',
          q1Opts: '[data-testid="review-options-1"]',
        },
        rows: '[data-testid^="review-question-card-"]',
      });
      assert.equal(mAnd.viewport.overflowX, 0, `Android 360x680 overflowX=${mAnd.viewport.overflowX}`);
      assert.ok((mAnd.targets.filterAll.box?.h ?? 0) >= 44, `Android filter touch height < 44px: ${mAnd.targets.filterAll.box?.h}`);
      assert.ok((mAnd.rows?.aboveFoldPct ?? 0) >= 45, `Android 360x680 Q1 aboveFoldPct too low: ${mAnd.rows?.aboveFoldPct}%`);
      metricsSummary.android360Dark = {
        overflowX: mAnd.viewport.overflowX,
        ribbonH: mAnd.targets.ribbon.box?.h,
        filterH: mAnd.targets.filterAll.box?.h,
        firstCardTop: mAnd.rows?.firstTop,
        aboveFoldPct: mAnd.rows?.aboveFoldPct,
      };
      if (SAVE_SCREENSHOTS_DIR) {
        await page.screenshot({ path: path.join(SAVE_SCREENSHOTS_DIR, "live-04-android-360-dark.png") });
      }
      assert.deepEqual(errors, [], `Android 360 errors: ${errors.join("; ")}`);
      await ctx.close();
    }

    // 4. Mobile iPhone Cropped Viewport (390x700, hasTouch: true) — Light + MobileBottomSheet tap
    {
      const ctx = await browser.newContext({ viewport: { width: 390, height: 700 }, hasTouch: true, isMobile: true });
      await setTheme(ctx, "light");
      const page = await ctx.newPage();
      const errors = [];
      page.on("pageerror", (e) => errors.push(e.message));
      page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });

      await page.goto(`${baseUrl}/exam/501/report`, { waitUntil: "networkidle" });
      await page.locator('[data-testid="exam-review-pane-501"]').waitFor({ state: "visible", timeout: 15_000 });
      await applyLiveTheme(page, "light");

      const mIos = await measureUiInPage(page, {
        targets: {
          ribbon: ".cp-score-ribbon",
          q1: '[data-testid="review-question-card-1"]',
          q1Opts: '[data-testid="review-options-1"]',
        },
        rows: '[data-testid^="review-question-card-"]',
      });
      assert.equal(mIos.viewport.overflowX, 0, `iPhone 390x700 overflowX=${mIos.viewport.overflowX}`);
      assert.ok((mIos.rows?.aboveFoldPct ?? 0) >= 48, `iPhone 390x700 Q1 aboveFoldPct too low: ${mIos.rows?.aboveFoldPct}%`);
      metricsSummary.iphone390Light = {
        overflowX: mIos.viewport.overflowX,
        ribbonH: mIos.targets.ribbon.box?.h,
        firstCardTop: mIos.rows?.firstTop,
        aboveFoldPct: mIos.rows?.aboveFoldPct,
      };
      if (SAVE_SCREENSHOTS_DIR) {
        await page.screenshot({ path: path.join(SAVE_SCREENSHOTS_DIR, "live-05-iphone-390-light.png") });
      }

      // Real tap on Q1 -> MobileBottomSheet opens cleanly with inline options + explanation
      await page.locator('[data-testid="review-question-card-1"] .cp-report-item-toggle').tap();
      const sheet = page.locator('[data-testid="mobile-question-detail-1"]');
      await sheet.waitFor({ state: "visible", timeout: 8_000 });
      const sheetText = (await sheet.textContent()) || "";
      assert.ok(sheetText.includes("参考答案与解析"), "Mobile sheet missing explanation section");
      assert.ok(sheetText.includes("带此题进入 AI 精讲"), "Mobile sheet missing primary CTA");
      if (SAVE_SCREENSHOTS_DIR) {
        await page.screenshot({ path: path.join(SAVE_SCREENSHOTS_DIR, "live-06-mobile-sheet-light.png") });
      }

      assert.deepEqual(errors, [], `iPhone 390 errors: ${errors.join("; ")}`);
      await ctx.close();
    }

    console.log("PASS exam-grading-sheet E2E & measure-ui audit:");
    console.log(JSON.stringify(metricsSummary, null, 2));
  } finally {
    await browser.close();
    server.close();
  }
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
