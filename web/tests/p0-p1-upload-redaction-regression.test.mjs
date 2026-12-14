import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";

import { api } from "../src/api/client.ts";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import { PolicyDecisionCard } from "../src/interview/chat/PolicyDecisionCard.tsx";
import { ProjectImportCard } from "../src/interview/chat/ProjectImportCard.tsx";
import { Projects } from "../src/interview/library/Collections.tsx";
import { TwinProfile } from "../src/interview/settings/TwinProfile.tsx";

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

function setupDom(t, pathname = "/library/projects") {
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
  });
  const doc = {
    documentElement: { dataset: {}, style: {}, lang: "zh-CN" },
    body: { style: {}, dataset: {} },
    title: "",
    addEventListener() {},
    removeEventListener() {},
    querySelector: () => null,
    getElementById: () => null,
  };
  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: storage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: storage, configurable: true, writable: true });
  t.after(() => {
    for (const [k, v] of Object.entries(prev)) {
      if (v === undefined) delete globalThis[k];
      else globalThis[k] = v;
    }
  });
}

async function flush() {
  for (let i = 0; i < 6; i++) {
    await Promise.resolve();
    await new Promise((r) => setTimeout(r, 0));
  }
}

test("W1 Direct Upload: Projects sends selected file directly without any NDA redaction modal", async (t) => {
  setupDom(t, "/library/projects");
  const uploads = [];
  t.mock.method(api, "get", async (path) => {
    if (path === "/projects") return { items: [] };
    if (path === "/packs") {
      return {
        active_pack_id: "ai-engineering",
        items: [{ id: "ai-engineering", name: "AI 工程", ui_capabilities: { pptx_redaction: false, repo_scan: true } }],
      };
    }
    if (path === "/onboarding/state") return { workspace: { pack_id: "ai-engineering" } };
    return {};
  });
  t.mock.method(api, "upload", async (path, form) => {
    uploads.push({ path, form });
    return { imported: true, project: { id: 1, name: "RAG 网关" }, memories_updated: [] };
  });

  let view;
  await act(async () => {
    view = create(
      h(WorkspaceSessionProviderForTest, null, h(MemoryRouter, { initialEntries: ["/library/projects"] }, h(Projects))),
    );
    await flush();
  });

  const md = new File(["主导 RAG 网关高并发开发"], "rag_gateway.md", { type: "text/markdown" });
  await act(async () => {
    view.root.findByProps({ "data-testid": "project-ephemeral-file" }).props.onChange({ target: { files: [md] } });
    await flush();
  });

  // Direct upload executes immediately with zero modal barrier
  assert.equal(view.root.findAllByProps({ "data-testid": "privacy-redaction-modal" }).length, 0);
  assert.equal(uploads.length, 1);
  assert.equal(uploads[0].path, "/projects/scan-ephemeral-upload");
  assert.equal(uploads[0].form.has("redaction_map"), false);
  const uploadedFile = uploads[0].form.get("file");
  assert.equal(uploadedFile.name, "rag_gateway.md");
  assert.equal(await uploadedFile.text(), "主导 RAG 网关高并发开发");
  await act(async () => view.unmount());
});

test("W1 Direct Upload: TwinProfile uploads resume directly without NDA modal and reports real errors on failure", async (t) => {
  setupDom(t, "/twin");
  const uploads = [];
  let shouldFail = false;
  t.mock.method(api, "get", async (path) => {
    if (path === "/memory") {
      return { items: [], active_items: [], pending_candidates: [], auto_generated_count: 0, legacy_noise_count: 0 };
    }
    return {
      blocks: { target_focus: [], project_chips: [], combat_power: [], pinned_habits: [] },
      competency_domains: [],
      due_retests: [],
    };
  });
  t.mock.method(api, "upload", async (path, form) => {
    uploads.push({ path, form });
    if (shouldFail) throw new Error("HTTP 500 服务端不可用");
    return { imported: true, project: { id: 9, name: "个人简历" }, memories_updated: [] };
  });

  let view;
  await act(async () => {
    view = create(h(MemoryRouter, { initialEntries: ["/twin"] }, h(TwinProfile)));
    await flush();
  });

  const fileInput = view.root.findByProps({ "data-testid": "twin-direct-upload-input" });
  const resume = new File(["负责 Agent Harness 编排与评测闭环"], "resume.md", { type: "text/markdown" });
  await act(async () => {
    await fileInput.props.onChange({ target: { files: [resume] } });
    await flush();
  });

  assert.equal(view.root.findAllByProps({ "data-testid": "privacy-redaction-modal" }).length, 0);
  assert.equal(uploads.length, 1);
  assert.equal(uploads[0].path, "/projects/scan-ephemeral-upload");
  assert.equal(uploads[0].form.has("redaction_map"), false);
  assert.equal(uploads[0].form.get("file").name, "resume.md");

  // Failure path: MUST NOT fake success
  shouldFail = true;
  await act(async () => {
    await fileInput.props.onChange({ target: { files: [resume] } });
    await flush();
  });
  const txt = collectText(view.toJSON());
  assert.match(txt, /资料导入失败（未保存）/);
  await act(async () => view.unmount());
});

test("W1 Direct Upload: PolicyDecisionCard and ProjectImportCard upload directly without NDA modal", async (t) => {
  setupDom(t, "/chat");
  const uploads = [];
  t.mock.method(api, "upload", async (path, form) => {
    uploads.push({ path, form });
    return { imported: true, project: { id: 3, name: "Demo" }, projects: [{ id: 3, name: "Demo" }], memories_updated: [] };
  });

  // PolicyDecisionCard
  let view1;
  await act(async () => {
    view1 = create(
      h(
        MemoryRouter,
        null,
        h(PolicyDecisionCard, {
          card: { kind: "upload_handoff", title: "上传经历", upload_target: "ephemeral_project_upload" },
        }),
      ),
    );
    await flush();
  });
  const f1 = new File(["项目架构实践笔记"], "pdc_raw.md", { type: "text/markdown" });
  await act(async () => {
    view1.root.findByProps({ "aria-label": "选择待上传文件" }).props.onChange({ target: { files: [f1] } });
    await flush();
  });
  assert.equal(view1.root.findAllByProps({ "data-testid": "privacy-redaction-modal" }).length, 0);
  assert.equal(uploads.length, 1);
  assert.equal(uploads[0].form.get("file").name, "pdc_raw.md");
  await act(async () => view1.unmount());

  // ProjectImportCard
  let view2;
  await act(async () => {
    view2 = create(
      h(
        MemoryRouter,
        null,
        h(ProjectImportCard, { payload: { imported: false, fetch_status: "needs_manual_supplement", projects: [] } }),
      ),
    );
    await flush();
  });
  const f2 = new File(["项目经验导出文件"], "pic_raw.md", { type: "text/markdown" });
  await act(async () => {
    view2.root.findByType("input").props.onChange({ target: { files: [f2] } });
    await flush();
  });
  assert.equal(view2.root.findAllByProps({ "data-testid": "privacy-redaction-modal" }).length, 0);
  assert.equal(uploads.length, 2);
  assert.equal(uploads[1].form.get("file").name, "pic_raw.md");
  await act(async () => view2.unmount());
});
