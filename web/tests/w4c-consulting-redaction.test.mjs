import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { createMemoryRouter, MemoryRouter, RouterProvider } from "react-router-dom";
import { act, create } from "react-test-renderer";

import { api } from "../src/api/client.ts";
import { knowledgeApi } from "../src/api/knowledge.ts";
import { AppStateProvider } from "../src/components/AppState.tsx";
import InterviewShell from "../src/interview/InterviewShell.tsx";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import { WorkspaceSessionContext, WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import { AddContextPopover } from "../src/interview/chat/AddContextPopover.tsx";
import { Projects } from "../src/interview/library/Collections.tsx";
import { OnboardingProvider } from "../src/interview/onboarding/OnboardingContext.tsx";
import { OnboardingWizard } from "../src/interview/onboarding/OnboardingWizard.tsx";

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

function createMemoryStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    clear: () => map.clear(),
  };
}

function setupEnv(t, pathname = "/onboarding") {
  const prev = {
    window: globalThis.window,
    document: globalThis.document,
    localStorage: globalThis.localStorage,
    sessionStorage: globalThis.sessionStorage,
    fetch: globalThis.fetch,
  };
  const localStorage = createMemoryStorage();
  const sessionStorage = createMemoryStorage();
  const win = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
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
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });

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

const CONSULTING_PACK_PAYLOAD = {
  active_pack_id: "management-consulting",
  items: [
    {
      id: "ai-engineering",
      name: "AI 工程与系统研发",
      industry_key: "tech_ai",
      default_practical_format: "code",
      is_default: true,
      tracks: [
        { id: "ai_agent", name: "AI Agent 应用开发工程师" },
        { id: "backend_distributed", name: "后端 / 分布式系统工程师" },
        { id: "fullstack", name: "全栈 / 前端研发工程师" },
      ],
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
    },
    {
      id: "management-consulting",
      name: "管理咨询与战略商分",
      industry_key: "management_consulting",
      default_practical_format: "case_proposal",
      is_default: false,
      tracks: [
        { id: "consulting_upgrade", name: "管理咨询（MBB / 精品战略咨询）" },
        { id: "tech_strategy_ba", name: "大厂战略 / 商业分析（Strategy & BA）" },
      ],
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
    },
  ],
};

for (const variant of ["historical", "engineering"]) {
  const historical = variant === "historical";
  test(`${historical ? "Historical consulting" : "Active AI engineering"} onboarding uploads directly without NDA modal and preserves the device contract`, async (t) => {
    setupEnv(t, "/onboarding");
    const patchActions = [];
    const uploadCalls = [];
    let receiptValid = true;

    const onboardingState = {
      version: 5,
      total_steps: 5,
      wizard_completed_at: null,
      wizard_skipped_at: null,
      tour_completed_at: null,
      tour_skipped_at: null,
      checklist_dismissed: false,
      focus_domains: [],
      should_show_wizard: true,
      should_show_tour: false,
      show_checklist: false,
      account_registered: true,
      experience_imported: false,
      device_paired: false,
      pairing_code: null,
    };
    let workspaceState = {
      id: 77,
      slug: "ws-mc",
      name: "Consulting Workspace",
      industry_key: historical ? "management_consulting" : "tech_ai",
      pack_id: historical ? "management-consulting" : "ai-engineering",
      default_practical_format: historical ? "case_proposal" : "code",
      show_repo_connector: !historical,
      target_role: "AI Agent 应用开发工程师",
      target_level: "senior_3_5",
      is_demo: false,
      has_existing_profile: false,
    };

    globalThis.fetch = async (url, init = {}) => {
      const raw = String(url);
      const method = (init.method || "GET").toUpperCase();
      if (raw.includes("/packs")) {
        return Response.json(CONSULTING_PACK_PAYLOAD);
      }
      if (raw.includes("/onboarding/state") && method === "GET") {
        return Response.json({
          onboarding: onboardingState,
          workspace: workspaceState,
          llm: { configured: false, source: "none", provider: null, base_url: null, model: null, preset_id: "deepseek", presets: [] },
          checklist: { role_configured: false, model_ready: false, first_practice_done: false, material_or_competency_checked: false, completed_count: 0, total_count: 4 },
        });
      }
      if (raw.includes("/onboarding/state") && method === "PATCH") {
        const body = JSON.parse(String(init.body || "{}"));
        patchActions.push(body);
        if (body.action === "save_profile") {
          workspaceState = {
            ...workspaceState,
            industry_key: body.industry_key,
            pack_id: body.industry_key === "management_consulting" ? "management-consulting" : "ai-engineering",
            show_repo_connector: body.industry_key !== "management_consulting",
            target_role: body.target_role || workspaceState.target_role,
          };
        }
        return Response.json({
          onboarding: onboardingState,
          workspace: workspaceState,
          llm: { configured: false, source: "none", provider: null, base_url: null, model: null, preset_id: "deepseek", presets: [] },
          checklist: { role_configured: true, model_ready: false, first_practice_done: false, material_or_competency_checked: false, completed_count: 1, total_count: 4 },
        });
      }
      if (raw.includes("/projects/scan-ephemeral-upload") && method === "POST") {
        uploadCalls.push(init.body);
        return Response.json({ imported: receiptValid, project: { id: 9, name: "项目经历" }, raw_file_persisted: false });
      }
      return Response.json({});
    };

    const router = createMemoryRouter(
      [
        {
          path: "/onboarding",
          element: h(
            AppStateProvider,
            null,
            h(
              WorkspaceSessionContext.Provider,
              {
                value: {
                  canSignOut: true,
                  signOut() {},
                  account: { id: 1, username: "consultant", display_name: "Consultant", is_owner: false, workspace_id: 77, workspace_slug: "ws-mc", workspace_name: "MC", has_password: true },
                  isOwner: false,
                  accountTier: "standard",
                  isDeveloper: false,
                  authMethod: "password",
                  identities: [],
                  activeWorkspace: "ws-mc",
                  sessionNamespaceKey: "ws-mc",
                  switchWorkspace() {},
                  refreshSession: async () => {},
                },
              },
              h(OnboardingProvider, null, h(OnboardingWizard)),
            ),
          ),
        },
        { path: "/exam", element: h("div", { "data-testid": "exam-dest" }, "EXAM_DEST") },
      ],
      { initialEntries: ["/onboarding"] },
    );

    let renderer;
    await act(async () => {
      renderer = create(h(RouterProvider, { router }));
      await flush();
    });

    // Step 1 -> 2 -> 3 -> 4
    await act(async () => {
      renderer.root.findAllByProps({ className: "cp-ob-cta-btn" })[0].props.onClick();
      await flush();
    });
    assert.match(collectText(renderer.toJSON()), historical ? /\/ 4/ : /\/ 5/);
    await act(async () => {
      await renderer.root.findAllByProps({ className: "cp-ob-cta-btn" })[0].props.onClick();
      await flush();
    });
    await act(async () => {
      renderer.root.findAllByProps({ className: "cp-ob-cta-btn" })[0].props.onClick();
      await flush();
    });

    // Direct upload .md without any PrivacyRedactionModal
    const textFile = new File(["RAG project architecture notes"], "project_notes.md", { type: "text/markdown" });
    const input = renderer.root.findByProps({ "data-testid": "cp-ob-file-input" });
    await act(async () => {
      await input.props.onChange({ target: { files: [textFile] } });
      await flush();
    });
    assert.equal(renderer.root.findAllByProps({ "data-testid": "privacy-redaction-modal" }).length, 0);
    assert.equal(uploadCalls.length, 1);
    assert.equal(uploadCalls[0].get("file").name, "project_notes.md");
    assert.equal(uploadCalls[0].has("redaction_map"), false);
    assert.equal(patchActions.some((p) => p.action === "mark_experience_imported"), true);

    // Direct upload .pptx without modal
    const fakePptx = new File(["pptx-binary"], "case_deck.pptx", {
      type: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    });
    await act(async () => {
      await input.props.onChange({ target: { files: [fakePptx], value: "" } });
      await flush();
    });
    assert.equal(renderer.root.findAllByProps({ "data-testid": "privacy-redaction-modal" }).length, 0);
    assert.equal(uploadCalls.length, 2);
    assert.equal(uploadCalls[1].get("file").name, "case_deck.pptx");

    // Pasted text must still require a real persisted receipt before advancing
    const draft = renderer.root.findByProps({ id: "cp-ob-exp-input" });
    await act(async () => {
      draft.props.onChange({ target: { value: "Independently evaluated RAG pipeline" } });
    });
    const marksBefore = patchActions.filter((p) => p.action === "mark_experience_imported").length;
    receiptValid = false;
    await act(async () => {
      await renderer.root.findAllByProps({ className: "cp-ob-cta-btn" })[0].props.onClick();
      await flush();
    });
    assert.equal(patchActions.filter((p) => p.action === "mark_experience_imported").length, marksBefore);
    assert.match(collectText(renderer.toJSON()), /未返回已保存资料的回执/);

    receiptValid = true;
    await act(async () => {
      await renderer.root.findAllByProps({ className: "cp-ob-cta-btn" })[0].props.onClick();
      await flush();
    });
    assert.equal(patchActions.filter((p) => p.action === "mark_experience_imported").length, marksBefore + 1);
    assert.ok(renderer.root.findByProps({ "data-testid": historical ? "exam-dest" : "cp-ob-device-step" }));
    await act(async () => renderer.unmount());
  });
}

test("Collections hides GitHub repo scanner for consulting pack and uploads PPTX directly with zero NDA modal", async (t) => {
  setupEnv(t, "/library/projects");
  const uploadPayloads = [];

  t.mock.method(api, "get", async (path) => {
    if (path === "/projects") return { items: [] };
    if (path === "/packs") return CONSULTING_PACK_PAYLOAD;
    if (path === "/onboarding/state") {
      return { workspace: { industry_key: "management_consulting", pack_id: "management-consulting", show_repo_connector: false } };
    }
    return {};
  });
  t.mock.method(api, "upload", async (path, form) => {
    uploadPayloads.push({ path, form });
    return {
      imported: true,
      project: { id: 12, name: "消费品渠道策略案例" },
      projects: [{ id: 12, name: "消费品渠道策略案例" }],
      memories_updated: [{ id: 1, content: "案例摘要", mtype: "ProjectUnderstanding" }],
      raw_file_persisted: false,
    };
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

  assert.equal(view.root.findAllByProps({ "data-testid": "project-url-input" }).length, 0);
  assert.equal(view.root.findAllByProps({ "data-testid": "project-scan-consent-checkbox" }).length, 0);

  const fileInput = view.root.findByProps({ "data-testid": "project-ephemeral-file" });
  const pptxFile = new File(["fake-pptx"], "retail_strategy.pptx", {
    type: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  });
  await act(async () => {
    fileInput.props.onChange({ target: { files: [pptxFile] } });
    await flush();
  });

  assert.equal(view.root.findAllByProps({ "data-testid": "privacy-redaction-modal" }).length, 0);
  assert.equal(uploadPayloads.length, 1);
  assert.equal(uploadPayloads[0].path, "/projects/scan-ephemeral-upload");
  assert.equal(uploadPayloads[0].form.has("redaction_map"), false);
  assert.equal(uploadPayloads[0].form.get("file")?.name, "retail_strategy.pptx");
  await act(async () => view.unmount());
});

test("AddContextPopover hides local folder picker when repo_scan === false and omits NDA redaction ceremony", async (t) => {
  setupEnv(t, "/chat");
  t.mock.method(knowledgeApi, "getSummary", async () => ({
    counts_by_kind: { uploaded_file: 0, library_note: 0, library_question: 0, library_interview_set: 0, project_dossier: 0, jd_source: 0 },
    total_ready: 0,
  }));
  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        null,
        h(AddContextPopover, {
          open: true,
          selectedModel: null,
          repoScanEnabled: false,
          pptxRedactionEnabled: true,
          caseExhibitEnabled: true,
          onPickDocFiles: () => {},
          onPickFolder: () => {},
          onPickImageFiles: () => {},
          onClose: () => {},
        }),
      ),
    );
  });

  assert.equal(view.root.findAllByProps({ "data-testid": "ctx-pick-folder" }).length, 0);
  assert.equal(view.root.findAllByProps({ "data-testid": "ctx-open-nda-upload" }).length, 0);
  const fullText = collectText(view.toJSON());
  assert.match(fullText, /PPTX/);
  assert.doesNotMatch(fullText, /NDA|脱敏/i);
  assert.doesNotMatch(fullText, /GitHub 链接/);
  await act(async () => view.unmount());
});

test("InterviewShell displays historical consulting read-only and explicitly switches back to engineering", async (t) => {
  setupEnv(t, "/chat");
  const patchedProfiles = [];
  let activeIndustry = "management_consulting";

  globalThis.fetch = async (url, init = {}) => {
    const raw = String(url);
    const method = (init.method || "GET").toUpperCase();
    if (raw.includes("/packs")) {
      return Response.json({
        ...CONSULTING_PACK_PAYLOAD,
        active_pack_id: activeIndustry === "management_consulting" ? "management-consulting" : "ai-engineering",
      });
    }
    if (raw.includes("/settings/overview")) {
      return Response.json({
        account: { display_name: "Alice" },
        workspace: {
          id: 11,
          slug: "u-alice",
          name: "个人工作区",
          industry_key: activeIndustry,
          target_role: "管理咨询顾问",
          target_level: "senior_3_5",
          is_demo: false,
        },
        counts: {},
      });
    }
    if (raw.includes("/onboarding/state") && method === "PATCH") {
      const body = JSON.parse(String(init.body || "{}"));
      patchedProfiles.push(body);
      if (body.industry_key) activeIndustry = body.industry_key;
      return Response.json({ onboarding: {}, workspace: { industry_key: activeIndustry } });
    }
    if (raw.includes("/onboarding/state") && method === "GET") {
      return Response.json({
        onboarding: { should_show_wizard: false, should_show_tour: false, show_checklist: false, focus_domains: [] },
        workspace: { id: 11, slug: "u-alice", name: "个人工作区", industry_key: activeIndustry, is_demo: false },
        llm: { configured: true, source: "shared", presets: [] },
        checklist: { role_configured: true, model_ready: true, first_practice_done: true, material_or_competency_checked: true, completed_count: 4, total_count: 4 },
      });
    }
    if (raw.includes("/study/sessions")) return Response.json({ items: [] });
    if (raw.includes("/tasks")) return Response.json({ items: [], active_count: 0, unread_error_count: 0 });
    return Response.json({});
  };

  const router = createMemoryRouter(
    [
      {
        path: "/",
        element: h(OnboardingProvider, null, h(InterviewShell)),
        children: [{ path: "chat", element: h("div", null, "CHAT") }],
      },
    ],
    { initialEntries: ["/chat"] },
  );

  let view;
  await act(async () => {
    view = create(
      h(
        WorkspaceSessionProviderForTest,
        { activeWorkspace: "u-alice" },
        h(
          AppStateProvider,
          null,
          h(InterviewAppearance, null, h(RouterProvider, { router })),
        ),
      ),
    );
    await flush();
  });

  const switcher = view.root.findByProps({ "data-testid": "shell-pack-switcher" });
  assert.match(collectText(switcher), /管理咨询/);

  await act(async () => {
    switcher.props.onClick();
  });
  const mcOption = view.root.findByProps({ "data-testid": "shell-pack-option-management-consulting" });
  assert.equal(mcOption.props.disabled, true);
  assert.equal(patchedProfiles.length, 0);
  const engineeringOption = view.root.findByProps({ "data-testid": "shell-pack-option-ai-engineering" });
  assert.equal(engineeringOption.props.disabled, false);
  await act(async () => {
    await engineeringOption.props.onClick();
    await flush();
  });

  assert.equal(patchedProfiles.length, 1);
  assert.equal(patchedProfiles[0].industry_key, "tech_ai");
  assert.match(collectText(view.root.findByProps({ "data-testid": "shell-pack-switcher" })), /AI 工程/);
  await act(async () => {
    view.root.findByProps({ "data-testid": "shell-pack-switcher" }).props.onClick();
  });
  const selected = view.root.findByProps({ "data-testid": "shell-pack-option-ai-engineering" });
  assert.equal(selected.props["aria-checked"], true);
  await act(async () => {
    selected.props.onClick();
    await flush();
  });
  assert.equal(patchedProfiles.length, 1, "Reselecting the current pack must not reset a customized profile");
  assert.equal(view.root.findAllByProps({ "data-testid": "shell-pack-menu" }).length, 0);
  await act(async () => view.unmount());
});
