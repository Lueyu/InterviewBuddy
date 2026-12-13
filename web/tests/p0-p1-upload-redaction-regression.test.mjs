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

test("P0-2: Projects upload under AI-Engineering ALWAYS opens PrivacyRedactionModal and strips secret/filename/redaction_map", async (t) => {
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
    return { imported: true, project: { id: 1, name: "脱敏项目" }, memories_updated: [] };
  });

  let view;
  await act(async () => {
    view = create(
      h(WorkspaceSessionProviderForTest, null, h(MemoryRouter, { initialEntries: ["/library/projects"] }, h(Projects))),
    );
    await flush();
  });

  const md = new File(["在 SecretCorp_882 主导 RAG 网关开发"], "RAW_FNAME_881.md", { type: "text/markdown" });
  await act(async () => {
    view.root.findByProps({ "data-testid": "project-ephemeral-file" }).props.onChange({ target: { files: [md] } });
    await flush();
  });

  // Must open modal and NOT upload before confirmation
  assert.equal(uploads.length, 0);
  assert.ok(view.root.findByProps({ "data-testid": "privacy-redaction-modal" }));

  await act(async () => {
    view.root.findByProps({ "data-testid": "privacy-rule-find-0" }).props.onChange({ target: { value: "SecretCorp_882" } });
    view.root.findByProps({ "data-testid": "privacy-rule-replace-0" }).props.onChange({ target: { value: "[某公司]" } });
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "privacy-redaction-confirm" }).props.onClick();
    await flush();
  });

  assert.equal(uploads.length, 1);
  assert.equal(uploads[0].path, "/projects/scan-ephemeral-upload");
  assert.equal(uploads[0].form.has("redaction_map"), false);
  const uploadedFile = uploads[0].form.get("file");
  assert.notEqual(uploadedFile.name, "RAW_FNAME_881.md");
  const uploadedText = await uploadedFile.text();
  assert.equal(uploadedText.includes("SecretCorp_882"), false);
  assert.equal(uploadedText.includes("[某公司]"), true);
  await act(async () => view.unmount());
});

test("P0-3: TwinProfile imports redacted text to /projects/scan-ephemeral-upload without redaction_map and reports real errors on failure", async (t) => {
  setupDom(t, "/twin");
  const uploads = [];
  const posts = [];
  let shouldFail = false;
  t.mock.method(api, "get", async () => ({
    blocks: { target_focus: [], project_chips: [], combat_power: [], pinned_habits: [] },
  }));
  t.mock.method(api, "post", async (path, body) => {
    posts.push({ path, body });
    return {};
  });
  t.mock.method(api, "upload", async (path, form) => {
    uploads.push({ path, form });
    if (shouldFail) throw new Error("HTTP 500 服务端不可用");
    return { imported: true, project: { id: 9, name: "脱敏简历" }, memories_updated: [] };
  });

  let view;
  await act(async () => {
    view = create(h(MemoryRouter, { initialEntries: ["/twin"] }, h(TwinProfile)));
    await flush();
  });

  // 1. Success path: uses /projects/scan-ephemeral-upload, NEVER /twin/import-redacted, NEVER sends redaction_map_json
  await act(async () => {
    view.root.findByProps({ "data-testid": "twin-local-redact-upload-btn" }).props.onClick();
    await flush();
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "privacy-redaction-confirm" }).props.onClick();
    await flush();
  });
  assert.equal(posts.length, 0);
  assert.equal(uploads.length, 1);
  assert.equal(uploads[0].path, "/projects/scan-ephemeral-upload");
  assert.equal(uploads[0].form.has("redaction_map"), false);
  assert.equal(uploads[0].form.has("redaction_map_json"), false);

  // 2. Failure path: MUST NOT fake success
  shouldFail = true;
  await act(async () => {
    view.root.findByProps({ "data-testid": "twin-local-redact-upload-btn" }).props.onClick();
    await flush();
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "privacy-redaction-confirm" }).props.onClick();
    await flush();
  });
  const txt = collectText(view.toJSON());
  assert.match(txt, /简历导入失败（未保存）/);
  assert.doesNotMatch(txt, /0 原始敏感字离开本机/);
  await act(async () => view.unmount());
});

test("P0-2: PolicyDecisionCard and ProjectImportCard gate ephemeral uploads behind PrivacyRedactionModal", async (t) => {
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
  const f1 = new File(["含 Secret_PDC_111"], "pdc_raw.md", { type: "text/markdown" });
  await act(async () => {
    view1.root.findByProps({ "aria-label": "选择待上传文件" }).props.onChange({ target: { files: [f1] } });
    await flush();
  });
  assert.equal(uploads.length, 0);
  assert.ok(view1.root.findByProps({ "data-testid": "privacy-redaction-modal" }));
  await act(async () => {
    view1.root.findByProps({ "data-testid": "privacy-rule-find-0" }).props.onChange({ target: { value: "Secret_PDC_111" } });
    view1.root.findByProps({ "data-testid": "privacy-rule-replace-0" }).props.onChange({ target: { value: "[REDACTED]" } });
  });
  await act(async () => {
    view1.root.findByProps({ "data-testid": "privacy-redaction-confirm" }).props.onClick();
    await flush();
  });
  assert.equal(uploads.length, 1);
  assert.equal((await uploads[0].form.get("file").text()).includes("Secret_PDC_111"), false);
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
  const f2 = new File(["含 Secret_PIC_222"], "pic_raw.md", { type: "text/markdown" });
  await act(async () => {
    view2.root.findByType("input").props.onChange({ target: { files: [f2] } });
    await flush();
  });
  assert.equal(uploads.length, 1);
  assert.ok(view2.root.findByProps({ "data-testid": "privacy-redaction-modal" }));
  await act(async () => {
    view2.root.findByProps({ "data-testid": "privacy-rule-find-0" }).props.onChange({ target: { value: "Secret_PIC_222" } });
    view2.root.findByProps({ "data-testid": "privacy-rule-replace-0" }).props.onChange({ target: { value: "[REDACTED]" } });
  });
  await act(async () => {
    view2.root.findByProps({ "data-testid": "privacy-redaction-confirm" }).props.onClick();
    await flush();
  });
  assert.equal(uploads.length, 2);
  assert.equal((await uploads[1].form.get("file").text()).includes("Secret_PIC_222"), false);
  await act(async () => view2.unmount());
});
