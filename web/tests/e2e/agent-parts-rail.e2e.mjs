import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";
import { requireChromiumExecutable } from "./chromium.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = path.resolve(__dirname, "..", "..");
const DIST_DIR = path.join(WEB_ROOT, "dist");
const require = createRequire(import.meta.url);
const measureUI =
  process.env.MEASURE_UI_PATH && fs.existsSync(process.env.MEASURE_UI_PATH)
    ? require(process.env.MEASURE_UI_PATH)
    : function fallbackMeasureUI({ targets = {} } = {}) {
        const doc = document.documentElement;
        const out = {
          viewport: { overflowX: Math.max(0, doc.scrollWidth - doc.clientWidth) },
          targets: {},
        };
        for (const [k, sel] of Object.entries(targets)) {
          const el = document.querySelector(sel);
          if (!el) {
            out.targets[k] = { state: "missing" };
            continue;
          }
          const r = el.getBoundingClientRect();
          const css = getComputedStyle(el);
          out.targets[k] = {
            box: { x: r.left, y: r.top, w: r.width, h: r.height },
            style: { boxShadow: css.boxShadow && css.boxShadow !== "none" ? css.boxShadow : undefined },
          };
        }
        return out;
      };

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

const PARTS_FINAL = [
  {
    id: "thought:r0",
    kind: "thought",
    round: 0,
    status: "done",
    title: "先并行检索 TurnFuse 源码与近期测评薄弱项",
    text: "先核查 **TurnFuse** 与 `timeout_seconds` 的传导链路，同时拉取历史测评薄弱项。",
    elapsed_ms: 2400,
  },
  {
    id: "tool:tc_search",
    kind: "tool",
    round: 1,
    batch_id: "b:r1",
    tool: "code_search_text",
    tool_call_id: "tc_search",
    title_zh: "搜索项目源码",
    title_en: "Search project code",
    args_summary: "TurnFuse | timeout_seconds",
    input_fields: [{ k: "pattern", v: "TurnFuse | timeout_seconds" }],
    status: "done",
    elapsed_ms: 410,
    result_summary: "命中 6 处 · react_executor.py:72, stream_runner.py:216",
    observation_preview: {
      items: [
        "《react_executor.py:72》active_fuse = fuse or TurnFuse(wall_deadline=deadline)",
        "《stream_runner.py:216》outer_idle_timeout = idle_timeout + 0.25",
      ],
      total_bytes: 1280,
      has_full_output: true,
    },
    has_full_output: true,
  },
  {
    id: "tool:tc_res",
    kind: "tool",
    round: 1,
    batch_id: "b:r1",
    tool: "query_resources",
    tool_call_id: "tc_res",
    title_zh: "检索个人资料",
    title_en: "Search resources",
    args_summary: "测评记录 · Agent 超时预算",
    input_fields: [
      { k: "kind", v: "测评记录" },
      { k: "query", v: "Agent 超时预算" },
    ],
    status: "done",
    elapsed_ms: 180,
    result_summary: "命中 2 条 · 《Agent 编排压测复盘 #14》",
    observation_preview: {
      items: [
        "《Agent 编排压测复盘 #14》失分点：外层工具超时小于子代理墙钟预算导致静默截断",
        "《边缘设备 RPC 故障》待复测：超时异常被 except 掩盖为 INVALID_JSON",
      ],
      total_bytes: 3480,
      has_full_output: true,
    },
    has_full_output: true,
  },
  {
    id: "thought:r1",
    kind: "thought",
    round: 1,
    status: "done",
    title: "定位到子代理超时链，派深挖核实收尾预留",
    text: "已确认测评失分点，下一步调用 `deep_dive_project_source` 核查收尾透传逻辑。",
    elapsed_ms: 3800,
  },
  {
    id: "tool:tc_sub",
    kind: "tool",
    round: 2,
    tool: "deep_dive_project_source",
    tool_call_id: "tc_sub",
    title_zh: "深挖项目源码",
    title_en: "Deep-dive source",
    args_summary: "react_executor.py · timeout chain",
    input_fields: [{ k: "question", v: "react_executor.py timeout budget chain" }],
    status: "done",
    elapsed_ms: 4600,
    result_summary: "完成 2 步子查证并汇总源码证据",
    observation_preview: {
      items: ["已确认 TurnFuse 传导正常，建议加固子代理收尾透传"],
      total_bytes: 960,
      has_full_output: true,
    },
    has_full_output: true,
  },
  {
    id: "subprog:sub_t1",
    kind: "thought",
    round: 2,
    parent_id: "tool:tc_sub",
    status: "done",
    title: "对比 AgentToolSpec.timeout_seconds 与内层 wall_deadline",
    text: "检查子代理收尾阶段对 TimeoutError 的透传处理。",
    elapsed_ms: 1200,
  },
  {
    id: "tool:sub_cmd",
    kind: "tool",
    round: 2,
    parent_id: "tool:tc_sub",
    tool: "run_readonly_command",
    tool_call_id: "sub_cmd",
    title_zh: "执行只读检查",
    title_en: "Run read-only check",
    args_summary: "pytest tests/test_timeout.py",
    input_fields: [{ k: "command", v: "pytest tests/test_timeout.py" }],
    status: "error",
    elapsed_ms: 120,
    result_summary: "本机守护进程未连接 · 无法直接读取本地源码",
    recovery_kind: "device_offline",
    observation_preview: {
      items: ["本机守护进程未连接 · 无法直接读取本地源码"],
      recovery_hint: "请在本机运行 interviewbuddy daemon start，或前往设置页配对设备。",
      total_bytes: 180,
      has_full_output: false,
    },
    has_full_output: false,
  },
  {
    id: "text:r2",
    kind: "text",
    round: 2,
    status: "done",
    ref: "content",
  },
];

// 8-step settled trace (> 6 threshold -> auto-folds behind 1-line summary bar)
const PARTS_LONG_8 = [
  ...PARTS_FINAL.slice(0, 7),
  {
    id: "tool:tc_extra",
    kind: "tool",
    round: 3,
    tool: "search_knowledge",
    tool_call_id: "tc_extra",
    title_zh: "检索知识库",
    title_en: "Search library",
    args_summary: "TurnFuse 预算对齐规范",
    input_fields: [{ k: "query", v: "TurnFuse 预算对齐规范" }],
    status: "done",
    elapsed_ms: 210,
    result_summary: "命中 1 篇 · 《多代理外层保险丝规范》",
    observation_preview: {
      items: ["《多代理外层保险丝规范》外层超时须大于内层墙钟预算并为主代理预留 25% 收尾时间"],
      total_bytes: 640,
      has_full_output: false,
    },
    has_full_output: false,
  },
  PARTS_FINAL[7],
];

const FINAL_PROSE =
  "核查完源码后，主链外层/内层预算对齐正常，但有 1 处边缘收尾风险值得加固：\n\n" +
  "1. **外层 TurnFuse 传导正常**：`react_executor.py` 将 `wall_deadline` 透传给每轮 `stream_runner`。\n" +
  "2. **收尾透传加固**：子代理解析 JSON 前若命中墙钟熔断，须显式透传超时错误。";

function createBootFixtures(developerMode) {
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
    allowed_tools: ["search_knowledge", "code_search_text", "query_resources", "deep_dive_project_source"],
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
      is_owner: developerMode,
      account: {
        id: 1,
        username: developerMode ? "dev_owner" : "std_learner",
        display_name: developerMode ? "Dev Owner" : "Standard Learner",
        is_owner: developerMode,
        account_tier: developerMode ? "developer" : "standard",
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
        device_paired: false,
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
        provider: "deepseek",
        base_url: "https://api.deepseek.com",
        model: "deepseek-v3.2",
        preset_id: "deepseek",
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
      account: { display_name: developerMode ? "Dev Owner" : "Standard Learner", email: "e2e@example.local" },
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
      counts: { evidence: 2, memory: 1, tasks: 0, questions: 1, imports_review: 0, exams: 0, drafts: 0, publications: 0 },
      connections: {
        llm: { active: true, provider: "deepseek", model: "deepseek-v3.2" },
        github_publish: { active: false, target_repo: "", base_branch: "main", content_dir: "", auto_merge_default: false },
      },
    },
    settingsModels: {
      default_model_id: "deepseek::deepseek-v3.2",
      fast_model_id: "deepseek::deepseek-v3.2",
      models: [
        {
          id: "deepseek::deepseek-v3.2",
          model: "deepseek-v3.2",
          label: "DeepSeek V3.2",
          provider_id: "deepseek",
          provider: "deepseek",
          provider_name: "DeepSeek",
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
      security_tier: developerMode ? "developer" : "standard",
      daily_spend_fuse_cny: null,
      require_account: false,
      demo_readonly: false,
      dreaming_default_enabled: false,
      device_relay_repo_daily_limit: null,
      web_search_enabled: false,
      spend_fuse_tripped: false,
      paired_device_ids: [],
      sandbox_execution_supported: false,
      device_execution_available: false,
    },
  };
}

function startMockFullstackServer(options = { developerMode: false }) {
  const fixtures = createBootFixtures(options.developerMode);
  let state = "idle"; // idle | streaming | settled
  let reconnectSessionState = "generating"; // generating -> completed after drop
  let reconnectStreamHits = 0;
  let fullOutputRequests = 0;
  let releaseStreamFinish;
  const finishGate = new Promise((resolve) => {
    releaseStreamFinish = resolve;
  });

  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url || "/", "http://127.0.0.1");
    const pathname = url.pathname;
    const method = (req.method || "GET").toUpperCase();

    if (!pathname.startsWith("/api/v1/")) {
      const cleanRel = pathname.replace(/^\/+/, "");
      const target = cleanRel ? path.join(DIST_DIR, cleanRel) : path.join(DIST_DIR, "index.html");
      const filePath = fs.existsSync(target) && fs.statSync(target).isFile() ? target : path.join(DIST_DIR, "index.html");
      const ext = path.extname(filePath);
      res.writeHead(200, { "Content-Type": MIME[ext] || "application/octet-stream" });
      fs.createReadStream(filePath).pipe(res);
      return;
    }

    const sendJson = (obj, status = 200) => {
      res.writeHead(status, { "Content-Type": "application/json; charset=utf-8" });
      res.end(JSON.stringify(obj));
    };

    if (pathname === "/api/v1/auth/providers") return sendJson(fixtures.authProviders);
    if (pathname === "/api/v1/auth/me") return sendJson(fixtures.authMe);
    if (pathname === "/api/v1/onboarding/state") return sendJson(fixtures.onboardingState);
    if (pathname === "/api/v1/settings/overview") return sendJson(fixtures.settingsOverview);
    if (pathname === "/api/v1/settings/models") return sendJson(fixtures.settingsModels);
    if (pathname === "/api/v1/settings/llm") return sendJson({ active: true, provider: "deepseek", model: "deepseek-v3.2" });
    if (pathname === "/api/v1/settings/llm/readiness") return sendJson({ ready: true, configured: true });
    if (pathname === "/api/v1/packs") return sendJson(fixtures.packs);
    if (pathname === "/api/v1/runtime/capabilities") return sendJson(fixtures.runtimeCapabilities);
    if (pathname === "/api/v1/devices") return sendJson({ items: [], total_count: 0, online_count: 0, queued_tasks_count: 0 });
    if (pathname === "/api/v1/devices/approvals/pending") return sendJson({ items: [], total_count: 0 });
    if (pathname === "/api/v1/tasks") return sendJson({ concurrency: { active: 0, limit: 3 }, tasks: [] });
    if (pathname === "/api/v1/audio/capabilities") return sendJson({ tts_configured: false, asr_configured: false, browser_fallback: true });

    if (pathname === "/api/v1/study/sessions" && method === "GET") {
      return sendJson({
        items: [
          { id: 1, title: "Agent 超时预算倒挂排查", is_generating: state === "streaming", generating_stage: null },
          { id: 2, title: "长链路 8 步自动折叠验证", is_generating: false, generating_stage: null },
          { id: 3, title: "SSE 断线重连恢复验证", is_generating: reconnectSessionState === "generating", generating_stage: null },
        ],
      });
    }

    if (pathname === "/api/v1/study/sessions/1/messages" && method === "POST") {
      state = "streaming";
      return sendJson({ user_message_id: 10, assistant_message_id: 11, attempt: 1, status: "accepted", session_id: 1 }, 200);
    }

    if (pathname === "/api/v1/study/sessions/1/messages/11/stream") {
      res.writeHead(200, {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        Connection: "keep-alive",
      });
      const emit = (ev) => res.write(`id: ${ev.seq ?? 0}\ndata: ${JSON.stringify(ev)}\n\n`);
      emit({ type: "snapshot", seq: 0, id: 11, attempt: 1, status: "generating", stage: "generating", model: "deepseek-v3.2", error: null, content: "", parts: [] });
      emit({ type: "part_start", seq: 1, id: 11, attempt: 1, part: { ...PARTS_FINAL[0], status: "streaming", text: "先核查 **TurnFuse**" } });
      emit({ type: "part_delta", seq: 2, id: 11, attempt: 1, part_id: "thought:r0", delta: " 与 `timeout_seconds` 的传导链路，同时拉取历史测评薄弱项。", elapsed_ms: 2400 });
      emit({ type: "part_update", seq: 3, id: 11, attempt: 1, part_id: "thought:r0", patch: { status: "done", elapsed_ms: 2400 } });
      emit({ type: "part_start", seq: 4, id: 11, attempt: 1, part: { ...PARTS_FINAL[1], status: "running", elapsed_ms: null } });
      emit({ type: "part_start", seq: 5, id: 11, attempt: 1, part: { ...PARTS_FINAL[2], status: "running", elapsed_ms: null } });
      emit({ type: "part_update", seq: 6, id: 11, attempt: 1, part_id: "tool:tc_search", patch: { status: "done", elapsed_ms: 410, observation_preview: PARTS_FINAL[1].observation_preview, has_full_output: true } });
      emit({ type: "part_update", seq: 7, id: 11, attempt: 1, part_id: "tool:tc_res", patch: { status: "done", elapsed_ms: 180, observation_preview: PARTS_FINAL[2].observation_preview, has_full_output: true } });
      emit({ type: "part_start", seq: 8, id: 11, attempt: 1, part: { ...PARTS_FINAL[3], status: "streaming", text: "已确认测评失分点，正在深挖源码…" } });

      await finishGate;
      emit({ type: "part_update", seq: 9, id: 11, attempt: 1, part_id: "thought:r1", patch: { status: "done", text: PARTS_FINAL[3].text, elapsed_ms: 3800 } });
      emit({ type: "part_start", seq: 10, id: 11, attempt: 1, part: PARTS_FINAL[4] });
      emit({ type: "part_start", seq: 11, id: 11, attempt: 1, part: PARTS_FINAL[5] });
      emit({ type: "part_start", seq: 12, id: 11, attempt: 1, part: PARTS_FINAL[6] });
      emit({ type: "part_start", seq: 13, id: 11, attempt: 1, part: { id: "text:r2", kind: "text", round: 2, status: "streaming", text: FINAL_PROSE.slice(0, 30) } });
      emit({ type: "part_delta", seq: 14, id: 11, attempt: 1, part_id: "text:r2", delta: FINAL_PROSE.slice(30) });
      state = "settled";
      const settledSix = [PARTS_FINAL[0], PARTS_FINAL[1], PARTS_FINAL[2], PARTS_FINAL[4], PARTS_FINAL[5], PARTS_FINAL[6], PARTS_FINAL[7]];
      emit({
        type: "done",
        seq: 15,
        id: 11,
        attempt: 1,
        status: "completed",
        stage: "completed",
        model: "deepseek-v3.2",
        error: null,
        content: FINAL_PROSE,
        parts: settledSix,
        parts_meta: { version: 2, total_ms: 12900, thinking_ms: 3600, tool_count: 4, thought_count: 2, step_count: 6, error_count: 1, has_thought: true },
      });
      res.end();
      return;
    }

    // Session 3: SSE drop mid-stream -> client reconciles & finishes with saved final prose
    if (pathname === "/api/v1/study/sessions/3/messages/31/stream") {
      reconnectStreamHits += 1;
      res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" });
      res.write(
        `id: 1\ndata: ${JSON.stringify({
          type: "part_start",
          seq: 1,
          id: 31,
          attempt: 1,
          part: { id: "thought:r0", kind: "thought", round: 0, status: "streaming", title: "断线前思考", text: "连接即将中断…" },
        })}\n\n`,
      );
      reconnectSessionState = "completed";
      res.end(); // Abrupt EOF before done frame -> triggers useConversation reconcile/polling recovery!
      return;
    }

    if (/^\/api\/v1\/study\/sessions\/(1|2)\/messages\/(11|21)\/tool-calls\/tc_res\/output$/.test(pathname)) {
      fullOutputRequests += 1;
      return sendJson({
        tool_call_id: "tc_res",
        tool: "query_resources",
        title_zh: "检索个人资料",
        title_en: "Search resources",
        status: "ok",
        elapsed_ms: 180,
        truncated: false,
        summary: "命中 2 条 · 《Agent 编排压测复盘 #14》",
        items: PARTS_FINAL[2].observation_preview.items,
        code_excerpt: "def check_budget(outer_timeout, inner_wall):\n    assert outer_timeout >= inner_wall",
        text_excerpt: null,
        recovery_hint: null,
        total_bytes: 3480,
        ...(options.developerMode
          ? {
              error_code: "DEV_DIAG_CODE",
              raw_json: JSON.stringify({ items: PARTS_FINAL[2].observation_preview.items, meta: { source: "trajectory" } }, null, 2),
            }
          : {}),
      });
    }

    if (pathname === "/api/v1/study/sessions/1") {
      const settledSix = [PARTS_FINAL[0], PARTS_FINAL[1], PARTS_FINAL[2], PARTS_FINAL[4], PARTS_FINAL[5], PARTS_FINAL[6], PARTS_FINAL[7]];
      const msgs =
        state === "idle"
          ? []
          : [
              { id: 10, role: "user", request_id: "r1", status: "completed", content: "查一下 react.py 超时预算", sources: [] },
              state === "streaming"
                ? { id: 11, role: "assistant", request_id: "r1", status: "generating", attempt: 1, content: "", sources: [] }
                : {
                    id: 11,
                    role: "assistant",
                    request_id: "r1",
                    status: "completed",
                    attempt: 1,
                    model: "deepseek-v3.2",
                    content: FINAL_PROSE,
                    sources: [],
                    parts: settledSix,
                    parts_meta: { version: 2, total_ms: 12900, thinking_ms: 3600, tool_count: 4, thought_count: 2, step_count: 6, error_count: 1, has_thought: true },
                  },
            ];
      return sendJson({ id: 1, title: "Agent 超时预算倒挂排查", status: "active", active_mode: "free", context: { sources: [] }, messages: msgs });
    }

    if (pathname === "/api/v1/study/cloud-source-policy") return sendJson({ effective_allowed: true });
    if (pathname === "/api/v1/study/curriculum") {
      return sendJson({
        items: [
          {
            id: 6,
            note_id: 6,
            external_key: "lesson-05",
            title: "05 · Bounded ReAct 执行循环、外层物理保险丝与预算守卫",
            mastery_status: "IN_PROGRESS",
            last_study_session_id: 2,
            has_personal_notes: true,
            section_count: 2,
            due_cards_count: 13,
            total_cards_count: 13,
            mastered_cards_count: 0,
            version_id: 1,
            updated_at: "2026-12-25T00:00:00Z",
          },
        ],
        total_due_cards: 13,
      });
    }
    if (pathname === "/api/v1/study/notes/6") {
      return sendJson({
        id: 6,
        note_id: 6,
        version_id: 1,
        title: "05 · Bounded ReAct 执行循环、外层物理保险丝与预算守卫",
        body: "## 一、痛点现场\n\n裸循环只设了 `max_steps=15`，缺少重复签名上限与单调墙钟保险丝。",
        kind: "curriculum",
        personal_notes_md: "",
        personal_notes_updated_at: null,
        sections: [{ id: "sec-1", title: "一、痛点现场", level: 2 }],
        due_cards_count: 13,
        total_cards_count: 13,
        updated_at: "2026-12-25T00:00:00Z",
      });
    }
    if (pathname === "/api/v1/study/sessions/2") {
      const longWorkflowParts = [
        {
          ...PARTS_LONG_8[0],
          title: 'The user is looking at Lesson Note 7 "Bounded ReAct Execution Loop, Outer Fuse & Budget Guard" and asks how their project prevents infinite loops.',
        },
        {
          id: "tool:wf_study",
          kind: "tool",
          round: 1,
          tool: "run_workflow",
          tool_call_id: "wf_study",
          title_zh: "执行专项工作流",
          title_en: "Run workflow",
          args_summary: "本机源码查证 · query_evidence · ReAct 执行循环如何防止死循环/重复工具调用：步数上限、repeat_cap、wall_deadline、zero_info_fuse",
          input_fields: [{ k: "query", v: "ReAct 执行循环如何防止死循环/重复工具调用" }],
          status: "done",
          elapsed_ms: 48200,
          result_summary: "完成 6 步子查证",
          observation_preview: {
            items: ["react.py:118 BoundedReActLoop 强制检查 max_steps 与 repeat_signature_cap"],
            code_excerpt: "if state.repeat_count[sig] >= self.repeat_cap:\n    return FuseVerdict(trip=True, reason='REPEAT_SIGNATURE_CAP', remaining_ms=fuse.remaining_ms())",
            total_bytes: 2048,
            has_full_output: false,
          },
          has_full_output: false,
        },
        {
          id: "subprog:wf_s1",
          kind: "thought",
          round: 1,
          parent_id: "tool:wf_study",
          status: "done",
          title: "[实时取证] 并发提取AST骨架(react_executor.py, react_helpers.py, turn_runner.py)、检索「max_steps|repeat_cap|wall_deadline」",
          text: "并发提取核心循环 AST 骨架。",
          elapsed_ms: 0,
        },
        ...PARTS_LONG_8.slice(1),
      ];
      return sendJson({
        id: 2,
        title: "长链路 8 步自动折叠验证",
        status: "active",
        active_mode: "free",
        context: { sources: [] },
        messages: [
          { id: 20, role: "user", request_id: "r2", status: "completed", content: "排查完整 8 步超时链路", sources: [] },
          {
            id: 21,
            role: "assistant",
            request_id: "r2",
            status: "completed",
            attempt: 1,
            model: "deepseek-v3.2",
            content: FINAL_PROSE,
            sources: [],
            parts: longWorkflowParts,
            parts_meta: { version: 2, total_ms: 62300, thinking_ms: 7400, tool_count: 6, thought_count: 4, step_count: 10, error_count: 1, has_thought: true },
          },
        ],
      });
    }

    if (pathname === "/api/v1/study/sessions/3") {
      return sendJson({
        id: 3,
        title: "SSE 断线重连恢复验证",
        status: "active",
        active_mode: "free",
        context: { sources: [] },
        messages: [
          { id: 30, role: "user", request_id: "r3", status: "completed", content: "测试 SSE 中途断线恢复", sources: [] },
          reconnectSessionState === "generating"
            ? { id: 31, role: "assistant", request_id: "r3", status: "generating", attempt: 1, content: "", sources: [] }
            : {
                id: 31,
                role: "assistant",
                request_id: "r3",
                status: "completed",
                attempt: 1,
                model: "deepseek-v3.2",
                content: "SSE 中途断线后已成功拉取最终已落库回答。",
                sources: [],
                parts: [PARTS_FINAL[0], { id: "text:r3", kind: "text", round: 1, status: "done", ref: "content" }],
                parts_meta: { version: 2, total_ms: 2400, thinking_ms: 2400, tool_count: 0, thought_count: 1, step_count: 1, error_count: 0, has_thought: true },
              },
        ],
      });
    }

    if (pathname.endsWith("/interview-question")) return sendJson(null);
    return sendJson({ items: [] });
  });

  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      resolve({
        baseUrl: `http://127.0.0.1:${port}`,
        releaseStreamFinish,
        getFullOutputRequests: () => fullOutputRequests,
        getReconnectStreamHits: () => reconnectStreamHits,
        close: () => new Promise((r) => server.close(r)),
      });
    });
  });
}

async function runSuite() {
  const shotDir = process.env.PLAN_C_SHOT_DIR || path.join(os.tmpdir(), "interviewbuddy-plan-c-shots");
  fs.mkdirSync(shotDir, { recursive: true });
  const executablePath = requireChromiumExecutable();
  const browser = await chromium.launch({
    executablePath,
    headless: true,
    args: process.platform === "linux" ? ["--no-sandbox", "--disable-dev-shm-usage"] : [],
  });
  const srv = await startMockFullstackServer({ developerMode: false });
  const devSrv = await startMockFullstackServer({ developerMode: true });

  try {
    // 1. Desktop 1440x900 Light + Live Streaming Auto-Fold + Observation Drill-Down + Dark Mode
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "zh-CN" });
    const page = await ctx.newPage();
    const errors = [];
    page.on("pageerror", (err) => errors.push(`pageerror: ${err.message}`));
    page.on("console", (msg) => {
      if (msg.type() === "error") errors.push(`console.error: ${msg.text()}`);
    });

    await page.goto(`${srv.baseUrl}/chat/1`, { waitUntil: "networkidle" });
    const input = page.locator("textarea.ia-composer-input");
    await input.waitFor({ state: "visible", timeout: 15_000 });
    await input.fill("查一下 react.py 超时预算");
    await page.locator('button.ia-chat-send[type="submit"]').click();

    // Verify live streaming: old thought:r0 auto-folded, active thought:r1 auto-expanded!
    const liveRail = page.locator('[data-testid="process-timeline-live"]');
    await liveRail.waitFor({ state: "visible", timeout: 10_000 });
    await page.locator('[data-part-id="thought:r1"][data-expanded="true"]').waitFor({ state: "visible", timeout: 10_000 });
    const r0Expanded = await page.locator('[data-part-id="thought:r0"]').getAttribute("data-expanded");
    assert.equal(r0Expanded, "false", "Old thought must auto-collapse when active round starts");
    await page.screenshot({ path: path.join(shotDir, "live-desktop-streaming.png") });

    // Finish stream -> settled Antigravity compact rail (<= 6 steps stay visible directly)!
    srv.releaseStreamFinish();
    const settledRail = page.locator('[data-testid="process-timeline"]');
    await settledRail.waitFor({ state: "visible", timeout: 10_000 });
    await page.getByText("外层 TurnFuse 传导正常").waitFor({ state: "visible", timeout: 10_000 });
    assert.equal(await settledRail.locator('[data-testid="process-timeline-toggle"]').count(), 0, "<= 6 steps must stay compactly visible without fold bar");

    // Verify parallel batch + subagent tree rendered cleanly without outer box
    assert.equal(await settledRail.locator('[data-testid="process-timeline-batch"]').count(), 1);
    assert.equal(await settledRail.locator('[data-testid="process-timeline-subagent"]').count(), 1);

    // Click thought:r0 to expand Markdown
    await settledRail.locator('[data-part-id="thought:r0"] button').first().click();
    await settledRail.locator('[data-part-id="thought:r0"] [data-testid="process-timeline-thought-body"]').waitFor({ state: "visible" });

    // Click tool:tc_res to open Observation drawer & click "查看完整输出"
    const resTool = settledRail.locator('[data-part-id="tool:tc_res"]');
    await resTool.locator("button").first().click();
    await resTool.locator('[data-testid="process-timeline-observation"]').waitFor({ state: "visible" });
    assert.equal(await resTool.locator('[data-testid="process-timeline-raw-json-toggle"]').count(), 0, "Standard user must not see raw JSON toggle");
    await resTool.locator('[data-testid="process-timeline-load-full"]').click();
    await resTool.getByText("assert outer_timeout >= inner_wall").waitFor({ state: "visible", timeout: 5_000 });
    assert.equal(srv.getFullOutputRequests(), 1, "Must fetch full observation lazily once");

    // Click error child tool -> verify honest recovery CTA (no raw DEVICE_OFFLINE string)
    const errTool = settledRail.locator('[data-part-id="tool:sub_cmd"]');
    await errTool.locator("button").first().click();
    const errObsText = await errTool.locator('[data-testid="process-timeline-observation"]').innerText();
    assert.match(errObsText, /interviewbuddy daemon start/);
    assert.doesNotMatch(errObsText, /DEVICE_OFFLINE/);

    const desktopMetrics = await page.evaluate(measureUI, {
      targets: {
        rail: '[data-testid="process-timeline-body"]',
        thoughtDur: '[data-part-id="thought:r0"] .cp-apr-thought-dur',
        toolTitle: '[data-part-id="tool:tc_res"] .cp-apr-tool-title',
      },
    });
    assert.equal(desktopMetrics.viewport.overflowX, 0, "Desktop must have 0 horizontal overflow");
    assert.ok(
      Math.abs(desktopMetrics.targets.thoughtDur.box.x - desktopMetrics.targets.toolTitle.box.x) <= 24,
      `Thought label must left-align near tool rows (thought x=${desktopMetrics.targets.thoughtDur.box.x}, tool x=${desktopMetrics.targets.toolTitle.box.x})`,
    );
    await page.screenshot({ path: path.join(shotDir, "live-desktop-light-settled.png") });

    // Switch to real Pine-Soot Chalk Night mode via the topbar theme pill and capture
    await page.getByRole("button", { name: /松烟/ }).click();
    await page.waitForTimeout(260);
    await page.screenshot({ path: path.join(shotDir, "live-desktop-dark-settled.png") });

    // 2. Verify SSE disconnect recovery (session 3 drops mid-stream -> reconciles to completed prose)
    await page.goto(`${srv.baseUrl}/chat/3`, { waitUntil: "networkidle" });
    await page.getByText("SSE 中途断线后已成功拉取最终已落库回答。").waitFor({ state: "visible", timeout: 10_000 });
    assert.ok(srv.getReconnectStreamHits() >= 1, "Session 3 must hit SSE stream before recovering via reconcile");

    assert.deepEqual(errors, [], `Unexpected browser errors on desktop: ${errors.join("; ")}`);
    await ctx.close();

    // 3. Verify > 6 Steps Auto-Fold Summary Bar + Developer Tier Raw JSON Toggle
    const devCtx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "zh-CN" });
    const devPage = await devCtx.newPage();
    const devErrors = [];
    devPage.on("pageerror", (err) => devErrors.push(err.message));
    await devPage.goto(`${devSrv.baseUrl}/chat/2`, { waitUntil: "networkidle" });
    const longRail = devPage.locator('[data-testid="process-timeline"]');
    await longRail.waitFor({ state: "visible", timeout: 10_000 });
    const foldToggle = longRail.locator('[data-testid="process-timeline-toggle"]');
    await foldToggle.waitFor({ state: "visible", timeout: 5_000 });
    assert.equal(await longRail.locator('[data-testid="process-timeline-body"]').count(), 0, "> 6 steps must start folded behind 1-line summary bar");
    await foldToggle.click();
    await longRail.locator('[data-testid="process-timeline-body"]').waitFor({ state: "visible", timeout: 5_000 });

    const devResTool = longRail.locator('[data-part-id="tool:tc_res"]');
    await devResTool.locator("button").first().click();
    await devResTool.locator('[data-testid="process-timeline-load-full"]').click();
    const rawToggle = devResTool.locator('[data-testid="process-timeline-raw-json-toggle"]');
    await rawToggle.waitFor({ state: "visible", timeout: 5_000 });
    await rawToggle.click();
    const rawPre = devResTool.locator('[data-testid="process-timeline-raw-json"]');
    await rawPre.waitFor({ state: "visible", timeout: 5_000 });
    assert.match(await rawPre.innerText(), /"source":\s*"trajectory"/);
    assert.deepEqual(devErrors, [], `Unexpected developer view errors: ${devErrors.join("; ")}`);
    await devCtx.close();

    // 4. Mobile 360x680 Android (hasTouch: true) Light & Dark + 390x700 iPhone
    for (const vp of [
      { name: "mob360", width: 360, height: 680, dark: true },
      { name: "mob390", width: 390, height: 700, dark: false },
    ]) {
      const mCtx = await browser.newContext({ viewport: { width: vp.width, height: vp.height }, hasTouch: true, isMobile: true, locale: "zh-CN" });
      const mPage = await mCtx.newPage();
      const mErrors = [];
      mPage.on("pageerror", (err) => mErrors.push(err.message));
      mPage.on("console", (msg) => {
        if (msg.type() === "error") mErrors.push(msg.text());
      });
      await mPage.goto(`${srv.baseUrl}/chat/1`, { waitUntil: "networkidle" });
      await mPage.locator('[data-testid="process-timeline"]').waitFor({ state: "visible", timeout: 10_000 });
      await mPage.locator('[data-part-id="tool:tc_res"] button').first().click();
      await mPage.locator('[data-part-id="tool:tc_res"] [data-testid="process-timeline-observation"]').waitFor({ state: "visible" });

      const mMetrics = await mPage.evaluate(measureUI, {
        targets: {
          thoughtBtn: '[data-part-id="thought:r0"] button.cp-apr-thought-head',
          toolBtn: '[data-part-id="tool:tc_res"] button.cp-apr-tool-head',
        },
      });
      assert.equal(mMetrics.viewport.overflowX, 0, `${vp.name} must have 0 horizontal overflow`);
      assert.ok(mMetrics.targets.thoughtBtn.box.h >= 44, `${vp.name} thought toggle must be >=44px touch target, got ${mMetrics.targets.thoughtBtn.box.h}`);
      assert.ok(mMetrics.targets.toolBtn.box.h >= 44, `${vp.name} tool toggle must be >=44px touch target, got ${mMetrics.targets.toolBtn.box.h}`);
      assert.equal(mMetrics.targets.toolBtn.style.boxShadow, undefined, `${vp.name} must not inherit mobile-controls boxShadow border`);
      await mPage.screenshot({ path: path.join(shotDir, `live-${vp.name}-light.png`) });
      if (vp.dark) {
        await mPage.evaluate(() => {
          document.documentElement.dataset.theme = "dark";
          document.documentElement.dataset.ibTheme = "night";
          document.querySelector(".interview-app")?.setAttribute("data-interview-theme", "dark");
        });
        await mPage.waitForTimeout(260);
        await mPage.screenshot({ path: path.join(shotDir, `live-${vp.name}-dark.png`) });
      }
      assert.deepEqual(mErrors, [], `Unexpected errors on ${vp.name}: ${mErrors.join("; ")}`);
      await mCtx.close();
    }

    // 5. Study Split-Pane Mode (?study_note=6): zero horizontal scrollbar & single-row composer across desktop widths + default ratio
    for (const sp of [
      { name: "study-1440", width: 1440, height: 900, ratio: 0.42 },
      { name: "study-1280", width: 1280, height: 720, ratio: 0.42 },
      { name: "study-820-default", width: 820, height: 768, ratio: 0.42, checkModelPicker: true },
      { name: "study-820-wide55", width: 820, height: 768, ratio: 0.55, checkSwitcherMenu: true, checkModelPicker: true },
      { name: "study-769-default", width: 769, height: 768, ratio: 0.42, checkModelPicker: true },
    ]) {
      const sCtx = await browser.newContext({ viewport: { width: sp.width, height: sp.height }, locale: "zh-CN" });
      await sCtx.addInitScript(({ ratio }) => {
        localStorage.setItem("ib:study_split_chat_ratio_v1", String(ratio));
      }, { ratio: sp.ratio });
      const sPage = await sCtx.newPage();
      const sErrors = [];
      sPage.on("pageerror", (err) => sErrors.push(err.message));
      await sPage.goto(`${srv.baseUrl}/chat/2?study_note=6&tab=read`, { waitUntil: "networkidle" });
      await sPage.locator('[data-testid="study-split-pane"]').waitFor({ state: "visible", timeout: 10_000 });
      await sPage.locator('[data-testid="process-timeline-toggle"]').click();
      await sPage.locator('[data-testid="process-timeline-body"]').waitFor({ state: "visible", timeout: 5_000 });
      await sPage.locator('[data-part-id="tool:wf_study"] button.cp-apr-tool-head').click();
      await sPage.locator('[data-part-id="tool:wf_study"] [data-testid="process-timeline-observation"]').waitFor({ state: "visible", timeout: 5_000 });

      const splitMetrics = await sPage.evaluate(() => {
        const ws = document.querySelector(".ia-chat-workspace");
        const scroll = document.querySelector(".ia-chat-scroll");
        const bar = document.querySelector(".ia-composer-minimal-bar");
        const toolRight = document.querySelector('[data-part-id="tool:wf_study"] .cp-apr-tool-right');
        const closeBtn = document.querySelector('[data-testid="study-close-btn"]');
        const scrollRect = scroll?.getBoundingClientRect();
        const toolRightRect = toolRight?.getBoundingClientRect();
        const closeRect = closeBtn?.getBoundingClientRect();
        return {
          vpOverflowX: Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth),
          wsOverflowX: ws ? Math.max(0, ws.scrollWidth - ws.clientWidth) : -1,
          chatScrollOverflowX: scroll ? Math.max(0, scroll.scrollWidth - scroll.clientWidth) : -1,
          composerBarHeight: bar ? Math.round(bar.getBoundingClientRect().height) : -1,
          composerBarOverflowX: bar ? Math.max(0, bar.scrollWidth - bar.clientWidth) : -1,
          toolRightInside: Boolean(scrollRect && toolRightRect && toolRightRect.right <= scrollRect.right + 1),
          closeBtnInside: Boolean(closeRect && closeRect.right <= window.innerWidth + 1 && closeRect.width > 0),
        };
      });
      assert.equal(splitMetrics.vpOverflowX, 0, `${sp.name}: viewport must have 0 horizontal overflow`);
      assert.equal(splitMetrics.wsOverflowX, 0, `${sp.name}: study workspace must have 0 horizontal overflow`);
      assert.equal(splitMetrics.chatScrollOverflowX, 0, `${sp.name}: study chat scroll pane must have 0 horizontal overflow`);
      assert.ok(splitMetrics.composerBarHeight > 0 && splitMetrics.composerBarHeight <= 44, `${sp.name}: composer bar must stay single-row, got ${splitMetrics.composerBarHeight}px`);
      assert.equal(splitMetrics.composerBarOverflowX, 0, `${sp.name}: composer bar must not overflow horizontally`);
      assert.equal(splitMetrics.toolRightInside, true, `${sp.name}: tool status/duration must stay inside chat scroll bounds`);
      assert.equal(splitMetrics.closeBtnInside, true, `${sp.name}: study pane close button must remain visible`);

      if (sp.checkSwitcherMenu) {
        await sPage.locator('[data-testid="study-lesson-switcher-btn"]').click();
        await sPage.locator('[data-testid="study-lesson-menu"]').waitFor({ state: "visible", timeout: 5_000 });
        const menuFits = await sPage.evaluate(() => {
          const pane = document.querySelector(".cp-study-pane")?.getBoundingClientRect();
          const menu = document.querySelector('[data-testid="study-lesson-menu"]')?.getBoundingClientRect();
          return Boolean(pane && menu && menu.right <= pane.right + 1 && menu.left >= pane.left - 1);
        });
        assert.equal(menuFits, true, `${sp.name}: lesson switcher menu must stay inside study pane bounds`);
        await sPage.keyboard.press("Escape");
      }

      if (sp.checkModelPicker) {
        await sPage.locator('[data-testid="composer-model-picker"]').click();
        await sPage.locator('[data-testid="composer-model-picker-menu"]').waitFor({ state: "visible", timeout: 5_000 });
        const pickerFit = await sPage.evaluate(() => {
          const ws = document.querySelector(".ia-chat-workspace")?.getBoundingClientRect();
          const menu = document.querySelector('[data-testid="composer-model-picker-menu"]')?.getBoundingClientRect();
          return {
            ok: Boolean(ws && menu && menu.left >= ws.left - 1 && menu.right <= ws.right + 1),
            wsLeft: ws ? Math.round(ws.left) : -1,
            wsRight: ws ? Math.round(ws.right) : -1,
            menuLeft: menu ? Math.round(menu.left) : -1,
            menuRight: menu ? Math.round(menu.right) : -1,
          };
        });
        assert.equal(
          pickerFit.ok,
          true,
          `${sp.name}: model picker menu must stay inside chat workspace bounds (ws=[${pickerFit.wsLeft},${pickerFit.wsRight}], menu=[${pickerFit.menuLeft},${pickerFit.menuRight}])`,
        );
        await sPage.keyboard.press("Escape");
      }

      assert.deepEqual(sErrors, [], `Unexpected errors on ${sp.name}: ${sErrors.join("; ")}`);
      await sCtx.close();
    }

    // 6. Landscape mobile (844x390 coarse pointer): composer bar must NOT collapse to 0px under inline-size containment
    {
      const lCtx = await browser.newContext({ viewport: { width: 844, height: 390 }, hasTouch: true, isMobile: true, locale: "zh-CN" });
      const lPage = await lCtx.newPage();
      const lErrors = [];
      lPage.on("pageerror", (err) => lErrors.push(err.message));
      await lPage.goto(`${srv.baseUrl}/chat/1`, { waitUntil: "networkidle" });
      await lPage.locator("textarea.ia-composer-input").waitFor({ state: "visible", timeout: 10_000 });
      const landMetrics = await lPage.evaluate(() => {
        const bar = document.querySelector(".ia-composer-minimal-bar");
        const box = document.querySelector(".ia-chat-composer-box");
        const barRect = bar?.getBoundingClientRect();
        const btns = Array.from(document.querySelectorAll(".ia-composer-minimal-bar button"))
          .filter((b) => getComputedStyle(b).display !== "none")
          .map((b) => {
            const r = b.getBoundingClientRect();
            return { right: r.right, left: r.left, width: r.width };
          });
        return {
          vpOverflowX: Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth),
          barContainer: bar ? getComputedStyle(bar).containerType : null,
          barWidth: barRect ? Math.round(barRect.width) : 0,
          boxOverflowX: box ? Math.max(0, box.scrollWidth - box.clientWidth) : -1,
          allButtonsInside: btns.length >= 4 && btns.every((b) => b.width > 0 && b.left >= 0 && b.right <= window.innerWidth + 1),
        };
      });
      assert.equal(landMetrics.vpOverflowX, 0, "Landscape 844x390 must have 0 horizontal overflow");
      assert.equal(landMetrics.barContainer, "normal", "Landscape mobile must not activate desktop composer-bar inline-size container");
      assert.ok(landMetrics.barWidth >= 100, `Landscape mobile composer bar must not collapse, got ${landMetrics.barWidth}px`);
      assert.equal(landMetrics.boxOverflowX, 0, `Landscape mobile composer box must not overflow, got ${landMetrics.boxOverflowX}px`);
      assert.equal(landMetrics.allButtonsInside, true, "All landscape mobile composer buttons must stay inside viewport");
      assert.deepEqual(lErrors, [], `Unexpected errors on landscape 844x390: ${lErrors.join("; ")}`);
      await lCtx.close();
    }

    console.log(
      JSON.stringify({
        ok: true,
        desktopOverflowX: 0,
        studySplitVerified: ["1440x900", "1280x720", "820x768(0.42/0.55)", "769x768(0.42)"],
        landscapeMobileVerified: "844x390",
        sseDisconnectRecovered: true,
        longFoldVerified: true,
        developerRawJsonVerified: true,
        mobileViewports: ["360x680", "390x700"],
        fullOutputRequests: srv.getFullOutputRequests(),
      }),
    );
  } finally {
    await browser.close();
    await srv.close();
    await devSrv.close();
  }
}

runSuite().catch((err) => {
  console.error(err);
  process.exit(1);
});
