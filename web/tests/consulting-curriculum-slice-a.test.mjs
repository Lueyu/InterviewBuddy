import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { act, create } from "react-test-renderer";

import { curriculumApi } from "../src/api/curriculum.ts";
import { AppStateProvider } from "../src/components/AppState.tsx";
import { WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import { packSkillToBuiltinSpec } from "../src/interview/chat/builtinSkills.ts";
import { CurriculumAuthorModal } from "../src/interview/library/CurriculumAuthorModal.tsx";
import { Materials } from "../src/interview/library/Collections.tsx";
import { OnboardingProvider } from "../src/interview/onboarding/OnboardingContext.tsx";

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

function setupBrowserGlobals(t) {
  const prev = {
    window: globalThis.window,
    document: globalThis.document,
    localStorage: globalThis.localStorage,
    sessionStorage: globalThis.sessionStorage,
    fetch: globalThis.fetch,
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
    location: { origin: "http://localhost:5173", pathname: "/library/materials", search: "" },
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    matchMedia: () => ({ matches: false, media: "", addEventListener() {}, removeEventListener() {} }),
    setTimeout,
    clearTimeout,
  });
  const doc = {
    documentElement: { dataset: {}, style: {}, lang: "zh-CN" },
    body: { style: {}, dataset: {} },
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

const CONSULTING_ONBOARDING = {
  onboarding: {
    version: 5,
    total_steps: 5,
    wizard_completed_at: "2026-12-30T00:00:00Z",
    wizard_skipped_at: null,
    tour_completed_at: "2026-12-30T00:00:00Z",
    tour_skipped_at: null,
    checklist_dismissed: true,
    focus_domains: [],
    should_show_wizard: false,
    should_show_tour: false,
    show_checklist: false,
    account_registered: true,
    experience_imported: false,
    device_paired: false,
    pairing_code: null,
  },
  workspace: {
    id: 2,
    slug: "mc-ws",
    name: "Consulting WS",
    pack_id: "management-consulting",
    industry_key: "management_consulting",
    show_repo_connector: false,
  },
  ui_capabilities: {
    code_ide: false,
    repo_scan: false,
    docker_sandbox: false,
    sandbox: false,
    case_exhibit: true,
    pptx_redaction: true,
    voice_asr: true,
    online_podcast: true,
  },
  pack_binding: {
    pack_id: "management-consulting",
    pack_name_zh: "管理咨询",
    pack_name_en: "Management Consulting",
    locked: true,
    can_switch: false,
    message_zh: "已绑定管理咨询",
    message_en: "Bound to Management Consulting",
  },
};

test("packSkillToBuiltinSpec exposes /case-tutor with stage & focus params and graduation-cap icon", () => {
  const spec = packSkillToBuiltinSpec({
    name: "case-tutor",
    command: "/case-tutor",
    title: "商业精讲导师",
    description: "管理咨询行业指标卡、财务估值与框架精讲",
    pack_id: "management-consulting",
  });
  assert.equal(spec.id, "case-tutor");
  assert.equal(spec.command, "/case-tutor");
  assert.equal(spec.icon, "graduation-cap");
  assert.deepEqual(
    spec.params.map((p) => p.key),
    ["stage", "focus"],
  );
  assert.deepEqual(
    spec.params[1].options.map((o) => o.value),
    ["metric_card", "valuation", "framework"],
  );
});

test("MaterialsHub unlocks 商业精讲 tab and panel for management-consulting workspaces", async (t) => {
  setupBrowserGlobals(t);
  const origListLessons = curriculumApi.listLessons;
  const origGetProgress = curriculumApi.getProgress;
  t.after(() => {
    curriculumApi.listLessons = origListLessons;
    curriculumApi.getProgress = origGetProgress;
  });

  globalThis.fetch = async (url) => {
    const raw = String(url);
    if (raw.includes("/onboarding/state")) return Response.json(CONSULTING_ONBOARDING);
    return Response.json({ items: [], counts: {} });
  };
  curriculumApi.listLessons = async () => ({ items: [], total_due_cards: 0 });
  curriculumApi.getProgress = async () => ({
    summary: { total_lessons: 0, mastered_lessons: 0, due_cards: 0, weak_cards_count: 0 },
  });

  let renderer;
  await act(async () => {
    renderer = create(
      h(
        AppStateProvider,
        null,
        h(
          MemoryRouter,
          { initialEntries: ["/library/materials?tab=curriculum"] },
          h(
            WorkspaceSessionProviderForTest,
            { value: { demoReadonly: false, authenticated: true } },
            h(
              OnboardingProvider,
              { initialState: CONSULTING_ONBOARDING },
              h(Routes, null, h(Route, { path: "/library/materials", element: h(Materials) })),
            ),
          ),
        ),
      ),
    );
    await new Promise((r) => setTimeout(r, 30));
  });

  const tabBtn = renderer.root.findByProps({ "data-testid": "materials-tab-curriculum" });
  assert.match(collectText(tabBtn), /商业精讲/);
  const panel = renderer.root.findByProps({ "data-testid": "materials-curriculum-panel" });
  assert.match(collectText(panel), /行业指标卡/);
  assert.match(collectText(panel), /财务三表/);
  assert.match(collectText(panel), /\/case-tutor/);

  await act(async () => renderer.unmount());
});

test("CurriculumAuthorModal adapts to management-consulting: hides repo/builtin runners, defaults html_explorable, and applies presets", async (t) => {
  setupBrowserGlobals(t);
  const origListRunners = curriculumApi.listAuthorRunners;
  t.after(() => {
    curriculumApi.listAuthorRunners = origListRunners;
  });
  globalThis.fetch = async (url) => {
    const raw = String(url);
    if (raw.includes("/onboarding/state")) return Response.json(CONSULTING_ONBOARDING);
    return Response.json({ items: [], counts: {} });
  };
  curriculumApi.listAuthorRunners = async () => ({
    online_wss: false,
    managed_repos: [],
    authorized_roots: [],
    runners: [
      {
        runner_id: "cloud_concept",
        runner_type: "cloud_concept",
        name: "云端商业知识库精讲引擎",
        available: true,
        requires_edge_wss: false,
        supports_modes: ["concept_cloud", "update"],
      },
      {
        runner_id: "task_pack",
        runner_type: "task_pack",
        name: "任务包导出与回贴",
        available: true,
        requires_edge_wss: false,
        supports_modes: ["create", "update", "concept_cloud"],
      },
    ],
  });

  // ReactDOM createPortal renders into document.body; stub body node for react-test-renderer via portal mock not needed if document.body is absent? Let's verify how existing modal tests mount CurriculumAuthorModal.
  // Actually createPortal checks typeof document !== "undefined" && document.body; temporarily set document.body = null to render inline in react-test-renderer.
  globalThis.document.body = null;

  let renderer;
  await act(async () => {
    renderer = create(
      h(
        AppStateProvider,
        null,
        h(
          MemoryRouter,
          null,
          h(
            WorkspaceSessionProviderForTest,
            { value: { demoReadonly: false, authenticated: true } },
            h(
              OnboardingProvider,
              { initialState: CONSULTING_ONBOARDING },
              h(CurriculumAuthorModal, {
                open: true,
                initialMode: "create",
                onClose: () => {},
              }),
            ),
          ),
        ),
      ),
    );
    await new Promise((r) => setTimeout(r, 30));
  });

  // Repo input and builtin/mcp_pull runners must be hidden and zero code/source copy leaks
  assert.equal(renderer.root.findAllByProps({ "data-testid": "author-repo-input" }).length, 0);
  assert.equal(renderer.root.findAllByProps({ "data-testid": "author-repo-select" }).length, 0);
  assert.equal(renderer.root.findAllByProps({ "data-testid": "author-runner-builtin" }).length, 0);
  assert.equal(renderer.root.findAllByProps({ "data-testid": "author-runner-mcp_pull" }).length, 0);
  assert.equal(renderer.root.findAllByProps({ "data-testid": "author-runner-cloud_concept" }).length, 1);
  const modalText = collectText(renderer.toJSON());
  assert.doesNotMatch(modalText, /真实源码|私有源码|代码仓/);

  // HTML explorable format selected by default
  const htmlTab = renderer.root.findByProps({ "data-testid": "author-format-html" });
  assert.equal(htmlTab.props["aria-selected"], true);

  // Presets present and click prefills topic & instructions
  const valuationPreset = renderer.root.findByProps({ "data-testid": "consulting-preset-valuation" });
  await act(async () => {
    valuationPreset.props.onClick();
  });
  const topicInput = renderer.root.findByProps({ "data-testid": "author-topic-input" });
  const instrInput = renderer.root.findByProps({ "data-testid": "author-instructions-input" });
  assert.match(String(topicInput.props.value), /Adjusted EBITDA/);
  assert.match(String(instrInput.props.value), /EV\/EBITDA/);

  await act(async () => renderer.unmount());
});
