import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter } from "react-router-dom";
import { api } from "../src/api/client.ts";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import { ProjectImportCard } from "../src/interview/chat/ProjectImportCard.tsx";
import { Projects } from "../src/interview/library/Collections.tsx";

function setupEnv(t) {
  const prev = { window: globalThis.window, localStorage: globalThis.localStorage };
  const store = new Map();
  const storage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
    clear: () => store.clear(),
  };
  globalThis.localStorage = storage;
  globalThis.window = Object.assign(new EventTarget(), {
    localStorage: storage,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
  });
  t.after(() => {
    globalThis.window = prev.window;
    globalThis.localStorage = prev.localStorage;
  });
}

function collectText(node) {
  if (!node) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (node.children) return node.children.map(collectText).join(" ");
  return "";
}

async function flush() {
  for (let i = 0; i < 4; i++) {
    await Promise.resolve();
    await new Promise((r) => setTimeout(r, 0));
  }
}

test("Projects auto-switches to pasted-text mode with guidance when LinkedIn URL hits auth-wall and imports multi-project text", async (t) => {
  setupEnv(t);
  const calls = { post: [] };
  let rejectFirstSave = true;
  t.mock.method(api, "get", async (path) => {
    if (path === "/projects") return { items: [] };
    return {};
  });
  t.mock.method(api, "post", async (path, body) => {
    calls.post.push([path, body]);
    if (path === "/projects/scan-url") {
      return {
        imported: false,
        project: null,
        projects: [],
        dossier: { provider: "linkedin", platform_label: "LinkedIn" },
        fetch_status: "anti_bot_blocked",
        fetch_warning: "LinkedIn 返回 HTTP 999（反爬/登录拦截），无法直接联网抓取正文。",
        platform_guidance: "请在 LinkedIn 点击「保存为 PDF」上传或直接粘贴文本。",
        fallback_actions: ["paste_text", "upload_resume"],
      };
    }
    if (path === "/projects/import-text") {
      if (rejectFirstSave) { rejectFirstSave = false; return { imported: false, projects: [] }; }
      return {
        imported: true,
        project: { id: 41, name: "智能客服 Agent 平台" },
        projects: [
          { id: 41, name: "智能客服 Agent 平台" },
          { id: 42, name: "实时风控特征网关" },
        ],
        memories_updated: [{ id: 1 }, { id: 2 }],
      };
    }
    return {};
  });

  let view;
  await act(async () => {
    view = create(
      h(
        WorkspaceSessionProviderForTest,
        null,
        h(MemoryRouter, { initialEntries: ["/library/projects"] }, h(Projects)),
      ),
    );
    await flush();
  });

  const urlInput = view.root.findByProps({ "data-testid": "project-url-input" });
  await act(async () => {
    urlInput.props.onChange({ target: { value: "https://www.linkedin.com/in/lueyu-ai/" } });
  });
  await act(async () => {
    view.root.findByType("form").props.onSubmit({ preventDefault() {} });
    await flush();
  });

  const warning = view.root.findByProps({ "data-testid": "project-scan-warning" });
  assert.match(collectText(warning.toJSON ? warning.toJSON() : warning), /HTTP 999/);

  // Auto-switched to paste tab with LinkedIn pre-selected
  const platformSelect = view.root.findByProps({ "data-testid": "project-paste-platform" });
  assert.equal(platformSelect.props.value, "linkedin");

  const pasteArea = view.root.findByProps({ "data-testid": "project-paste-textarea" });
  await act(async () => {
    pasteArea.props.onChange({
      target: {
        value: "1. 智能客服 Agent 平台：负责 FastAPI + RAG 混合检索与工具调用网关。\n2. 实时风控特征网关：基于 Go + Redis 实现毫秒级限流。",
      },
    });
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "project-paste-submit" }).props.onClick();
    await flush();
  });

  assert.equal(calls.post[1][0], "/projects/import-text");
  assert.equal(calls.post[1][1].source_platform, "linkedin");
  assert.equal(calls.post[1][1].split_multiple, true);
  assert.equal(calls.post[1][1].allow_external_model, false);
  assert.ok(view.root.findByProps({ "data-testid": "project-paste-textarea" }).props.value.length > 20, "Failed saves retain the original local draft");
  assert.match(collectText(view.toJSON()), /未收到已保存项目的回执/);
  await act(async () => { view.root.findByProps({ "data-testid": "project-paste-submit" }).props.onClick(); await flush(); });
  assert.equal(calls.post[2][1].allow_external_model, false);
  assert.equal(view.root.findByProps({ "data-testid": "project-paste-textarea" }).props.value, "");


  await act(async () => {
    view.unmount();
  });
});

test("ProjectImportCard triggers 9-stage deep scan for GitHub imports and supports inline paste fallback for Boss直聘 auth-wall", async (t) => {
  setupEnv(t);
  const calls = [];
  t.mock.method(api, "get", async (path) => {
    assert.equal(path, "/runtime/capabilities");
    return { topology: "self_hosted" };
  });
  let rejectFirstSave = true;
  t.mock.method(api, "post", async (path, body) => {
    calls.push([path, body]);
    if (path.endsWith("/ai-scan")) return calls.length === 1 ? {} : { id: 88, project_id: 12, status: "QUEUED" };
    if (path === "/projects/import-text") {
      if (rejectFirstSave) { rejectFirstSave = false; return { imported: false, projects: [] }; }
      return {
        imported: true,
        projects: [{ id: 55, name: "电商推荐检索平台", meta: { stack: ["Python", "Redis"], description: "混合召回架构" } }],
        memories_updated: [{ id: 9 }],
      };
    }
    return {};
  });

  // 1. Imported GitHub repo with deep-scan consent CTA
  let ghView;
  await act(async () => {
    ghView = create(
      h(
        MemoryRouter,
        null,
        h(ProjectImportCard, {
          payload: {
            imported: true,
            fetch_status: "live",
            source_platform: "github",
            platform_label: "GitHub",
            consent_required: true,
            memories_count: 3,
            projects: [
              {
                id: 12,
                name: "lueyu.github.io",
                provider: "github",
                platform_label: "GitHub",
                stack: ["TypeScript", "React"],
                summary: "Pixel-style personal homepage with browser Agent",
                can_deep_scan: true,
              },
            ],
          },
        }),
      ),
    );
  });
  await act(async () => {
    ghView.root.findByProps({ "data-testid": "chat-import-deep-scan-12" }).props.onClick();
    await flush();
  });
  assert.deepEqual(calls[0], ["/projects/12/ai-scan", { acknowledge_source_transfer: true, mode: "full" }]);
  assert.match(collectText(ghView.toJSON()), /未收到深度扫描任务回执/);
  await act(async () => {
    ghView.root.findByProps({ "data-testid": "chat-import-deep-scan-12" }).props.onClick();
    await flush();
  });
  assert.match(collectText(ghView.toJSON()), /已授权并排队/);
  await act(async () => {
    ghView.unmount();
  });

  // 2. Boss直聘 auth-wall fallback card inside chat
  let zpView;
  await act(async () => {
    zpView = create(
      h(
        MemoryRouter,
        null,
        h(ProjectImportCard, {
          payload: {
            imported: false,
            fetch_status: "anti_bot_blocked",
            source_platform: "zhipin",
            platform_label: "Boss直聘",
            fetch_warning: "Boss直聘页面触发了安全验证",
            platform_guidance: "请直接粘贴项目经历文本或上传导出 PDF 简历。",
            projects: [],
          },
        }),
      ),
    );
  });
  await act(async () => {
    zpView.root.findByProps({ "data-testid": "chat-import-fallback-textarea" }).props.onChange({
      target: { value: "负责电商推荐检索平台，采用 Python + Redis + pgvector 构建多路召回引擎，P95 延迟降低 40%。" },
    });
  });
  await act(async () => {
    zpView.root.findByProps({ "data-testid": "chat-import-fallback-submit" }).props.onClick();
    await flush();
  });
  assert.equal(calls[2][0], "/projects/import-text");
  assert.equal(calls[2][1].source_platform, "zhipin");
  assert.equal(calls[2][1].allow_external_model, false);
  assert.ok(zpView.root.findByProps({ "data-testid": "chat-import-fallback-textarea" }).props.value.length > 20);
  assert.match(collectText(zpView.toJSON()), /未收到已保存项目的回执/);
  await act(async () => { zpView.root.findByProps({ "data-testid": "chat-import-fallback-submit" }).props.onClick(); await flush(); });
  assert.equal(calls[3][1].allow_external_model, false);

  assert.match(collectText(zpView.toJSON()), /电商推荐检索平台/);
  await act(async () => {
    zpView.unmount();
  });
});

test("Project actions follow server permissions even for known Git hosts and historical reports", async (t) => {
  setupEnv(t);
  const card = {
    name: "qa-project", kind: "github", repo_url: "https://github.com/fixture/repo",
    description: "Fast local scan of qa-project at abcdef123456 (4 files, 5 symbols).",
  };
  const summaryOnly = {
    user_status: "云端仅使用已授权的项目摘要", allowed_actions: ["remove"],
    consent_required: false,
  };
  t.mock.method(api, "get", async (path) => path === "/projects" ? { items: [
    { ...card, id: 1, autopilot: summaryOnly },
    { ...card, id: 2, autopilot: { ...summaryOnly, latest_valid_report: { id: 5 } } },
    { ...card, id: 3, autopilot: { ...summaryOnly, consent_required: true, allowed_actions: ["ai_scan"] } },
    { ...card, id: 4, autopilot: { ...summaryOnly, latest_run: { status: "BLOCKED", error: { code: "CONSENT_REQUIRED" } } } },
  ] } : {});
  let view;
  await act(async () => {
    view = create(h(WorkspaceSessionProviderForTest, null,
      h(MemoryRouter, { initialEntries: ["/library/projects"] }, h(Projects))));
    await flush();
  });
  const count = (name) => view.root.findAllByProps({ "data-testid": name }).length;
  assert.equal(count("project-deep-report-1"), 0);
  assert.equal(count("project-deep-report-2"), 1);
  assert.equal(count("project-consent-deep-scan-3"), 1);
  assert.equal(count("project-consent-deep-scan-4"), 0);
  assert.doesNotMatch(collectText(view.toJSON()), /Fast local scan|abcdef123456/);
  assert.match(collectText(view.toJSON()), /4 个文件/);
  await act(async () => { view.unmount(); });
});

test("A stale chat deep scan control cannot enqueue in cloud or with unknown capabilities", async (t) => {
  const { startProjectScan } = await import("../src/interview/kit/safeMaterialUpload.ts");
  let calls = 0;
  let fail = false;
  t.mock.method(api, "post", async () => { calls++; });
  t.mock.method(api, "get", async () => {
    if (fail) throw new Error("offline");
    return { topology: "cloud" };
  });
  await assert.rejects(startProjectScan(1), /自托管/);
  fail = true;
  await assert.rejects(startProjectScan(1), /自托管/);
  assert.equal(calls, 0);
});
