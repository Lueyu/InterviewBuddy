import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";
import { requireChromiumExecutable } from "./chromium.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = path.resolve(__dirname, "..", "..");
const DIST_DIR = path.join(WEB_ROOT, "dist");

const EXECUTABLE_SCRIPT_TYPES = new Set([
  "",
  "text/javascript",
  "application/javascript",
  "module",
]);

const MIME_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".mjs": "application/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".webmanifest": "application/manifest+json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".webp": "image/webp",
  ".gif": "image/gif",
  ".ico": "image/x-icon",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
  ".ttf": "font/ttf",
  ".wasm": "application/wasm",
  ".map": "application/json; charset=utf-8",
};

const USER_PROMPT = "请拆解 Hybrid RAG 中 BM25 与向量检索如何用 RRF 融合，并给我一份可保存的学习笔记提案。";
const STREAM_MARKER_1 = "LIVE_STREAM_CHUNK_1";
const STREAM_MARKER_2 = "LIVE_STREAM_CHUNK_2";
const STREAM_MARKER_FINAL = "LIVE_STREAM_FINAL";

const STREAM_PART_1 =
  `### Hybrid RAG 检索与精排闭环\n\n` +
  `第一阶段（${STREAM_MARKER_1}）：BM25 词法召回与稠密向量检索并行召回 Top-K 候选片段，`;
const STREAM_PART_2 =
  `随后通过 RRF 倒数秩融合（${STREAM_MARKER_2}，k=60）合并两路排序，消除不同打分空间的量纲偏差。\n\n`;
const STREAM_PART_3 =
  `<script>window.__chatXss = "script";</script><img src="x" onerror="window.__chatXss='img'">\n\n` +
  `最终结论（${STREAM_MARKER_FINAL}）：融合候选经 Cross-Encoder 精排后输入回答生成，并附上待审批的笔记落库提案。`;
const FULL_ASSISTANT_CONTENT = STREAM_PART_1 + STREAM_PART_2 + STREAM_PART_3;

const HITL_PROPOSAL_TITLE = "保存 Hybrid RAG 检索笔记至资料库";
const HITL_PROPOSAL_PATH = "notes/hybrid-rag-rrf.md";

const XSS_BANK_QUESTION = {
  id: 901,
  short_code: "E2E-XSS-1",
  title: "Hybrid RAG 安全性与 DOMPurify 验证题",
  qtype: "short_answer",
  topic: "rag",
  difficulty: 2,
  source_type: "USER_PRIVATE",
  status: "APPROVED",
  tags: ["rag", "security"],
};

const XSS_BANK_DETAIL = {
  ...XSS_BANK_QUESTION,
  answer_html:
    `<div class="ans-tldr evil-injected">` +
    `<p>DOMPurify 清洗后的安全参考解析</p>` +
    `<script>window.__reviewXss = "script";</script>` +
    `<img src="x" onerror="window.__reviewXss='img'">` +
    `<a href="javascript:alert(1)">恶意链接</a>` +
    `<svg onload="window.__reviewXss='svg'"><circle r="4"></circle></svg>` +
    `<details><summary>展开核对要点</summary><p>RRF k=60 融合后送精排。</p></details>` +
    `</div>`,
};

function computeScriptSha256(scriptBody) {
  const digest = crypto
    .createHash("sha256")
    .update(Buffer.from(scriptBody, "utf8"))
    .digest("base64");
  return `'sha256-${digest}'`;
}

/**
 * Extract CSP3 SHA-256 hashes for all executable inline <script> blocks in HTML,
 * matching server/app/api/security_headers.py (LF-normalized + raw bytes).
 */
function extractInlineScriptHashes(htmlText) {
  const hashes = [];
  const scriptRe = /<script\b([^>]*)>([\s\S]*?)<\/script>/gi;
  let match;
  while ((match = scriptRe.exec(htmlText)) !== null) {
    const attrs = match[1] || "";
    const body = match[2] || "";
    if (!body) continue;
    if (/\bsrc\s*=/i.test(attrs)) continue;
    const typeMatch = /\btype\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/i.exec(attrs);
    const rawType = (typeMatch?.[1] ?? typeMatch?.[2] ?? typeMatch?.[3] ?? "")
      .trim()
      .toLowerCase()
      .split(";")[0]
      .trim();
    if (!EXECUTABLE_SCRIPT_TYPES.has(rawType)) continue;
    const lfBody = body.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
    for (const candidate of [lfBody, body]) {
      const token = computeScriptSha256(candidate);
      if (!hashes.includes(token)) hashes.push(token);
    }
  }
  return hashes;
}

/**
 * Exact production H5 Content-Security-Policy & defense headers
 * mirroring server/app/api/security_headers.py.
 */
function buildProductionSecurityHeaders(indexHtmlText) {
  const scriptHashes = extractInlineScriptHashes(indexHtmlText);
  assert.ok(
    scriptHashes.length > 0,
    "Expected at least one inline theme-init <script> hash extracted from web/dist/index.html",
  );
  const scriptTokens = ["'self'", "'wasm-unsafe-eval'", ...scriptHashes];
  const csp = [
    "default-src 'self'",
    "base-uri 'self'",
    "object-src 'none'",
    "frame-ancestors 'none'",
    "form-action 'self'",
    `script-src ${scriptTokens.join(" ")}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "font-src 'self' data:",
    "media-src 'self' blob: data:",
    "worker-src 'self' blob:",
    "frame-src 'self' blob:",
    "connect-src 'self' ws: wss: http://127.0.0.1:* http://localhost:* https:",
  ].join("; ");

  return {
    "Content-Security-Policy": csp,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), geolocation=(), payment=(), usb=()",
  };
}

function readJsonBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on("data", (chunk) => chunks.push(chunk));
    req.on("end", () => {
      const raw = Buffer.concat(chunks).toString("utf8").trim();
      if (!raw) {
        resolve({});
        return;
      }
      try {
        resolve(JSON.parse(raw));
      } catch (err) {
        reject(err);
      }
    });
    req.on("error", reject);
  });
}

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
    allowed_tools: ["search_knowledge", "propose_resource_change"],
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
      password_rules: {
        min_length: 8,
        max_length: 128,
        require_mixed_classes: false,
      },
    },
    authMe: {
      authenticated: true,
      auth_method: "password",
      is_owner: false,
      account: {
        id: 1,
        username: "e2e_learner",
        display_name: "E2E Learner",
        is_owner: false,
        account_tier: "standard",
        has_password: true,
        workspace_id: 1,
        workspace_slug: "personal",
        workspace_name: "个人工作空间",
      },
      workspace: {
        id: 1,
        slug: "personal",
        name: "个人工作空间",
        is_demo: false,
      },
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
        model: "deepseek-chat",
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
      account: { display_name: "E2E Learner", email: "e2e@example.local" },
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
      counts: {
        evidence: 2,
        memory: 1,
        tasks: 0,
        questions: 1,
        imports_review: 0,
        exams: 0,
        drafts: 0,
        publications: 0,
      },
      connections: {
        llm: { active: true, provider: "deepseek", model: "deepseek-chat" },
        github_publish: {
          active: false,
          target_repo: "",
          base_branch: "main",
          content_dir: "",
          auto_merge_default: false,
        },
      },
    },
    settingsModels: {
      default_model_id: "deepseek::deepseek-chat",
      fast_model_id: "deepseek::deepseek-chat",
      models: [
        {
          id: "deepseek::deepseek-chat",
          model: "deepseek-chat",
          label: "DeepSeek Chat (E2E)",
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
    packs: {
      default_pack_id: "ai-engineering",
      packs: [aiPack],
    },
    dashboard: {
      workspace: {
        id: 1,
        slug: "personal",
        name: "个人工作空间",
        target_role: "AI Agent 工程师",
        target_level: "senior",
        is_demo: false,
      },
      stats: {
        evidence_total: 2,
        pending_skills: 1,
        today_tasks: 0,
        pending_imports: 0,
      },
      gap: null,
      domains: [],
      today_tasks: [],
      pending_imports: [],
      recent_activity: [],
    },
    twinProfile: {
      pack: { pack_id: "ai-engineering", name_zh: "互联网技术 / AI", domain_count: 0 },
      competencies: [],
      due_retests: [],
      sprint: null,
      facts: [],
      habits: [],
      spoken_narratives: null,
    },
    librarySummary: {
      counts: {
        memory: 1,
        core_memory: 0,
        projects: 0,
        questions: 1,
        wrong_questions: 0,
        admitted_notes: 0,
        interview_sets: 0,
        notes: 0,
        study_notes: 0,
        podcasts_previewable: 0,
        materials: 0,
        history: 0,
      },
      recent_note_titles: [],
      sources: [],
      audio_capabilities: { tts_configured: false, asr_configured: false },
      podcasts: { episodes: [], total: 0 },
    },
    knowledgeSummary: {
      counts_by_kind: {
        uploaded_file: 0,
        library_note: 0,
        library_question: 1,
        library_interview_set: 0,
        project_dossier: 0,
        jd_source: 0,
      },
      total_ready: 1,
    },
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
      paired_device_ids: [],
      sandbox_execution_supported: false,
      device_execution_available: false,
    },
    storageQuota: {
      workspace_id: 1,
      quota_bytes: null,
      used_bytes: 1024,
      remaining_bytes: null,
      usage_pct: 0,
      exceeded: false,
      breakdown: {
        knowledge_documents: 0,
        search_chunks: 0,
        study_messages: 0,
        memories: 0,
        podcasts: 0,
        projects: 0,
      },
      guidance: [],
    },
  };
}

function createE2EServer(distDir) {
  const indexHtmlPath = path.join(distDir, "index.html");
  if (!fs.existsSync(indexHtmlPath)) {
    throw new Error(
      `Built SPA entrypoint not found at ${indexHtmlPath}. Run "npm run build" in web/ before running "npm run test:e2e".`,
    );
  }
  const indexHtmlBuf = fs.readFileSync(indexHtmlPath);
  const indexHtmlText = indexHtmlBuf.toString("utf8");
  const securityHeaders = buildProductionSecurityHeaders(indexHtmlText);
  const fixtures = createFixtures();

  let nextSessionId = 101;
  let nextMessageId = 1001;
  const sessions = new Map();
  const proposals = new Map();
  const activeStreamTimers = new Set();

  function sendJson(res, statusCode, payload) {
    const body = JSON.stringify(payload);
    res.writeHead(statusCode, {
      ...securityHeaders,
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
    });
    res.end(body);
  }

  function buildFinalArtifacts(sessionId, assistantMsgId) {
    const finalTimeline = [
      {
        id: "thought:r1",
        kind: "thought",
        round: 1,
        status: "done",
        text: "先检索知识库中的 Hybrid RAG / RRF 融合资料，再生成可保存的学习笔记提案。",
        elapsed_ms: 140,
      },
      {
        id: "tool:tc1",
        kind: "tool",
        round: 1,
        tool: "search_knowledge",
        title_zh: "检索知识库",
        title_en: "Search library",
        args_summary: "Hybrid RAG RRF",
        status: "done",
        elapsed_ms: 165,
        result_summary: "命中 3 篇 · BM25 + Dense Vector RRF(k=60) 与精排策略",
      },
    ];
    const finalMeta = {
      total_ms: 1180,
      thinking_ms: 140,
      tool_count: 1,
      error_count: 0,
      has_thought: true,
    };
    const proposal = {
      type: "tool_proposal",
      invocation_id: 7001,
      session_id: sessionId,
      message_id: assistantMsgId,
      tool_name: "propose_resource_change",
      side_effect_level: "PROPOSAL_WRITE",
      idempotency_key: `e2e-hitl-${sessionId}-${assistantMsgId}`,
      status: "PENDING_APPROVAL",
      title: HITL_PROPOSAL_TITLE,
      summary: "将本次梳理的 Hybrid RAG 检索与精排要点写入学习笔记，需你审批后落库。",
      risk_tier: "T2",
      diff_fields: [
        {
          label: HITL_PROPOSAL_PATH,
          before: "（新建文件）",
          after: "BM25 + Dense Vector -> RRF(k=60) -> Cross-Encoder Rerank",
        },
      ],
      revision: 1,
    };
    proposals.set(proposal.invocation_id, proposal);
    return { finalTimeline, finalMeta, proposal };
  }

  function handleSseStream(req, res, sessionId, assistantMsgId) {
    const session = sessions.get(sessionId);
    const msg = session?.messages.find((m) => m.id === assistantMsgId);
    if (!session || !msg) {
      sendJson(res, 404, { detail: "Message not found" });
      return;
    }

    res.writeHead(200, {
      ...securityHeaders,
      "Content-Type": "text/event-stream; charset=utf-8",
      "Cache-Control": "no-cache, no-transform",
      Connection: "keep-alive",
      "X-Accel-Buffering": "no",
    });
    res.flushHeaders?.();

    const { finalTimeline, finalMeta, proposal } = buildFinalArtifacts(sessionId, assistantMsgId);

    const runningTimeline = [
      {
        id: "thought:r1",
        kind: "thought",
        round: 1,
        status: "streaming",
        text: "先检索知识库中的 Hybrid RAG / RRF 融合资料，再生成可保存的学习笔记提案。",
        elapsed_ms: 80,
      },
      {
        id: "tool:tc1",
        kind: "tool",
        round: 1,
        tool: "search_knowledge",
        title_zh: "检索知识库",
        title_en: "Search library",
        args_summary: "Hybrid RAG RRF",
        status: "running",
        elapsed_ms: null,
        result_summary: "",
      },
    ];

    const frames = [
      {
        delayMs: 40,
        event: "snapshot",
        payload: {
          id: assistantMsgId,
          status: "generating",
          content: "",
          model: "deepseek-chat",
          attempt: msg.attempt,
          error: null,
          stage: "tool_call",
          process_timeline: runningTimeline,
          process_meta: {
            total_ms: 80,
            thinking_ms: 80,
            tool_count: 1,
            error_count: 0,
            has_thought: true,
          },
        },
      },
      {
        delayMs: 240,
        event: "snapshot",
        payload: {
          id: assistantMsgId,
          status: "generating",
          content: STREAM_PART_1,
          model: "deepseek-chat",
          attempt: msg.attempt,
          error: null,
          stage: "streaming",
          process_timeline: finalTimeline,
          process_meta: {
            total_ms: 305,
            thinking_ms: 140,
            tool_count: 1,
            error_count: 0,
            has_thought: true,
          },
        },
      },
      {
        delayMs: 640,
        event: "snapshot",
        payload: {
          id: assistantMsgId,
          status: "generating",
          content: STREAM_PART_1 + STREAM_PART_2,
          model: "deepseek-chat",
          attempt: msg.attempt,
          error: null,
          stage: "streaming",
          process_timeline: finalTimeline,
          process_meta: {
            total_ms: 700,
            thinking_ms: 140,
            tool_count: 1,
            error_count: 0,
            has_thought: true,
          },
        },
      },
      {
        delayMs: 1040,
        event: "snapshot",
        payload: {
          id: assistantMsgId,
          status: "generating",
          content: FULL_ASSISTANT_CONTENT,
          model: "deepseek-chat",
          attempt: msg.attempt,
          error: null,
          stage: "streaming",
          process_timeline: finalTimeline,
          process_meta: {
            total_ms: 1080,
            thinking_ms: 140,
            tool_count: 1,
            error_count: 0,
            has_thought: true,
          },
        },
      },
      {
        delayMs: 1220,
        event: "done",
        terminal: true,
        payload: {
          id: assistantMsgId,
          status: "completed",
          content: FULL_ASSISTANT_CONTENT,
          model: "deepseek-chat",
          attempt: msg.attempt,
          error: null,
          stage: "done",
          process_timeline: finalTimeline,
          process_meta: finalMeta,
        },
      },
    ];

    let closed = false;
    const localTimers = [];

    const cleanup = () => {
      closed = true;
      for (const timer of localTimers) {
        clearTimeout(timer);
        activeStreamTimers.delete(timer);
      }
      localTimers.length = 0;
    };

    req.on("close", cleanup);
    res.on("close", cleanup);

    for (const frame of frames) {
      const timer = setTimeout(() => {
        activeStreamTimers.delete(timer);
        if (closed || res.writableEnded) return;
        if (frame.terminal) {
          msg.status = "completed";
          msg.content = FULL_ASSISTANT_CONTENT;
          msg.process_timeline = finalTimeline;
          msg.process_meta = finalMeta;
          msg.tool_proposals = [proposal];
          msg.trace = {
            stage: "done",
            model: "deepseek-chat",
            duration_ms: finalMeta.total_ms,
            totalMs: finalMeta.total_ms,
            process_timeline: finalTimeline,
            process_meta: finalMeta,
          };
        } else {
          msg.content = frame.payload.content;
          msg.process_timeline = frame.payload.process_timeline;
          msg.process_meta = frame.payload.process_meta;
        }
        res.write(`event: ${frame.event}\ndata: ${JSON.stringify(frame.payload)}\n\n`);
        if (frame.terminal) {
          res.end();
        }
      }, frame.delayMs);
      localTimers.push(timer);
      activeStreamTimers.add(timer);
    }
  }

  async function handleApi(req, res, pathname) {
    const method = (req.method || "GET").toUpperCase();

    if (method === "GET" && pathname === "/api/v1/auth/providers") {
      return sendJson(res, 200, fixtures.authProviders);
    }
    if (method === "GET" && pathname === "/api/v1/auth/me") {
      return sendJson(res, 200, fixtures.authMe);
    }
    if (method === "GET" && pathname === "/api/v1/onboarding/state") {
      return sendJson(res, 200, fixtures.onboardingState);
    }
    if (method === "PATCH" && pathname === "/api/v1/onboarding/state") {
      return sendJson(res, 200, fixtures.onboardingState);
    }
    if (method === "GET" && pathname === "/api/v1/settings/overview") {
      return sendJson(res, 200, fixtures.settingsOverview);
    }
    if (method === "GET" && pathname === "/api/v1/settings/models") {
      return sendJson(res, 200, fixtures.settingsModels);
    }
    if (method === "GET" && pathname === "/api/v1/settings/llm") {
      return sendJson(res, 200, { active: true, provider: "deepseek", model: "deepseek-chat" });
    }
    if (method === "GET" && pathname === "/api/v1/settings/llm/readiness") {
      return sendJson(res, 200, { ready: true, configured: true });
    }
    if (method === "GET" && pathname === "/api/v1/packs") {
      return sendJson(res, 200, fixtures.packs);
    }
    if (method === "GET" && pathname === "/api/v1/dashboard") {
      return sendJson(res, 200, fixtures.dashboard);
    }
    if (method === "GET" && pathname === "/api/v1/projects") {
      return sendJson(res, 200, { items: [] });
    }
    if (method === "GET" && pathname === "/api/v1/devices") {
      return sendJson(res, 200, {
        items: [],
        total_count: 0,
        online_count: 0,
        queued_tasks_count: 0,
      });
    }
    if (method === "GET" && pathname === "/api/v1/devices/approvals/pending") {
      return sendJson(res, 200, { items: [], total_count: 0 });
    }
    if (method === "GET" && pathname === "/api/v1/tasks") {
      return sendJson(res, 200, { concurrency: { active: 0, limit: 3 }, tasks: [] });
    }
    if (method === "POST" && pathname === "/api/v1/tasks/errors/report") {
      await readJsonBody(req);
      return sendJson(res, 200, { ok: true });
    }
    if (method === "GET" && pathname === "/api/v1/audio/capabilities") {
      return sendJson(res, 200, {
        tts_configured: false,
        asr_configured: false,
        browser_fallback: true,
      });
    }
    if (method === "GET" && pathname === "/api/v1/twin/profile") {
      return sendJson(res, 200, fixtures.twinProfile);
    }
    if (method === "GET" && pathname === "/api/v1/library/summary") {
      return sendJson(res, 200, fixtures.librarySummary);
    }
    if (method === "GET" && pathname === "/api/v1/knowledge/summary") {
      return sendJson(res, 200, fixtures.knowledgeSummary);
    }
    if (method === "GET" && pathname === "/api/v1/exams") {
      return sendJson(res, 200, { history: [] });
    }
    if (method === "GET" && pathname === "/api/v1/memory") {
      return sendJson(res, 200, { items: [] });
    }
    if (method === "GET" && pathname === "/api/v1/runtime/capabilities") {
      return sendJson(res, 200, fixtures.runtimeCapabilities);
    }
    if (method === "GET" && pathname === "/api/v1/runtime/storage-quota") {
      return sendJson(res, 200, fixtures.storageQuota);
    }
    if (method === "GET" && pathname === "/api/v1/bank/interview-sets") {
      return sendJson(res, 200, { items: [] });
    }
    if (method === "GET" && pathname === "/api/v1/bank") {
      return sendJson(res, 200, {
        total: 1,
        items: [XSS_BANK_QUESTION],
        facets: { topics: [{ name: "rag", count: 1 }] },
      });
    }
    if (method === "GET" && pathname === `/api/v1/bank/${XSS_BANK_QUESTION.short_code}`) {
      return sendJson(res, 200, XSS_BANK_DETAIL);
    }

    // Study Sessions list / create
    if (method === "GET" && pathname === "/api/v1/study/sessions") {
      const items = [...sessions.values()]
        .sort((a, b) => b.id - a.id)
        .map((s) => ({
          id: s.id,
          title: s.title,
          is_generating: s.messages.some((m) => m.status === "generating"),
          generating_stage:
            s.messages.find((m) => m.status === "generating")?.trace?.stage ?? null,
        }));
      return sendJson(res, 200, { items });
    }
    if (method === "POST" && pathname === "/api/v1/study/sessions") {
      const body = await readJsonBody(req);
      const id = nextSessionId++;
      const session = {
        id,
        title: String(body.title || body.topic || "新对话").slice(0, 80),
        status: "active",
        active_mode: "free",
        context: {
          topic: typeof body.topic === "string" ? body.topic : undefined,
        },
        messages: [],
      };
      sessions.set(id, session);
      return sendJson(res, 200, session);
    }

    // Study Session detail / patch
    const sessionDetailMatch = /^\/api\/v1\/study\/sessions\/(\d+)$/.exec(pathname);
    if (sessionDetailMatch) {
      const sessionId = Number(sessionDetailMatch[1]);
      const session = sessions.get(sessionId);
      if (!session) {
        return sendJson(res, 404, { detail: `Session ${sessionId} not found` });
      }
      if (method === "GET") {
        return sendJson(res, 200, session);
      }
      if (method === "PATCH") {
        const body = await readJsonBody(req);
        if (typeof body.status === "string") session.status = body.status;
        if (typeof body.active_mode === "string") session.active_mode = body.active_mode;
        return sendJson(res, 200, session);
      }
    }

    // Session note-jobs
    const noteJobsMatch = /^\/api\/v1\/study\/sessions\/(\d+)\/note-jobs$/.exec(pathname);
    if (noteJobsMatch && method === "GET") {
      return sendJson(res, 200, { items: [] });
    }

    // Send message to session
    const postMsgMatch = /^\/api\/v1\/study\/sessions\/(\d+)\/messages$/.exec(pathname);
    if (postMsgMatch && method === "POST") {
      const sessionId = Number(postMsgMatch[1]);
      const session = sessions.get(sessionId);
      if (!session) {
        return sendJson(res, 404, { detail: `Session ${sessionId} not found` });
      }
      const body = await readJsonBody(req);
      const requestId = String(body.request_id || `req-${Date.now()}`);
      const role = body.agent_role || "coach";
      const userMsgId = nextMessageId++;
      const assistantMsgId = nextMessageId++;

      session.messages.push({
        id: userMsgId,
        role: "user",
        agent_role: role,
        request_id: requestId,
        content: String(body.content || ""),
        status: "completed",
        attempt: 1,
        created_at: new Date().toISOString(),
      });
      session.messages.push({
        id: assistantMsgId,
        role: "assistant",
        agent_role: role,
        request_id: requestId,
        content: "",
        status: "generating",
        attempt: 1,
        model: "deepseek-chat",
        trace: { stage: "thinking", model: "deepseek-chat" },
        process_timeline: [],
        process_meta: null,
        created_at: new Date().toISOString(),
      });

      return sendJson(res, 200, {
        status: "accepted",
        session_id: sessionId,
        user_message_id: userMsgId,
        assistant_message_id: assistantMsgId,
        attempt: 1,
      });
    }

    // Message SSE stream
    const streamMatch = /^\/api\/v1\/study\/sessions\/(\d+)\/messages\/(\d+)\/stream$/.exec(
      pathname,
    );
    if (streamMatch && method === "GET") {
      handleSseStream(req, res, Number(streamMatch[1]), Number(streamMatch[2]));
      return;
    }

    // HITL tool-invocation approve/reject
    const hitlMatch = /^\/api\/v1\/tool-invocations\/(\d+)\/(approve|reject)$/.exec(pathname);
    if (hitlMatch && method === "POST") {
      await readJsonBody(req);
      const invId = Number(hitlMatch[1]);
      const action = hitlMatch[2];
      const existing = proposals.get(invId);
      if (!existing) {
        return sendJson(res, 404, { detail: "Invocation not found" });
      }
      existing.status = action === "approve" ? "EXECUTED" : "REJECTED";
      existing.revision += 1;
      existing.result = action === "approve" ? { ok: true, note_id: 501 } : null;
      return sendJson(res, 200, existing);
    }

    // Graceful 200 defaults for optional background reads (curriculum, study notes, etc.)
    if (method === "GET") {
      return sendJson(res, 200, { items: [] });
    }
    return sendJson(res, 200, { ok: true });
  }

  function serveStatic(req, res, pathname) {
    if (pathname === "/favicon.ico") {
      res.writeHead(204, securityHeaders);
      res.end();
      return;
    }
    const cleanRel = pathname.replace(/^\/+/, "");
    const resolved = path.resolve(distDir, cleanRel);
    const insideDist = resolved === distDir || resolved.startsWith(distDir + path.sep);

    if (cleanRel && insideDist && fs.existsSync(resolved) && fs.statSync(resolved).isFile()) {
      const ext = path.extname(resolved).toLowerCase();
      res.writeHead(200, {
        ...securityHeaders,
        "Content-Type": MIME_TYPES[ext] || "application/octet-stream",
        "Cache-Control": cleanRel.startsWith("assets/")
          ? "public, max-age=31536000, immutable"
          : "no-cache",
      });
      fs.createReadStream(resolved).pipe(res);
      return;
    }

    if (cleanRel.startsWith("assets/")) {
      res.writeHead(404, { ...securityHeaders, "Content-Type": "text/plain; charset=utf-8" });
      res.end("Asset Not Found");
      return;
    }

    // SPA fallback to index.html with strict H5 CSP
    res.writeHead(200, {
      ...securityHeaders,
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-cache",
    });
    res.end(indexHtmlBuf);
  }

  const server = http.createServer((req, res) => {
    const parsed = new URL(req.url || "/", "http://127.0.0.1");
    if (parsed.pathname.startsWith("/api/")) {
      void handleApi(req, res, parsed.pathname).catch((err) => {
        if (!res.headersSent) {
          sendJson(res, 500, { detail: err instanceof Error ? err.message : String(err) });
        }
      });
      return;
    }
    serveStatic(req, res, parsed.pathname);
  });

  const closeAll = async () => {
    for (const timer of activeStreamTimers) {
      clearTimeout(timer);
    }
    activeStreamTimers.clear();
    await new Promise((resolve) => server.close(resolve));
  };

  return { server, securityHeaders, closeAll };
}

async function run() {
  const executablePath = requireChromiumExecutable();
  const { server, closeAll } = createE2EServer(DIST_DIR);

  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address();
  const baseUrl = `http://127.0.0.1:${port}`;

  let browser;
  try {
    browser = await chromium.launch({
      executablePath,
      headless: true,
      args: process.platform === "linux" ? ["--no-sandbox", "--disable-dev-shm-usage"] : [],
    });
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      locale: "zh-CN",
    });
    const page = await context.newPage();

    const pageErrors = [];
    const consoleErrors = [];
    const httpErrors = [];

    page.on("pageerror", (err) => {
      pageErrors.push(err.message || String(err));
    });
    page.on("console", (msg) => {
      if (msg.type() === "error") {
        consoleErrors.push(msg.text());
      }
    });
    page.on("response", (response) => {
      if (response.status() >= 400) {
        httpErrors.push(`${response.status()} ${response.url()}`);
      }
    });

    // Passive CSP violation & progressive streaming DOM observer (zero app-state injection)
    await page.addInitScript(() => {
      window.__e2eCspViolations = [];
      document.addEventListener("securitypolicyviolation", (event) => {
        window.__e2eCspViolations.push({
          violatedDirective: event.violatedDirective,
          effectiveDirective: event.effectiveDirective,
          blockedURI: event.blockedURI,
          sourceFile: event.sourceFile,
          lineNumber: event.lineNumber,
        });
      });
    });

    // 1. Open /chat and verify H5 CSP response header on real SPA boot
    const bootResp = await page.goto(`${baseUrl}/chat`, { waitUntil: "networkidle" });
    assert.ok(bootResp && bootResp.ok(), `Expected /chat HTTP 200, got ${bootResp?.status()}`);
    const cspHeader = bootResp.headers()["content-security-policy"] || "";
    assert.ok(cspHeader.includes("default-src 'self'"), `Missing strict CSP header: ${cspHeader}`);
    assert.ok(
      cspHeader.includes("script-src 'self' 'wasm-unsafe-eval' 'sha256-"),
      `Expected SHA-256 hashed script-src in CSP: ${cspHeader}`,
    );
    assert.ok(
      !cspHeader.includes("script-src 'self' 'unsafe-inline'") && !cspHeader.includes("'unsafe-eval'"),
      `CSP must never allow unsafe-inline scripts or unsafe-eval: ${cspHeader}`,
    );
    assert.equal(bootResp.headers()["x-content-type-options"], "nosniff");
    assert.equal(bootResp.headers()["x-frame-options"], "DENY");

    // 2. Locate real composer textarea & attach passive read-only streaming observer
    const composer = page.locator("textarea.ia-composer-input");
    await composer.waitFor({ state: "visible", timeout: 15_000 });

    await page.evaluate(() => {
      window.__e2eStreamSnapshots = [];
      let lastObserved = "";
      const record = () => {
        const prose = document.querySelector(".ia-chat-assistant .ia-chat-prose");
        const text = (prose?.textContent || "").trim();
        const isLiveTimeline = Boolean(
          document.querySelector('[data-testid="process-timeline-live"]'),
        );
        if (text && text !== lastObserved) {
          lastObserved = text;
          window.__e2eStreamSnapshots.push({
            len: text.length,
            text,
            isLiveTimeline,
            at: performance.now(),
          });
        }
      };
      const obs = new MutationObserver(record);
      obs.observe(document.body, { childList: true, subtree: true, characterData: true });
      window.__e2eStreamObserver = obs;
    });

    // 2b. Verify real-browser Ctrl+Enter inserts newline at caret/selection without sending
    await composer.click();
    await page.keyboard.type("line1line2");
    const singleLineHeight = await composer.evaluate((el) => el.getBoundingClientRect().height);
    for (let i = 0; i < 5; i += 1) {
      await page.keyboard.press("ArrowLeft");
    }
    await page.keyboard.press("Control+Enter");
    const afterCtrlMid = await composer.evaluate((el) => ({
      value: el.value,
      selectionStart: el.selectionStart,
      selectionEnd: el.selectionEnd,
      height: el.getBoundingClientRect().height,
      sentCount: document.querySelectorAll(".ia-chat-user").length,
    }));
    assert.equal(afterCtrlMid.value, "line1\nline2", "Ctrl+Enter must insert newline at caret");
    assert.equal(afterCtrlMid.selectionStart, 6, "Caret must sit right after inserted newline");
    assert.equal(afterCtrlMid.selectionEnd, 6);
    assert.ok(afterCtrlMid.height > singleLineHeight, "Composer height should expand after Ctrl+Enter newline");
    assert.equal(afterCtrlMid.sentCount, 0, "Ctrl+Enter must not submit message");

    // Select "line2" and press Ctrl+Enter to replace selection with newline, then Shift+Enter still works
    for (let i = 0; i < 5; i += 1) {
      await page.keyboard.press("Shift+ArrowRight");
    }
    await page.keyboard.press("Control+Enter");
    await page.keyboard.press("Shift+Enter");
    const afterSelAndShift = await composer.evaluate((el) => ({
      value: el.value,
      selectionStart: el.selectionStart,
      sentCount: document.querySelectorAll(".ia-chat-user").length,
    }));
    assert.equal(afterSelAndShift.value, "line1\n\n\n", "Ctrl+Enter selection replacement + Shift+Enter newline");
    assert.equal(afterSelAndShift.selectionStart, 8);
    assert.equal(afterSelAndShift.sentCount, 0);

    // 3. Drive real user input + Send click
    await composer.fill(USER_PROMPT);
    const sendBtn = page.locator('button.ia-chat-send[type="submit"]');
    await sendBtn.waitFor({ state: "visible", timeout: 5_000 });
    await sendBtn.click();

    // 4. Verify live streaming ProcessTimeline & tool-call status appear during generation
    const liveTimeline = page.locator('[data-testid="process-timeline-live"]');
    await liveTimeline.waitFor({ state: "visible", timeout: 10_000 });
    const liveTool = liveTimeline.locator(
      '[data-testid="process-timeline-tool"][data-tool-name="search_knowledge"]',
    );
    await liveTool.waitFor({ state: "visible", timeout: 10_000 });

    // 5. Verify live progressive SSE rendering BEFORE completion
    await page.waitForFunction(
      (marker1) => {
        const prose = document.querySelector(".ia-chat-assistant .ia-chat-prose");
        return Boolean(prose && (prose.textContent || "").includes(marker1));
      },
      STREAM_MARKER_1,
      { timeout: 10_000 },
    );

    const intermediateSnapshot = await page.evaluate(() => {
      const prose = document.querySelector(".ia-chat-assistant .ia-chat-prose");
      return {
        text: (prose?.textContent || "").trim(),
        liveTimelineVisible: Boolean(
          document.querySelector('[data-testid="process-timeline-live"]'),
        ),
        completedBadgePresent: Boolean(
          document.querySelector('.ia-chat-assistant [data-status="completed"]'),
        ),
      };
    });

    // 6. Wait for final completed assistant state
    await page.waitForSelector('.ia-chat-assistant [data-status="completed"]', {
      timeout: 15_000,
    });
    await page.waitForFunction(
      (finalMarker) => {
        const prose = document.querySelector(".ia-chat-assistant .ia-chat-prose");
        return Boolean(prose && (prose.textContent || "").includes(finalMarker));
      },
      STREAM_MARKER_FINAL,
      { timeout: 10_000 },
    );

    const streamSnapshots = await page.evaluate(() => {
      window.__e2eStreamObserver?.disconnect?.();
      return window.__e2eStreamSnapshots || [];
    });

    const sawPartialBeforeFinal =
      (intermediateSnapshot.text.includes(STREAM_MARKER_1) &&
        !intermediateSnapshot.text.includes(STREAM_MARKER_FINAL)) ||
      streamSnapshots.some(
        (snap) => snap.text.includes(STREAM_MARKER_1) && !snap.text.includes(STREAM_MARKER_FINAL),
      );
    assert.ok(
      sawPartialBeforeFinal,
      `Expected progressive SSE rendering (chunk 1 visible before final chunk). Intermediate=${JSON.stringify(intermediateSnapshot)}, snapshots=${JSON.stringify(streamSnapshots)}`,
    );

    // 7. Verify settled Antigravity compact rail shows completed tool-call status and opens Observation drawer
    const settledTimeline = page.locator('[data-testid="process-timeline"]');
    await settledTimeline.waitFor({ state: "visible", timeout: 5_000 });
    const settledToggle = settledTimeline.locator('[data-testid="process-timeline-toggle"]');
    if ((await settledToggle.count()) > 0) {
      await settledToggle.click();
    }
    const settledTool = settledTimeline.locator(
      '[data-testid="process-timeline-tool"][data-tool-name="search_knowledge"][data-tool-status="done"]',
    );
    await settledTool.waitFor({ state: "visible", timeout: 5_000 });
    await settledTool.locator("button").first().click();
    await settledTool.locator('[data-testid="process-timeline-observation"]').waitFor({ state: "visible", timeout: 5_000 });

    // 8. Verify real HITL Tool Proposal card (PolicyDecisionCard) visibly renders
    const hitlCard = page.locator('section[data-policy-card-kind="diff_approve"]');
    await hitlCard.waitFor({ state: "visible", timeout: 5_000 });
    const hitlText = await hitlCard.textContent();
    assert.ok(hitlText?.includes(HITL_PROPOSAL_TITLE), `HITL card title missing: ${hitlText}`);
    assert.ok(hitlText?.includes(HITL_PROPOSAL_PATH), `HITL card diff path missing: ${hitlText}`);
    await hitlCard.locator(".cp-hitl-btn--approve").waitFor({ state: "visible", timeout: 5_000 });
    await hitlCard.locator(".cp-hitl-btn--reject").waitFor({ state: "visible", timeout: 5_000 });

    // 9. Verify in-chat XSS safety (0 scripts executed or mounted inside assistant reply)
    const chatXssCheck = await page.evaluate(() => ({
      chatXssGlobal: window.__chatXss ?? null,
      scriptNodes: document.querySelectorAll(".ia-chat-assistant script").length,
      imgOnerrorNodes: document.querySelectorAll(".ia-chat-assistant img[onerror]").length,
    }));
    assert.equal(chatXssCheck.chatXssGlobal, null, "Injected chat script must never execute");
    assert.equal(chatXssCheck.scriptNodes, 0, "Assistant prose must contain 0 <script> elements");
    assert.equal(
      chatXssCheck.imgOnerrorNodes,
      0,
      "Assistant prose must contain 0 <img onerror> elements",
    );

    // 10. Reload page and verify persisted user prompt, full assistant reply, timeline & HITL card restore cleanly
    assert.match(page.url(), /\/chat\/\d+$/, `Expected URL to navigate to /chat/:id, got ${page.url()}`);
    await page.reload({ waitUntil: "networkidle" });

    await page.locator(".ia-chat-user").waitFor({ state: "visible", timeout: 10_000 });
    const restoredUserText = (await page.locator(".ia-chat-user").textContent()) || "";
    assert.ok(restoredUserText.includes(USER_PROMPT), `Restored user prompt missing: ${restoredUserText}`);

    await page.locator(".ia-chat-assistant .ia-chat-prose").waitFor({ state: "visible", timeout: 10_000 });
    const restoredAssistantText =
      (await page.locator(".ia-chat-assistant .ia-chat-prose").textContent()) || "";
    assert.ok(restoredAssistantText.includes(STREAM_MARKER_1), "Restored reply missing chunk 1");
    assert.ok(restoredAssistantText.includes(STREAM_MARKER_2), "Restored reply missing chunk 2");
    assert.ok(restoredAssistantText.includes(STREAM_MARKER_FINAL), "Restored reply missing final chunk");

    await page.locator('[data-testid="process-timeline"]').waitFor({ state: "visible", timeout: 5_000 });
    const restoredHitlCard = page.locator('section[data-policy-card-kind="diff_approve"]');
    await restoredHitlCard.waitFor({ state: "visible", timeout: 5_000 });
    assert.ok(
      ((await restoredHitlCard.textContent()) || "").includes(HITL_PROPOSAL_TITLE),
      "Restored HITL proposal card missing after reload",
    );

    // 10a. Click Approve on the restored HITL card and verify PENDING_APPROVAL -> EXECUTED transition
    const approveBtn = restoredHitlCard.locator(".cp-hitl-btn--approve");
    await approveBtn.waitFor({ state: "visible", timeout: 5_000 });
    await approveBtn.click();
    await approveBtn.waitFor({ state: "detached", timeout: 5_000 });
    const approvedCardText = (await restoredHitlCard.textContent()) || "";
    assert.ok(
      /已执行|已批准|已应用|executed|approved|applied/i.test(approvedCardText),
      `Expected HITL card to reflect executed/approved status after click, got: ${approvedCardText}`,
    );

    // 10b. Strictly zero CSP violations, console errors, page errors, or HTTP errors across /chat + SSE + HITL + reload
    const chatCspViolations = await page.evaluate(() => window.__e2eCspViolations || []);
    assert.deepEqual(
      chatCspViolations,
      [],
      `Expected 0 CSP violations across /chat + SSE + HITL + reload, got: ${JSON.stringify(chatCspViolations)}`,
    );
    assert.deepEqual(
      consoleErrors,
      [],
      `Expected 0 console.error messages across /chat + SSE + HITL + reload, got: ${JSON.stringify(consoleErrors)}`,
    );
    assert.deepEqual(
      pageErrors,
      [],
      `Expected 0 pageerror events across /chat + SSE + HITL + reload, got: ${JSON.stringify(pageErrors)}`,
    );
    assert.deepEqual(
      httpErrors,
      [],
      `Expected 0 HTTP >= 400 responses across /chat + SSE + HITL + reload, got: ${JSON.stringify(httpErrors)}`,
    );

    // 11. Verify bundled DOMPurify XSS sanitization in-browser via real question bank Reference view
    await page.goto(`${baseUrl}/library/questions`, { waitUntil: "networkidle" });
    const refButton = page.getByRole("button", { name: "参考讲解" }).first();
    await refButton.waitFor({ state: "visible", timeout: 10_000 });
    await refButton.click();

    const refProse = page.locator(".ial-prose");
    await refProse.waitFor({ state: "visible", timeout: 10_000 });
    await page.waitForFunction(() => {
      const el = document.querySelector(".ial-prose");
      return Boolean(el && (el.textContent || "").includes("DOMPurify 清洗后的安全参考解析"));
    });

    const domPurifyCheck = await page.evaluate(() => {
      const prose = document.querySelector(".ial-prose");
      return {
        reviewXssGlobal: window.__reviewXss ?? null,
        hasAllowedClass: Boolean(prose?.querySelector(".ans-tldr")),
        hasDisallowedClass: Boolean(prose?.querySelector(".evil-injected")),
        scriptCount: prose?.querySelectorAll("script").length ?? -1,
        imgCount: prose?.querySelectorAll("img").length ?? -1,
        svgCount: prose?.querySelectorAll("svg").length ?? -1,
        jsHrefCount: prose?.querySelectorAll('a[href^="javascript:"]').length ?? -1,
        detailsOpenCount: prose?.querySelectorAll("details[open]").length ?? -1,
      };
    });
    assert.equal(domPurifyCheck.reviewXssGlobal, null, "DOMPurify must prevent review HTML XSS execution");
    assert.equal(domPurifyCheck.hasAllowedClass, true, "Allowed class .ans-tldr must be preserved");
    assert.equal(domPurifyCheck.hasDisallowedClass, false, "Disallowed class .evil-injected must be stripped");
    assert.equal(domPurifyCheck.scriptCount, 0, "<script> must be stripped by DOMPurify");
    assert.equal(domPurifyCheck.imgCount, 0, "<img> must be stripped by DOMPurify");
    assert.equal(domPurifyCheck.svgCount, 0, "<svg> must be stripped by DOMPurify");
    assert.equal(domPurifyCheck.jsHrefCount, 0, "javascript: href must be stripped by DOMPurify");
    assert.equal(domPurifyCheck.detailsOpenCount, 1, "<details> must receive open attribute");

    // 12. Zero runtime errors, zero console errors, zero HTTP >= 400, zero unexpected CSP violations
    // Note: During Step 11's intentional `<img onerror=...><svg onload=...>` XSS probe, Chromium's CSP
    // engine also logs `script-src-attr` defense-in-depth blocks when DOMPurify parses the dirty attributes.
    const postProbeCspViolations = await page.evaluate(() => window.__e2eCspViolations || []);
    const unexpectedCspViolations = postProbeCspViolations.filter(
      (v) => v.effectiveDirective !== "script-src-attr",
    );
    assert.deepEqual(
      unexpectedCspViolations,
      [],
      `Expected 0 non-script-src-attr CSP violations, got: ${JSON.stringify(unexpectedCspViolations)}`,
    );
    assert.deepEqual(pageErrors, [], `Expected 0 pageerror events, got: ${JSON.stringify(pageErrors)}`);
    const unexpectedConsoleErrors = consoleErrors.filter(
      (msg) => !msg.startsWith("Executing inline event handler violates the following Content Security Policy directive"),
    );
    assert.deepEqual(
      unexpectedConsoleErrors,
      [],
      `Expected 0 unexpected console.error messages, got: ${JSON.stringify(unexpectedConsoleErrors)}`,
    );
    assert.deepEqual(
      httpErrors,
      [],
      `Expected 0 HTTP >= 400 responses, got: ${JSON.stringify(httpErrors)}`,
    );

    console.log(
      JSON.stringify({
        ok: true,
        gate: "I3-chat-streaming-and-H5-csp-dompurify",
        chromium: executablePath,
        streamSnapshotsObserved: streamSnapshots.length,
        hitlApproved: true,
        cspViolations: unexpectedCspViolations.length,
        pageErrors: pageErrors.length,
        consoleErrors: unexpectedConsoleErrors.length,
      }),
    );
  } finally {
    await browser?.close();
    await closeAll();
  }
}

run().catch((err) => {
  console.error("[I3 E2E FAILED]", err instanceof Error ? err.stack || err.message : err);
  process.exitCode = 1;
});
