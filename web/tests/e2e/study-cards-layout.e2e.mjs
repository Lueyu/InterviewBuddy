import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";
import { requireChromiumExecutable } from "./chromium.mjs";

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

const BATTLEGROUND_BLOCK = {
  id: "jd_bg_bytedance_31",
  type: "jd_battleground_card",
  title: "上海三大厂 · 字节跳动 Agent 岗战况图",
  jd_title: "字节跳动 AI Agent 工程师（2-1 ~ 2-2）",
  company: "字节跳动（上海 · 2-1 ~ 2-2）",
  duration_minutes: 45,
  summary: "以真实项目实证为主场亮剑，高频追问区设好技术防线，盲区坦诚划界。",
  green_home: [
    {
      requirement: "大模型多轮调用成本优化与 Prefix-Cache 命中率治理",
      evidence: "server/app/domains/study/llm_gateway.py:L112-L198 · 18-turn cache hit 83% 省 56.9%",
    },
    {
      requirement: "Hybrid RAG 召回/重排评测闭环与反越权隔离",
      evidence: "docs/benchmarks/rag-eval.json · R@5 92.3% / MRR-S 81.0% / 0 越权",
    },
    {
      requirement: "Bounded ReAct 物理墙钟熔断与外层预算对齐",
      evidence: "server/app/domains/study/react_executor.py:L72-L164 · P99 1.8s / 0 越权",
    },
    {
      requirement: "高并发连接池治理、分库隔离与 2C2G 内存防 OOM",
      evidence: "server/app/db/session_pool.py:L38-L94 · 200并发 P95 42ms / 0 报错",
    },
  ],
  yellow_defense: [
    {
      requirement: "vLLM / SGLang 大规模自建推理集群与 PD 分离调优经验",
      reason:
        "当前主要调用云端 API；防守策略：闭卷精准手算 70B GQA 显存（320 KiB/tok -> 32K 占 10.5GB），讲透 PagedAttention、Prefix-Aware 粘性路由与 PD 分离原理，并诚实定界未亲自运维百卡集群。",
    },
    {
      requirement: "千万级 QPS / 亿级向量线上流量实战背书",
      reason:
        "InterviewBuddy 跑在 2C2G 单机；防守策略：用生产分布式备份吞吐治理迁移讲清瓶颈建模与压测口径。",
    },
    {
      requirement: "多智能体长程反思与跨团队评测基准共建",
      reason: "用双账本 RSI 评测与反事实回归证明工程严谨度，不虚夸模型规模。",
    },
  ],
  red_danger: [
    {
      requirement: "纯大模型预训练底层算子（Triton/CUDA Kernel）与 RLHF 炼丹研发",
      reason:
        "主动在投递筛选阶段剔除纯算法炼丹岗；如被顺嘴问及，直接用 SFT/DPO/GRPO 的工程启用门槛与 ROI 边界作答，绝不装懂底层 CUDA 核优化。",
    },
    {
      requirement: "脱口而出内部工单号或报指标不报基线与样本量",
      reason:
        "字节面试官对模糊夸大零容忍：严禁嘴瓢蹦内部任务编号，任何百分比必须同步报出模型、基线、样本量与负载条件。",
    },
  ],
};

const COACH_RETAKE_BLOCK = {
  id: "retake_31",
  type: "coach_retake_card",
  title: "改口重练建议 · 高并发多轮缓存与熔断",
  summary: "先报实测降本幅度，再讲工具集常量化如何保 KV-Cache。",
  content_points: [
    "先抛结论：工具 Schema 常量化 + 动态尾注把 18 轮前缀命中率稳定在 83%，Token 账单降 56.9%。",
    "再给边界：外层墙钟熔断给主代理硬留 25% 收尾预算，严禁 suppress TimeoutError。",
  ],
  script_90s:
    "在多轮 Agent 场景下，我们最初按状态动态增删 tools 导致每轮前缀失效。后来改成会话级常量工具集，把设备与进度放进每轮尾注，命中率提升到 83%。",
  evidence_anchors: [
    "server/app/domains/study/llm_gateway.py:L112-L198",
    "server/app/domains/study/react_executor.py:L72-L164",
  ],
  verified_code_anchors: [
    "server/app/domains/study/llm_gateway.py:L112-L198",
    "server/app/domains/study/react_executor.py:L72-L164",
  ],
};

const LESSON_31_MARKDOWN = [
  "## 一、上海三大厂（字节 2-2 / 阿里 P6 / 腾讯 T10）战况对标 {#sec_battleground}",
  "",
  "把真实项目代码证据直接映射到面试攻防区，避免背诵空泛八股。",
  "",
  "```teaching-block",
  JSON.stringify(BATTLEGROUND_BLOCK, null, 2),
  "```",
  "",
  "## 二、90 秒高密度改口重练 {#sec_retake}",
  "",
  "```teaching-block",
  JSON.stringify(COACH_RETAKE_BLOCK, null, 2),
  "```",
].join("\n");

function createFixtures() {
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
    allowed_tools: ["search_knowledge", "code_search_text"],
    workflows: ["exam", "grill", "mock"],
    pack_skills: ["sysdesign", "repo"],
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
        wizard_skipped_at: null,
        tour_completed_at: "2026-01-01T00:00:00Z",
        tour_skipped_at: null,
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
      llm: {
        configured: true,
        source: "byok",
        provider: "qwen",
        base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
        model: "qwen4-max",
        preset_id: "qwen",
        presets: [],
      },
      checklist: {
        role_configured: true,
        model_ready: true,
        first_practice_done: true,
        material_or_competency_checked: true,
        completed_count: 4,
        total_count: 4,
      },
    },
    settingsOverview: {
      account: { display_name: "Standard Learner", email: "e2e@example.local" },
      workspace: {
        id: 1,
        name: "个人工作空间",
        slug: "personal",
        target_role: "AI Agent 工程师",
        target_level: "senior",
        is_demo: false,
        created_at: "2026-01-01T00:00:00Z",
      },
      members: [],
      counts: { evidence: 4, memory: 2, tasks: 1, questions: 3, imports_review: 0, exams: 1, drafts: 0, publications: 0 },
      connections: {
        llm: { active: true, provider: "qwen", model: "qwen4-max" },
        github_publish: { active: false, target_repo: "", base_branch: "main", content_dir: "", auto_merge_default: false },
      },
    },
    settingsModels: {
      default_model_id: "qwen::qwen4-max",
      fast_model_id: "qwen::qwen4-max",
      models: [
        {
          id: "qwen::qwen4-max",
          model: "qwen4-max",
          label: "qwen4-max",
          provider_id: "qwen",
          provider: "qwen",
          provider_name: "Qwen",
          enabled: true,
          has_key: true,
          capabilities: { vision: false, native_pdf: false, reasoning: true },
        },
      ],
      providers: [],
    },
    packs: { default_pack_id: "ai-engineering", packs: [aiPack] },
    runtimeCapabilities: {
      topology: "self_hosted",
      storage_quota_bytes: null,
      object_store_backend: "local",
      security_tier: "standard",
      daily_spend_fuse_cny: null,
      require_account: false,
      demo_readonly: false,
      dreaming_default_enabled: false,
      device_relay_repo_daily_limit: null,
      web_search_enabled: false,
      spend_fuse_tripped: false,
      paired_device_ids: ["dev-local-1"],
      sandbox_execution_supported: true,
      device_execution_available: true,
    },
    curriculumList: {
      items: [
        {
          id: 32,
          note_id: 32,
          external_key: "lesson-31-shanghai-bigtech",
          title: "31 · 上海三大厂（字节 2-2 / 阿里 P6 / 腾讯 T10）战况对标",
          domain_id: "agent_orchestration",
          topic_id: "shanghai_bigtech",
          order_no: 31,
          source_repo: "Lueyu/InterviewBuddy",
          mastery_status: "IN_PROGRESS",
          last_study_session_id: 10,
          has_personal_notes: false,
          section_count: 2,
          due_cards_count: 12,
          total_cards_count: 12,
          mastered_cards_count: 0,
          version_id: 1,
          updated_at: "2026-12-25T08:00:00Z",
        },
      ],
      total_due_cards: 12,
    },
    noteDetail: {
      id: 32,
      version_id: 1,
      note_id: 32,
      title: "31 · 上海三大厂（字节 2-2 / 阿里 P6 / 腾讯 T10）战况对标",
      body: LESSON_31_MARKDOWN,
      kind: "curriculum",
      external_key: "lesson-31-shanghai-bigtech",
      domain_id: "agent_orchestration",
      topic_id: "shanghai_bigtech",
      order_no: 31,
      source_repo: "Lueyu/InterviewBuddy",
      mastery_status: "IN_PROGRESS",
      last_study_session_id: 10,
      personal_notes_md: "",
      personal_notes_updated_at: null,
      sections: [
        { section_id: "sec_battleground", title: "一、上海三大厂战况对标", level: 2, start_line: 1, end_line: 10, char_count: 1000 },
        { section_id: "sec_retake", title: "二、90 秒高密度改口重练", level: 2, start_line: 12, end_line: 20, char_count: 500 },
      ],
      due_cards_count: 12,
      total_cards_count: 12,
      updated_at: "2026-12-25T08:00:00Z",
    },
    twinProfile: {
      needs_cold_start: false,
      has_active_project: true,
      empty_block_count: 0,
      token_count: 680,
      pack_id: "ai-engineering",
      pack_meta: { pack_id: "ai-engineering", name_zh: "AI Agent", name_en: "AI Engineering", domain_count: 2 },
      competency_domains: [
        {
          key: "rag_retrieval",
          name_zh: "RAG 与知识检索架构",
          name_en: "RAG Retrieval",
          status: "estimated",
          independent_count: 3,
          score_estimate: 4.1,
          calibrated: true,
          dimensions: ["混合检索", "重排评测"],
        },
      ],
      blocks: {
        target_focus: ["目标岗位: 字节跳动 AI Agent 工程师（2-2）", "重点考察：多轮缓存与 Agent 评测治理"],
        project_chips: ["InterviewBuddy: Prefix-Cache 83% 省 56.9% [code_ast]"],
        combat_power: ["主场优势: Hybrid RAG R@5 92.3% / MRR-S 81.0%"],
        pinned_habits: ["回答时必须同步给出样本量与基线口径"],
      },
      facts: [{ id: 11, content: "18 轮多轮调用前缀缓存命中率 83%，省 56.9% 费用", source: "code_ast" }],
      habits: [],
      agent_md: {
        explain_style: ["结论先行，给工程取舍与真实数字"],
        exam_rubric: ["字节 2-2 严守样本量、基线口径与源码边界"],
      },
      jd_battleground: BATTLEGROUND_BLOCK,
    },
    session10: {
      id: 10,
      title: "上海三大厂精讲伴学",
      status: "active",
      active_mode: "free",
      context: {
        sources: [],
        grill_state: {
          active: true,
          target: "project",
          project_name: "InterviewBuddy",
          rubric_pack_id: "bytedance_22",
          rubric_pack_label_zh: "字节 2-2 深度拷打",
          current_stage_index: 1,
          stages: [
            { id: "arch", label_zh: "架构全景", label_en: "Architecture", hint_zh: "核心模块边界", hint_en: "Module bounds" },
            { id: "bottle", label_zh: "瓶颈与缓存", label_en: "Bottlenecks", hint_zh: "量化基线", hint_en: "Metrics" },
            { id: "failure", label_zh: "故障与熔断", label_en: "Failure Modes", hint_zh: "超时隔离", hint_en: "Timeout fuse" },
            { id: "scale", label_zh: "演进取舍", label_en: "Scale", hint_zh: "ROI 边界", hint_en: "ROI bounds" },
          ],
        },
      },
      grill_state: {
        active: true,
        target: "project",
        project_name: "InterviewBuddy",
        rubric_pack_id: "bytedance_22",
        rubric_pack_label_zh: "字节 2-2 深度拷打",
        current_stage_index: 1,
        stages: [
          { id: "arch", label_zh: "架构全景", label_en: "Architecture", hint_zh: "核心模块边界", hint_en: "Module bounds" },
          { id: "bottle", label_zh: "瓶颈与缓存", label_en: "Bottlenecks", hint_zh: "量化基线", hint_en: "Metrics" },
          { id: "failure", label_zh: "故障与熔断", label_en: "Failure Modes", hint_zh: "超时隔离", hint_en: "Timeout fuse" },
          { id: "scale", label_zh: "演进取舍", label_en: "Scale", hint_zh: "ROI 边界", hint_en: "ROI bounds" },
        ],
      },
      messages: [
        {
          id: 101,
          role: "user",
          request_id: "req-study-10",
          content: "帮我拆解字节 2-2 战况图里的缓存治理和工具熔断怎么结合代码讲透。",
          status: "completed",
          sources: [],
        },
        {
          id: 102,
          role: "assistant",
          request_id: "req-study-10",
          status: "completed",
          model: "qwen4-max",
          content: "已结合代码实证生成两张对比教学卡，右侧精讲可同步对照。",
          blocks: [
            {
              id: "tb_analogy_1",
              type: "analogy_card",
              title: "Prefix-Cache 与常量工具集",
              summary: "保持工具列表不变就像固定菜单首页，后厨无需每桌重印。",
              core_intuition: "System + Tools 前缀字节稳定才能命中 KV-Cache。",
              analogy: "固定菜单首页 + 桌号小票动态尾注。",
              tags: ["KV-Cache", "56.9% 降本"],
            },
            {
              id: "tb_chart_1",
              type: "chart",
              title: "18 轮调用缓存命中率对比",
              summary: "常量工具集 vs 动态增删工具实测命中率。",
              data_origin: "observed",
              unit: "%",
              points: [
                ["动态增删工具", 19],
                ["常量工具集 + 动态尾注", 83],
              ],
            },
          ],
          sources: [
            {
              kind: "code",
              title: "llm_gateway.py",
              provenance: "server/app/domains/study/llm_gateway.py:L112-L198 · verified_ast_commit_4317e8c6",
              text: "build_constant_tool_schema() keeps prefix byte-identical across turns.",
            },
          ],
        },
      ],
    },
  };
}

function startMockServer() {
  const f = createFixtures();
  const server = http.createServer((req, res) => {
    const url = new URL(req.url || "/", "http://127.0.0.1");
    const p = url.pathname;
    if (!p.startsWith("/api/v1/")) {
      const rel = p.replace(/^\/+/, "");
      const target = rel ? path.join(DIST_DIR, rel) : path.join(DIST_DIR, "index.html");
      const filePath = fs.existsSync(target) && fs.statSync(target).isFile() ? target : path.join(DIST_DIR, "index.html");
      res.writeHead(200, { "Content-Type": MIME[path.extname(filePath)] || "application/octet-stream" });
      fs.createReadStream(filePath).pipe(res);
      return;
    }
    const json = (obj, status = 200) => {
      res.writeHead(status, { "Content-Type": "application/json; charset=utf-8" });
      res.end(JSON.stringify(obj));
    };
    if (p === "/api/v1/auth/providers") return json(f.authProviders);
    if (p === "/api/v1/auth/me") return json(f.authMe);
    if (p === "/api/v1/onboarding/state") return json(f.onboardingState);
    if (p === "/api/v1/settings/overview") return json(f.settingsOverview);
    if (p === "/api/v1/settings/models") return json(f.settingsModels);
    if (p === "/api/v1/settings/llm") return json({ active: true, provider: "qwen", model: "qwen4-max" });
    if (p === "/api/v1/settings/llm/readiness") return json({ ready: true, configured: true });
    if (p === "/api/v1/packs") return json(f.packs);
    if (p === "/api/v1/runtime/capabilities") return json(f.runtimeCapabilities);
    if (p === "/api/v1/devices") return json({ items: [{ id: "dev-local-1", name: "Local Dev", online: true, online_wss: true }], total_count: 1, online_count: 1, queued_tasks_count: 0 });
    if (p === "/api/v1/devices/approvals/pending") return json({ items: [], total_count: 0 });
    if (p === "/api/v1/devices/source-policy") return json({ allow_cloud_source_transfer: false });
    if (p === "/api/v1/tasks") return json({ concurrency: { active: 0, limit: 3 }, tasks: [] });
    if (p === "/api/v1/audio/capabilities") return json({ tts_configured: false, asr_configured: false, browser_fallback: true });
    if (p === "/api/v1/study/curriculum") return json(f.curriculumList);
    if (p === "/api/v1/study/curriculum/progress") return json({ total_lessons: 1, mastered_lessons: 0, due_cards: 12, streak_days: 3 });
    if (p === "/api/v1/study/notes/32") return json(f.noteDetail);
    if (p === "/api/v1/study/cards") return json({ items: [] });
    if (p === "/api/v1/study/sessions") return json({ items: [{ id: 10, title: "上海三大厂精讲伴学", is_generating: false }] });
    if (p === "/api/v1/study/sessions/10") return json(f.session10);
    if (p === "/api/v1/twin/profile") return json(f.twinProfile);
    if (p === "/api/v1/memory") return json({ items: [], total: 0 });
    if (p === "/api/v1/learning/retests") return json({ items: [] });
    if (p.endsWith("/interview-question")) return json(null);
    if (p === "/api/v1/skills") return json({ items: [] });
    return json({ items: [] });
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      resolve({ server, baseUrl: `http://127.0.0.1:${addr.port}` });
    });
  });
}

async function applyTheme(page, theme) {
  await page.evaluate((t) => {
    localStorage.setItem("interviewbuddy_theme", t);
    localStorage.setItem("cp_theme", t);
    document.documentElement.dataset.theme = t;
    document.documentElement.dataset.editorialTheme = t === "dark" ? "night" : "day";
    const app = document.querySelector(".interview-app");
    if (app) {
      app.setAttribute("data-interview-theme", t);
      app.setAttribute("data-theme", t);
    }
  }, theme);
  await page.waitForTimeout(120);
}

async function assertBattlegroundGeometry(page, label, expectedZoneCols, opts = {}) {
  const m = await page.evaluate(() => {
    const doc = document.documentElement;
    const card = document.querySelector('[data-testid="jd-battleground-card"]');
    const zonesWrap = card?.querySelector(".cp-jd-battleground-zones");
    const zones = [...(card?.querySelectorAll(".cp-jd-zone-box") || [])];
    const badges = [...(card?.querySelectorAll(".ib-v5-prov-badge") || [])];
    const lists = [...(card?.querySelectorAll("ul.ib-v5-hairline-list") || [])];
    const studyPane = document.querySelector('[data-testid="study-split-pane"]');
    const outerTb = card?.closest(".cp-tb-card");

    const cardRect = card ? card.getBoundingClientRect() : null;
    const paneRect = studyPane ? studyPane.getBoundingClientRect() : null;
    const zoneRects = zones.map((z) => {
      const r = z.getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height };
    });

    // Check pairwise overlap among zone boxes
    const overlaps = [];
    for (let i = 0; i < zoneRects.length; i++) {
      for (let j = i + 1; j < zoneRects.length; j++) {
        const a = zoneRects[i];
        const b = zoneRects[j];
        const xOv = Math.min(a.right, b.right) - Math.max(a.left, b.left);
        const yOv = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
        if (xOv > 1 && yOv > 1) {
          overlaps.push({ i, j, xOv: Math.round(xOv), yOv: Math.round(yOv) });
        }
      }
    }

    // Check every ProvenanceBadge stays within its parent zone box & card
    const badgeViolations = [];
    for (const badge of badges) {
      const br = badge.getBoundingClientRect();
      const box = badge.closest(".cp-jd-zone-box");
      const xr = box ? box.getBoundingClientRect() : cardRect;
      if (xr && (br.right > xr.right + 1.5 || br.left < xr.left - 1.5)) {
        badgeViolations.push({
          text: (badge.textContent || "").slice(0, 48),
          badgeRight: Math.round(br.right),
          boxRight: Math.round(xr.right),
          overflowPx: Math.round(br.right - xr.right),
        });
      }
    }

    const listPaddings = lists.map((ul) => getComputedStyle(ul).paddingLeft);
    const colTracks = zonesWrap
      ? getComputedStyle(zonesWrap).gridTemplateColumns.trim().split(/\s+/).filter(Boolean).length
      : 0;

    const btnHeights = [...(card?.querySelectorAll(".ib-v5-btn") || [])].map((b) =>
      Math.round(b.getBoundingClientRect().height),
    );
    const durVisibleFaces = [...(card?.querySelectorAll(".cp-jd-duration-group .ib-v5-btn") || [])].map((b) => {
      const r = b.getBoundingClientRect();
      const cs = getComputedStyle(b);
      return Math.round(r.height - parseFloat(cs.borderTopWidth) - parseFloat(cs.borderBottomWidth));
    });

    const tbGrid = document.querySelector(".cp-tb-grid");
    const tbGridCols = tbGrid
      ? getComputedStyle(tbGrid).gridTemplateColumns.trim().split(/\s+/).filter(Boolean).length
      : null;
    const grillStepper = document.querySelector(".cp-grill-stepper");
    const grillCols = grillStepper
      ? getComputedStyle(grillStepper).gridTemplateColumns.trim().split(/\s+/).filter(Boolean).length
      : null;

    const retakeCard = document.querySelector(".cp-coach-retake-card");
    const retakeOuterTb = retakeCard?.closest(".cp-tb-card");
    const retakeBadges = [...(retakeCard?.querySelectorAll(".ib-v5-prov-badge") || [])];
    const retakeRect = retakeCard ? retakeCard.getBoundingClientRect() : null;
    const retakeBadgeViolations = [];
    for (const badge of retakeBadges) {
      const br = badge.getBoundingClientRect();
      if (retakeRect && (br.right > retakeRect.right + 1.5 || br.left < retakeRect.left - 1.5)) {
        retakeBadgeViolations.push({
          text: (badge.textContent || "").slice(0, 48),
          overflowPx: Math.round(br.right - retakeRect.right),
        });
      }
    }

    return {
      docOverflowX: Math.max(0, doc.scrollWidth - doc.clientWidth),
      paneOverflowX: studyPane ? Math.max(0, studyPane.scrollWidth - studyPane.clientWidth) : 0,
      cardWidth: cardRect ? Math.round(cardRect.width) : 0,
      cardOverflowX: card ? Math.max(0, card.scrollWidth - card.clientWidth) : 0,
      cardBeyondPaneRight: cardRect && paneRect ? Math.round(cardRect.right - paneRect.right) : 0,
      selfFramed: outerTb ? outerTb.classList.contains("is-self-framed") : null,
      duplicateHead: outerTb ? Boolean(outerTb.querySelector(".cp-tb-card-head")) : false,
      retakeSelfFramed: retakeOuterTb ? retakeOuterTb.classList.contains("is-self-framed") : null,
      retakeDuplicateHead: retakeOuterTb ? Boolean(retakeOuterTb.querySelector(".cp-tb-card-head")) : false,
      retakeBadgeViolations,
      colTracks,
      overlaps,
      badgeCount: badges.length,
      badgeViolations,
      listPaddings,
      btnHeights,
      durVisibleFaces,
      tbGridCols,
      grillCols,
    };
  });

  assert.equal(m.docOverflowX, 0, `${label}: document horizontal overflow ${m.docOverflowX}px`);
  assert.equal(m.paneOverflowX, 0, `${label}: study pane horizontal overflow ${m.paneOverflowX}px`);
  assert.equal(m.cardOverflowX, 0, `${label}: JdBattlegroundCard horizontal overflow ${m.cardOverflowX}px`);
  assert.ok(m.cardBeyondPaneRight <= 1, `${label}: JdBattlegroundCard extends ${m.cardBeyondPaneRight}px past pane`);
  assert.equal(m.colTracks, expectedZoneCols, `${label}: expected ${expectedZoneCols} zone cols (cardWidth=${m.cardWidth}), got ${m.colTracks}`);
  assert.deepEqual(m.overlaps, [], `${label}: overlapping zone boxes: ${JSON.stringify(m.overlaps)}`);
  assert.ok(m.badgeCount >= 4, `${label}: expected >= 4 provenance badges, got ${m.badgeCount}`);
  assert.deepEqual(m.badgeViolations, [], `${label}: provenance badge overflow: ${JSON.stringify(m.badgeViolations)}`);
  for (const pad of m.listPaddings) {
    assert.equal(pad, "0px", `${label}: ul.ib-v5-hairline-list still has browser paddingLeft=${pad}`);
  }
  if (opts.expectSelfFramed) {
    assert.equal(m.selfFramed, true, `${label}: expected single-framed cp-tb-card.is-self-framed`);
    assert.equal(m.duplicateHead, false, `${label}: unexpected duplicate .cp-tb-card-head`);
    assert.equal(m.retakeSelfFramed, true, `${label}: expected single-framed CoachRetakeCard`);
    assert.equal(m.retakeDuplicateHead, false, `${label}: unexpected duplicate .cp-tb-card-head on CoachRetakeCard`);
    assert.deepEqual(m.retakeBadgeViolations, [], `${label}: CoachRetakeCard badge overflow: ${JSON.stringify(m.retakeBadgeViolations)}`);
  }
  if (opts.expectLeftSplitCollapsed) {
    assert.equal(m.tbGridCols, 1, `${label}: expected narrow left split .cp-tb-grid to collapse to 1 col, got ${m.tbGridCols}`);
    assert.equal(m.grillCols, 2, `${label}: expected narrow left split .cp-grill-stepper to collapse to 2 cols, got ${m.grillCols}`);
  }
  if (opts.expectTouchTargets) {
    for (const h of m.btnHeights) {
      assert.ok(h >= 44, `${label}: expected mobile study-pane .ib-v5-btn >= 44px touch height, got ${h}px`);
    }
    assert.ok(m.durVisibleFaces.length === 3, `${label}: expected 3 duration buttons`);
    assert.equal(
      new Set(m.durVisibleFaces).size,
      1,
      `${label}: expected equal visual face heights across 15m/30m/45m buttons, got ${JSON.stringify(m.durVisibleFaces)}`,
    );
  }
  return m;
}

async function main() {
  assert.ok(fs.existsSync(path.join(DIST_DIR, "index.html")), "Run `npm run build` before E2E tests.");
  if (SAVE_SCREENSHOTS_DIR) fs.mkdirSync(SAVE_SCREENSHOTS_DIR, { recursive: true });

  const { server, baseUrl } = await startMockServer();
  const executablePath = requireChromiumExecutable();
  const browser = await chromium.launch({
    headless: true,
    executablePath,
    args: process.platform === "linux" ? ["--no-sandbox", "--disable-dev-shm-usage"] : [],
  });

  const attachErrorGuard = (page, errors) => {
    page.on("pageerror", (err) => errors.push(`pageerror: ${err.message}`));
    page.on("console", (msg) => {
      if (msg.type() === "error") errors.push(`console.error: ${msg.text()}`);
    });
  };

  try {
    // 1. Desktop 1440x900 Split Study Mode — Dark (松烟) & Light (宣纸) + Start Mock wiring
    for (const theme of ["dark", "light"]) {
      const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "zh-CN" });
      const page = await ctx.newPage();
      const errors = [];
      attachErrorGuard(page, errors);
      await page.goto(`${baseUrl}/chat/10?study_note=32&tab=read`, { waitUntil: "networkidle" });
      await applyTheme(page, theme);
      await page.locator('[data-testid="jd-battleground-card"]').waitFor({ state: "visible", timeout: 10_000 });
      await page.locator('[data-testid="jd-battleground-card"]').scrollIntoViewIfNeeded();
      await page.waitForTimeout(150);

      const m = await assertBattlegroundGeometry(page, `1440x900-study-${theme}`, 1, {
        expectSelfFramed: true,
        expectLeftSplitCollapsed: true,
      });
      console.log(`PASS 1440x900 study (${theme}):`, JSON.stringify(m));

      if (SAVE_SCREENSHOTS_DIR) {
        await page.screenshot({ path: path.join(SAVE_SCREENSHOTS_DIR, `study-1440x900-${theme}.png`) });
      }

      if (theme === "dark") {
        // Verify "开始语音模拟面" inside StudyCurriculumReader is wired (not a dead button!)
        await page.locator('[data-testid="jd-battleground-card"] button', { hasText: "开始语音模拟面" }).click();
        await page.locator('[data-testid="voice-call-pod"]').waitFor({ state: "visible", timeout: 8_000 });
        console.log("PASS 1440x900 study: clicking Start Voice Mock opens VoiceCallPod");
      }
      assert.deepEqual(errors, [], `1440x900-study-${theme} unexpected browser errors: ${errors.join("; ")}`);
      await ctx.close();
    }

    // 2. Desktop 1280x720 & Narrow Desktop 820x768 Split Study Mode (dark)
    for (const vp of [
      { width: 1280, height: 720 },
      { width: 820, height: 768 },
    ]) {
      const ctx = await browser.newContext({ viewport: vp, locale: "zh-CN" });
      const page = await ctx.newPage();
      const errors = [];
      attachErrorGuard(page, errors);
      await page.goto(`${baseUrl}/chat/10?study_note=32&tab=read`, { waitUntil: "networkidle" });
      await applyTheme(page, "dark");
      await page.locator('[data-testid="jd-battleground-card"]').waitFor({ state: "visible", timeout: 10_000 });
      await page.locator('[data-testid="jd-battleground-card"]').scrollIntoViewIfNeeded();
      await page.waitForTimeout(120);

      const m = await assertBattlegroundGeometry(page, `${vp.width}x${vp.height}-study-dark`, 1, {
        expectSelfFramed: true,
      });
      console.log(`PASS ${vp.width}x${vp.height} study (dark):`, JSON.stringify(m));
      if (SAVE_SCREENSHOTS_DIR) {
        await page.screenshot({ path: path.join(SAVE_SCREENSHOTS_DIR, `study-${vp.width}x${vp.height}-dark.png`) });
      }
      assert.deepEqual(errors, [], `${vp.width}x${vp.height}-study-dark unexpected errors: ${errors.join("; ")}`);
      await ctx.close();
    }

    // 3. Full-width TwinProfile /twin (Projects tab, 1440x900): >760px container keeps 3 crisp columns with 0 overflow!
    for (const theme of ["dark", "light"]) {
      const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "zh-CN" });
      const page = await ctx.newPage();
      const errors = [];
      attachErrorGuard(page, errors);
      await page.goto(`${baseUrl}/twin`, { waitUntil: "networkidle" });
      await applyTheme(page, theme);
      await page.locator('[data-testid="twin-tab-projects"]').click();
      await page.locator('[data-testid="jd-battleground-card"]').waitFor({ state: "visible", timeout: 10_000 });
      await page.locator('[data-testid="jd-battleground-card"]').scrollIntoViewIfNeeded();
      await page.waitForTimeout(150);

      const m = await assertBattlegroundGeometry(page, `1440x900-twin-projects-${theme}`, 3);
      console.log(`PASS 1440x900 twin projects (${theme}):`, JSON.stringify(m));
      if (SAVE_SCREENSHOTS_DIR) {
        await page.screenshot({ path: path.join(SAVE_SCREENSHOTS_DIR, `twin-projects-1440x900-${theme}.png`) });
      }
      assert.deepEqual(errors, [], `1440x900-twin-projects-${theme} unexpected errors: ${errors.join("; ")}`);
      await ctx.close();
    }

    // 4. Mobile 360x680 (Android) & 390x700 (iPhone) with hasTouch: true — Study Reader & Twin Projects
    for (const vp of [
      { width: 360, height: 680, name: "360x680-android" },
      { width: 390, height: 700, name: "390x700-iphone" },
    ]) {
      const ctx = await browser.newContext({
        viewport: { width: vp.width, height: vp.height },
        hasTouch: true,
        isMobile: true,
        locale: "zh-CN",
      });
      const page = await ctx.newPage();
      const errors = [];
      attachErrorGuard(page, errors);
      await page.goto(`${baseUrl}/chat/10?study_note=32&tab=read`, { waitUntil: "networkidle" });
      await applyTheme(page, "dark");
      const readerTab = page.locator('[data-testid="mobile-study-tab-reader"]');
      if (await readerTab.isVisible()) {
        await readerTab.click();
      }
      await page.locator('[data-testid="jd-battleground-card"]').waitFor({ state: "visible", timeout: 10_000 });
      await page.locator('[data-testid="jd-battleground-card"]').scrollIntoViewIfNeeded();
      await page.waitForTimeout(150);

      const m = await assertBattlegroundGeometry(page, `${vp.name}-study-dark`, 1, {
        expectSelfFramed: true,
        expectTouchTargets: true,
      });
      console.log(`PASS ${vp.name} study (dark):`, JSON.stringify(m));
      if (SAVE_SCREENSHOTS_DIR) {
        await page.screenshot({ path: path.join(SAVE_SCREENSHOTS_DIR, `study-${vp.name}-dark.png`) });
      }

      // Also verify mobile /twin Projects tab (1-col battleground + 0px hairline list padding + 0 overflow)
      await page.goto(`${baseUrl}/twin`, { waitUntil: "networkidle" });
      await applyTheme(page, "dark");
      await page.locator('[data-testid="twin-tab-projects"]').click();
      await page.locator('[data-testid="jd-battleground-card"]').waitFor({ state: "visible", timeout: 10_000 });
      await page.locator('[data-testid="jd-battleground-card"]').scrollIntoViewIfNeeded();
      await page.waitForTimeout(150);
      const mt = await assertBattlegroundGeometry(page, `${vp.name}-twin-projects-dark`, 1);
      console.log(`PASS ${vp.name} twin projects (dark):`, JSON.stringify(mt));
      assert.deepEqual(errors, [], `${vp.name} unexpected errors: ${errors.join("; ")}`);
      await ctx.close();
    }

    console.log("ALL study-cards-layout E2E checks passed!");
  } finally {
    await browser.close();
    server.close();
  }
}

main().catch((err) => {
  console.error("study-cards-layout E2E FAILED:", err);
  process.exit(1);
});
