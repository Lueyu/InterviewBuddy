import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";

import { api, selectWorkspace } from "../src/api/client.ts";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import { TwinProfile } from "../src/interview/settings/TwinProfile.tsx";

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

function setupDom(t, pathname = "/twin") {
  const prev = {
    window: globalThis.window,
    document: globalThis.document,
    localStorage: globalThis.localStorage,
    sessionStorage: globalThis.sessionStorage,
  };
  const store = new Map();
  const storage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
    clear: () => store.clear(),
  };
  const win = Object.assign(new EventTarget(), {
    localStorage: storage,
    sessionStorage: storage,
    innerWidth: 1440,
    innerHeight: 900,
    location: { origin: "http://localhost:5173", pathname, search: "", assign() {} },
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    matchMedia: () => ({ matches: false, media: "", addEventListener() {}, removeEventListener() {} }),
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
  });
  globalThis.window = win;
  globalThis.localStorage = storage;
  globalThis.sessionStorage = storage;
  globalThis.document = {
    documentElement: { setAttribute() {}, getAttribute: () => null },
    body: { appendChild() {}, removeChild() {} },
    addEventListener() {},
    removeEventListener() {},
  };
  t.after(() => {
    globalThis.window = prev.window;
    globalThis.document = prev.document;
    globalThis.localStorage = prev.localStorage;
    globalThis.sessionStorage = prev.sessionStorage;
  });
}

async function flush() {
  for (let i = 0; i < 6; i++) {
    await new Promise((r) => setTimeout(r, 0));
  }
}

test("TwinResumeIntake: full parse-preview -> staging diff -> commit -> Tab 3 dossier & ignition", async (t) => {
  setupDom(t, "/twin");
  selectWorkspace("personal");

  let committedResume = null;
  let committedProjects = [
    { id: 1, name: "InterviewBuddy", summary: "AI 面试工作台", stack: ["FastAPI"], source_ready: true },
  ];

  const uploads = [];
  const posts = [];

  t.mock.method(api, "get", async (path) => {
    if (path === "/twin/profile") {
      return {
        workspace_id: 1,
        pack_id: "ai-engineering",
        pack_meta: { pack_id: "ai-engineering", name_zh: "互联网技术 / AI 工程" },
        competency_domains: [],
        due_retests: [],
        resume_dossier: committedResume,
        projects: committedProjects,
        blocks: { target_focus: ["目标方向: AI Agent 应用开发工程师"], project_chips: [], combat_power: [], pinned_habits: [] },
        facts: [],
        habits: [],
      };
    }
    if (path === "/memory") return { items: [], pending_candidates: [] };
    if (path === "/packs") return { packs: [{ id: "ai-engineering", ui_capabilities: { repo_scan: true } }], active_pack_id: "ai-engineering" };
    return {};
  });

  t.mock.method(api, "upload", async (path, form) => {
    uploads.push({ path, form });
    if (path === "/twin/resume/parse-preview") {
      return {
        source_filename: "Lueyu_Resume.pdf",
        source_kind: "pdf",
        page_count: 4,
        extracted_chars: 3840,
        redacted_contacts: true,
        redacted_count: 2,
        generation_mode: "llm",
        degraded: false,
        llm_calls: 1,
        tokens_used: 1180,
        model_id: "test-model",
        raw_file_persisted: false,
        candidate: { name: "王略宇 Lueyu", current_role: "基础平台 PL", current_company: "华为", skills: ["Python", "Kubernetes"] },
        education: [{ school: "密歇根大学安娜堡分校", degree: "硕士", major: "ECE", period: "2022-2023", gpa_or_notes: "GPA 4.0" }],
        experiences: [
          { company: "华为", role: "基础平台 PL", period: "2024-至今", related_project_names: ["OceanProtect"] },
          { company: "Subaru R&D", role: "ADAS 工程师", period: "2023-2024", related_project_names: [] },
        ],
        projects: [
          { name: "InterviewBuddy", outcomes: "Recall@5 97.5%", selected: true, action: "merge", target_project_id: 1 },
          { name: "AIDR", outcomes: "14 Pod K8s · 357 E2E", selected: true, action: "create", target_project_id: null },
        ],
        honors: [{ title: "华为质量之星", year: "2025" }],
        weaknesses: ["OceanProtect 缺少节点规模与 SLA 量化指标"],
        existing_projects: [{ id: 1, name: "InterviewBuddy" }],
      };
    }
    if (path === "/bank/imports/upload") {
      return { id: 88, short_code: "IM-test" };
    }
    return {};
  });

  t.mock.method(api, "post", async (path, body) => {
    posts.push({ path, body });
    if (path === "/twin/resume/commit") {
      committedResume = {
        id: 10,
        name: "王略宇 Lueyu 个人简历",
        revision: 1,
        source_filename: "Lueyu_Resume.pdf",
        redacted_contacts: true,
        updated_at: "2026-12-31T03:00:00Z",
        candidate: body.candidate,
        education: body.education,
        experiences: body.experiences,
        projects: body.projects,
        honors: body.honors,
        weaknesses: body.weaknesses,
      };
      committedProjects = [
        { id: 1, name: "InterviewBuddy", summary: "RAG v3", outcomes: "Recall@5 97.5%", stack: ["Python"], source_ready: true, resume_linked: true },
        { id: 2, name: "AIDR", summary: "14 Pod K8s", outcomes: "357 E2E", stack: ["Kubernetes"], source_ready: false, resume_linked: true },
      ];
      return {
        committed: true,
        resume: committedResume,
        created_projects: [{ id: 2, name: "AIDR" }],
        merged_projects: [{ id: 1, name: "InterviewBuddy" }],
        total_projects_affected: 2,
        rag_sync_scheduled: true,
      };
    }
    return {};
  });

  let view;
  await act(async () => {
    view = create(h(MemoryRouter, { initialEntries: ["/twin"] }, h(TwinProfile)));
    await flush();
  });

  // 1) Open intake drawer from top-right CTA
  const importBtn = view.root.findByProps({ "data-testid": "twin-header-import-btn" });
  await act(async () => {
    importBtn.props.onClick();
    await flush();
  });
  assert.ok(view.root.findByProps({ "data-testid": "twin-intake-drawer" }));

  // 2) Select file and parse
  const fileInput = view.root.findByProps({ "data-testid": "twin-intake-file-input" });
  const pdf = new File(["%PDF-1.4 resume bytes"], "Lueyu_Resume.pdf", { type: "application/pdf" });
  await act(async () => {
    fileInput.props.onChange({ target: { files: [pdf], value: "" } });
    await flush();
  });
  const submitBtn = view.root.findByProps({ "data-testid": "twin-intake-submit-btn" });
  await act(async () => {
    await submitBtn.props.onClick();
    await flush();
  });

  assert.equal(uploads.length, 1);
  assert.equal(uploads[0].path, "/twin/resume/parse-preview");
  assert.equal(uploads[0].form.get("allow_external_model"), "true");
  assert.equal(uploads[0].form.get("redact_contact"), "true");

  // 3) Preview renders candidate, 2 projects, 2 experiences, weaknesses
  const previewEl = view.root.findByProps({ "data-testid": "twin-intake-preview" });
  const previewText = collectText(previewEl.props ? view.toJSON() : null);
  assert.match(previewText, /王略宇 Lueyu/);
  assert.match(previewText, /InterviewBuddy/);
  assert.match(previewText, /AIDR/);
  assert.match(previewText, /Subaru R&D/);

  // 4) Commit -> switches to Tab 3 with ignition receipt, resume card, and Swiss project list
  const commitBtn = view.root.findByProps({ "data-testid": "twin-intake-commit-btn" });
  await act(async () => {
    await commitBtn.props.onClick();
    await flush();
  });

  assert.equal(posts.length, 1);
  assert.equal(posts[0].path, "/twin/resume/commit");
  assert.ok(view.root.findByProps({ "data-testid": "twin-resume-ignition" }));
  assert.ok(view.root.findByProps({ "data-testid": "twin-resume-card" }));
  assert.ok(view.root.findByProps({ "data-testid": "twin-projects-swiss-list" }));

  // 5) Notes tab routes cleanly to /bank/imports/upload
  await act(async () => {
    view.root.findByProps({ "data-testid": "twin-header-import-btn" }).props.onClick();
    await flush();
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "twin-intake-mode-notes" }).props.onClick();
    await flush();
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "twin-intake-toggle-paste" }).props.onClick();
    await flush();
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "twin-intake-paste-textarea" }).props.onChange({
      target: { value: "字节跳动一面：讲一下 RAG 混合检索 RRF 权重怎么调优？" },
    });
    await flush();
  });
  await act(async () => {
    await view.root.findByProps({ "data-testid": "twin-intake-submit-btn" }).props.onClick();
    await flush();
  });
  assert.equal(uploads[1].path, "/bank/imports/upload");
  assert.ok(view.root.findByProps({ "data-testid": "twin-intake-notes-done" }));

  await act(async () => view.unmount());
});

test("TwinResumeIntake: Degraded No-LLM shows honest fallback & Demo workspace is read-only", async (t) => {
  setupDom(t, "/twin");
  selectWorkspace("personal");

  t.mock.method(api, "get", async (path) => {
    if (path === "/twin/profile") {
      return {
        workspace_id: 1,
        pack_id: "ai-engineering",
        competency_domains: [],
        due_retests: [],
        resume_dossier: null,
        projects: [],
        blocks: { target_focus: [], project_chips: [], combat_power: [], pinned_habits: [] },
        facts: [],
        habits: [],
      };
    }
    if (path === "/memory") return { items: [], pending_candidates: [] };
    if (path === "/packs") return { packs: [{ id: "ai-engineering", ui_capabilities: { repo_scan: true } }], active_pack_id: "ai-engineering" };
    return {};
  });

  t.mock.method(api, "upload", async () => ({
    source_filename: "resume.md",
    source_kind: "markdown",
    page_count: 1,
    extracted_chars: 120,
    redacted_contacts: true,
    redacted_count: 0,
    generation_mode: "degraded_no_llm",
    degraded: true,
    degraded_reason: "NO_ACTIVE_LLM_CREDENTIALS",
    llm_calls: 0,
    tokens_used: 0,
    raw_file_persisted: false,
    raw_excerpt: "离线基础文本内容示例",
    candidate: { name: "resume" },
    education: [],
    experiences: [],
    projects: [],
    honors: [],
    weaknesses: [],
    existing_projects: [],
  }));

  let view;
  await act(async () => {
    view = create(h(MemoryRouter, { initialEntries: ["/twin"] }, h(TwinProfile)));
    await flush();
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "twin-header-import-btn" }).props.onClick();
    await flush();
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "twin-intake-toggle-paste" }).props.onClick();
    await flush();
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "twin-intake-paste-textarea" }).props.onChange({
      target: { value: "这是一段超过二十字的测试简历正文，用于验证无模型降级提示。" },
    });
    await flush();
  });
  await act(async () => {
    await view.root.findByProps({ "data-testid": "twin-intake-submit-btn" }).props.onClick();
    await flush();
  });
  assert.ok(view.root.findByProps({ "data-testid": "twin-intake-degraded-alert" }));
  assert.match(collectText(view.toJSON()), /未连接可用模型/);
  assert.match(collectText(view.toJSON()), /仅保存离线简历快照/);
  await act(async () => view.unmount());

  // Connected model hitting OUTPUT_TRUNCATED must NOT falsely claim "未连接可用模型"
  t.mock.method(api, "upload", async () => ({
    source_filename: "王略宇.pdf",
    source_kind: "pdf",
    page_count: 4,
    extracted_chars: 2800,
    parser: "remote_vlm",
    redacted_contacts: true,
    redacted_count: 1,
    generation_mode: "degraded_no_llm",
    degraded: true,
    degraded_reason: "OUTPUT_TRUNCATED",
    llm_calls: 1,
    tokens_used: 0,
    model_id: "qwen4-max",
    raw_file_persisted: false,
    raw_excerpt: "王略宇 Lueyu",
    candidate: { name: "王略宇" },
    education: [],
    experiences: [],
    projects: [],
    honors: [],
    weaknesses: [],
    existing_projects: [],
  }));
  let truncView;
  await act(async () => {
    truncView = create(h(MemoryRouter, { initialEntries: ["/twin"] }, h(TwinProfile)));
    await flush();
  });
  await act(async () => {
    truncView.root.findByProps({ "data-testid": "twin-header-import-btn" }).props.onClick();
    await flush();
  });
  await act(async () => {
    truncView.root.findByProps({ "data-testid": "twin-intake-toggle-paste" }).props.onClick();
    await flush();
  });
  await act(async () => {
    truncView.root.findByProps({ "data-testid": "twin-intake-paste-textarea" }).props.onChange({
      target: { value: "这是一段超过二十字的测试简历正文，用于验证模型截断诚实报错。" },
    });
    await flush();
  });
  await act(async () => {
    await truncView.root.findByProps({ "data-testid": "twin-intake-submit-btn" }).props.onClick();
    await flush();
  });
  const truncText = collectText(truncView.toJSON());
  assert.match(truncText, /输出达到上限被截断/);
  assert.match(truncText, /qwen4-max/);
  assert.doesNotMatch(truncText, /未连接可用模型/);
  await act(async () => truncView.unmount());

  // Demo workspace read-only notice
  let demoView;
  await act(async () => {
    demoView = create(
      h(
        WorkspaceSessionProviderForTest,
        { activeWorkspace: "demo", demoReadonly: true },
        h(MemoryRouter, { initialEntries: ["/twin"] }, h(TwinProfile)),
      ),
    );
    await flush();
  });
  await act(async () => {
    demoView.root.findByProps({ "data-testid": "twin-header-import-btn" }).props.onClick();
    await flush();
  });
  assert.ok(demoView.root.findByProps({ "data-testid": "twin-intake-demo-notice" }));
  assert.equal(demoView.root.findAllByProps({ "data-testid": "twin-intake-submit-btn" }).length, 0);
  await act(async () => demoView.unmount());
});
