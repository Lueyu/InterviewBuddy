import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { createMemoryRouter, MemoryRouter, RouterProvider } from "react-router-dom";
import { act, create } from "react-test-renderer";

import { api } from "../src/api/client.ts";
import { AppStateProvider } from "../src/components/AppState.tsx";
import InterviewShell from "../src/interview/InterviewShell.tsx";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import { WorkspaceSessionContext, WorkspaceSessionProviderForTest } from "../src/interview/auth/AuthGate.tsx";
import { AddContextPopover } from "../src/interview/chat/AddContextPopover.tsx";
import { PrivacyRedactionModal } from "../src/interview/kit/PrivacyRedactionModal.tsx";
import { Projects } from "../src/interview/library/Collections.tsx";
import { OnboardingProvider } from "../src/interview/onboarding/OnboardingContext.tsx";
import { OnboardingWizard } from "../src/interview/onboarding/OnboardingWizard.tsx";
import {
  applyRedactionRules,
  serializeRedactionMap,
  suggestNdaPatterns,
} from "../src/lib/privacyRedactor.ts";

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

test("privacyRedactor applies custom find/replace pairs, longest-match-first, and suggests NDA patterns without corrupting non-matching text", () => {
  const raw = "星辰消费品集团华东营收 18.5亿元，并评估星辰消费品集团子公司。普通行业公开术语保留不变（如 CAGR 12%）。";
  const rules = [
    { find: "星辰消费品集团", replace: "某头部消费品客户A" },
    { find: "星辰消费品集团子公司", replace: "客户A华东子公司" },
    { find: "18.5亿元", replace: "XX亿元" },
  ];
  const res = applyRedactionRules(raw, rules);
  assert.equal(res.totalReplacements, 3);
  assert.ok(!res.redactedText.includes("星辰消费品集团"));
  assert.ok(!res.redactedText.includes("18.5亿元"));
  assert.ok(res.redactedText.includes("客户A华东子公司"));
  assert.ok(res.redactedText.includes("某头部消费品客户A华东营收 XX亿元"));
  assert.ok(res.redactedText.includes("普通行业公开术语保留不变（如 CAGR 12%）。"));

  const suggestions = suggestNdaPatterns("星辰股份有限公司计划以 24.8亿元 收购 Project Apollo。");
  assert.ok(suggestions.length >= 2);
  const serialized = JSON.parse(serializeRedactionMap(rules));
  assert.equal(serialized.length, 3);
  assert.deepEqual(serialized[0], { find: "星辰消费品集团子公司", replace: "客户A华东子公司" });
});

test("PrivacyRedactionModal previews replacements and emits redaction_map JSON on confirm", async (t) => {
  setupEnv(t, "/library/projects");
  let confirmed = null;
  let tree;
  await act(async () => {
    tree = create(
      h(PrivacyRedactionModal, {
        open: true,
        fileName: "client_strategy_deck.txt",
        previewText: "机密：真实客户名 2025年营收 18.5亿",
        isBinaryDeck: false,
        initialRules: [{ find: "真实客户名", replace: "某头部消费品客户A" }],
        onCancel: () => {},
        onConfirm: (payload) => {
          confirmed = payload;
        },
      }),
    );
  });

  const previewNode = tree.root.findByProps({ "data-testid": "privacy-redaction-preview" });
  assert.match(collectText(previewNode), /某头部消费品客户A/);

  const confirmBtn = tree.root.findByProps({ "data-testid": "privacy-redaction-confirm" });
  await act(async () => {
    confirmBtn.props.onClick();
  });
  assert.ok(confirmed);
  assert.ok(confirmed.redactedText.includes("某头部消费品客户A"));
  const parsedMap = JSON.parse(confirmed.redactionMapJson);
  assert.equal(parsedMap[0].find, "真实客户名");
  assert.equal(parsedMap[0].replace, "某头部消费品客户A");
  await act(async () => tree.unmount());
});

for (const variant of ["historical", "engineering", "demo"]) {
const historical = variant === "historical", demo = variant === "demo";
test(`${demo ? "Read-only demo" : historical ? "Historical consulting" : "Active AI engineering"} onboarding confirms privacy before upload and preserves the device contract`, async (t) => {
  setupEnv(t, "/onboarding");
  const patchActions = [];
  const uploadCalls = [];
  let receiptValid = true;

  let onboardingState = {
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
    is_demo: demo,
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
      return Response.json({ imported: receiptValid, project: { id: 9, name: "脱敏案例" }, raw_file_persisted: false });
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
      { path: "/chat/exam", element: h("div", { "data-testid": "exam-dest" }, "EXAM_DEST") },
    ],
    { initialEntries: ["/onboarding"] },
  );

  let renderer;
  await act(async () => {
    renderer = create(h(RouterProvider, { router }));
    await flush();
  });

  // Step 1 -> 2
  const cta1 = renderer.root.findAllByProps({ className: "cp-ob-cta-btn" })[0];
  await act(async () => {
    cta1.props.onClick();
    await flush();
  });

  if (historical) {
    const mcBtn = renderer.root.findByProps({ "data-testid": "cp-industry-management_consulting" });
    assert.equal(mcBtn.props.disabled, true);
    assert.equal(mcBtn.props["aria-checked"], true);
  } else {
    assert.equal(renderer.root.findAllByProps({ "data-testid": "cp-industry-management_consulting" }).length, 0);
  }
  assert.match(collectText(renderer.toJSON()), historical ? /\/ 4/ : /\/ 5/);
  assert.equal(renderer.root.findAllByType("button").some((b) => collectText(b).includes("连接电脑")), !historical);

  const cta2 = renderer.root.findAllByProps({ className: "cp-ob-cta-btn" })[0];
  await act(async () => {
    await cta2.props.onClick();
    await flush();
  });

  assert.equal(patchActions.some((p) => p.action === "save_profile"), !historical);

  // Step 3 -> Step 4
  const cta3 = renderer.root.findAllByProps({ className: "cp-ob-cta-btn" })[0];
  await act(async () => {
    cta3.props.onClick();
    await flush();
  });

  if (demo) {
    const input = renderer.root.findByProps({ "data-testid": "cp-ob-file-input" });
    await act(async () => { input.props.onChange({ target: { files: [new File(["DEMO_SECRET"], "demo.md", {type:"text/markdown"})] } }); await flush(); });
    assert.equal(uploadCalls.length, 0);
    assert.equal(renderer.root.findAllByProps({ "data-testid": "privacy-redaction-modal" }).length, 0);
    assert.match(collectText(renderer.toJSON()), /演示工作区只读/);
    assert.equal(patchActions.some((p) => p.action === "mark_experience_imported"), false);
    await act(async () => renderer.unmount());
    return;
  }

  const textFile = new File(["CLIENT_SECRET unique project work"], "CLIENT_SECRET.md", { type: "text/markdown" });
  const input = renderer.root.findByProps({ "data-testid": "cp-ob-file-input" });
  await act(async () => { input.props.onChange({ target: { files: [textFile] } }); await flush(); });
  assert.equal(uploadCalls.length, 0);
  assert.match(collectText(renderer.root.findByProps({ "data-testid": "privacy-redaction-preview" })), /CLIENT_SECRET/);
  await act(async () => { renderer.root.findByProps({ "data-testid": "privacy-redaction-cancel" }).props.onClick(); await flush(); });
  assert.equal(uploadCalls.length, 0);
  assert.equal(patchActions.some((p) => p.action === "mark_experience_imported"), false);
  await act(async () => { input.props.onChange({ target: { files: [textFile] } }); await flush(); });
  await act(async () => { renderer.root.findByProps({ "data-testid": "privacy-rule-find-0" }).props.onChange({ target: { value: "CLIENT_SECRET" } }); });
  await act(async () => { renderer.root.findByProps({ "data-testid": "privacy-rule-replace-0" }).props.onChange({ target: { value: "Client A" } }); });
  await act(async () => { renderer.root.findByProps({ "data-testid": "privacy-redaction-confirm" }).props.onClick(); await flush(); });
  assert.equal(uploadCalls.length, 1);
  assert.match(uploadCalls[0].get("file").name, /^confirmed-experience-[a-f0-9-]+\.txt$/);
  assert.equal(await uploadCalls[0].get("file").text(), "Client A unique project work");
  assert.equal(uploadCalls[0].has("redaction_map"), false);
  assert.equal(uploadCalls[0].get("allow_external_model"), "false");
  assert.equal(patchActions.some((p) => p.action === "mark_experience_imported"), true);

  // Step 4: upload .pptx opens PrivacyRedactionModal
  const fileInput = renderer.root.findByProps({ "data-testid": "cp-ob-file-input" });
  const fakePptx = new File(["pptx-binary"], "client_confidential.pptx", {
    type: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  });
  await act(async () => {
    fileInput.props.onChange({ target: { files: [fakePptx], value: "" } });
    await flush();
  });

  const modal = renderer.root.findByProps({ "data-testid": "privacy-redaction-modal" });
  assert.ok(modal, "Every track must require explicit original-file transmission confirmation");
  assert.match(collectText(modal), /完整原件将发送服务器/);
  assert.equal(renderer.root.findAllByProps({ "data-testid": "privacy-redaction-skip" }).length, 0);
  assert.equal(uploadCalls.length, 1);
  const confirmModalBtn = renderer.root.findByProps({ "data-testid": "privacy-redaction-confirm" });
  await act(async () => {
    await confirmModalBtn.props.onClick();
    await flush();
  });
  assert.equal(uploadCalls.length, 2);
  assert.match(uploadCalls[1].get("file").name, /^confirmed-experience-[a-f0-9-]+\.pptx$/);
  assert.equal(uploadCalls[1].has("redaction_map"), false);
  assert.equal(uploadCalls[1].get("allow_external_model"), "false");

  // Pasted text must persist a confirmed artifact before advancing or marking complete.
  const draft = renderer.root.findByProps({ id: "cp-ob-exp-input" });
  await act(async () => { draft.props.onChange({target:{value:"PASTE_SECRET independently evaluated RAG project"}}); });
  const marksBefore = patchActions.filter((p) => p.action === "mark_experience_imported").length;
  await act(async () => { renderer.root.findAllByProps({className:"cp-ob-cta-btn"})[0].props.onClick(); await flush(); });
  receiptValid = false;
  await act(async () => { renderer.root.findByProps({"data-testid":"privacy-redaction-confirm"}).props.onClick(); await flush(); });
  assert.equal(patchActions.filter((p) => p.action === "mark_experience_imported").length, marksBefore);
  assert.ok(renderer.root.findByProps({id:"cp-ob-exp-input"}));
  assert.match(collectText(renderer.toJSON()), /未返回已保存资料的回执/);
  receiptValid = true;
  await act(async () => { renderer.root.findAllByProps({className:"cp-ob-cta-btn"})[0].props.onClick(); await flush(); });
  await act(async () => { renderer.root.findByProps({"data-testid":"privacy-rule-find-0"}).props.onChange({target:{value:"PASTE_SECRET"}}); });
  await act(async () => { renderer.root.findByProps({"data-testid":"privacy-rule-replace-0"}).props.onChange({target:{value:"Project A"}}); });
  await act(async () => { renderer.root.findByProps({"data-testid":"privacy-redaction-confirm"}).props.onClick(); await flush(); });
  assert.equal(await uploadCalls.at(-1).get("file").text(), "Project A independently evaluated RAG project");
  assert.equal(uploadCalls.at(-1).has("redaction_map"), false);
  assert.equal(uploadCalls.at(-1).get("allow_external_model"), "false");
  assert.equal(patchActions.filter((p) => p.action === "mark_experience_imported").length, marksBefore + 1);

  assert.equal(patchActions.some((p) => p.action === "init_device_pair"), !historical);
  assert.equal(patchActions.some((p) => p.action === "complete_wizard"), historical);
  assert.ok(renderer.root.findByProps({ "data-testid": historical ? "exam-dest" : "cp-ob-device-step" }));
  await act(async () => renderer.unmount());
});

}

test("Collections hides GitHub repo scanner and opens PrivacyRedactionModal for consulting PPTX upload", async (t) => {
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
      project: { id: 12, name: "某头部消费品客户A渠道策略" },
      projects: [{ id: 12, name: "某头部消费品客户A渠道策略" }],
      memories_updated: [{ id: 1, content: "脱敏记忆", mtype: "ProjectUnderstanding" }],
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

  // GitHub/repo URL scanner and code consent checkbox must be hidden
  assert.equal(view.root.findAllByProps({ "data-testid": "project-url-input" }).length, 0);
  assert.equal(view.root.findAllByProps({ "data-testid": "project-scan-consent-checkbox" }).length, 0);

  // Trigger PPTX upload -> PrivacyRedactionModal opens
  const fileInput = view.root.findByProps({ "data-testid": "project-ephemeral-file" });
  const pptxFile = new File(["fake-pptx"], "秘密客户战略.pptx", {
    type: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  });
  await act(async () => {
    fileInput.props.onChange({ target: { files: [pptxFile] } });
    await flush();
  });

  assert.ok(view.root.findByProps({ "data-testid": "privacy-redaction-modal" }));
  const findInput = view.root.findByProps({ "data-testid": "privacy-rule-find-0" });
  const replaceInput = view.root.findByProps({ "data-testid": "privacy-rule-replace-0" });
  await act(async () => {
    findInput.props.onChange({ target: { value: "秘密客户" } });
    replaceInput.props.onChange({ target: { value: "客户A" } });
  });
  await act(async () => {
    view.root.findByProps({ "data-testid": "privacy-redaction-confirm" }).props.onClick();
    await flush();
  });

  assert.equal(uploadPayloads.length, 1);
  assert.equal(uploadPayloads[0].path, "/projects/scan-ephemeral-upload");
  const sentMap = JSON.parse(String(uploadPayloads[0].form.get("redaction_map")));
  assert.equal(sentMap[0].find, "秘密客户");
  assert.equal(sentMap[0].replace, "客户A");
  await act(async () => view.unmount());
});

test("AddContextPopover hides local folder code picker when repo_scan === false and highlights PPTX NDA redaction", async (t) => {
  setupEnv(t, "/chat");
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
  const fullText = collectText(view.toJSON());
  assert.match(fullText, /PPTX/);
  assert.match(fullText, /脱敏|NDA/i);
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
  await act(async () => view.unmount());
});

test("InterviewShell Pack switcher stays read-only in Demo workspace (zero PATCH / 403)", async (t) => {
  setupEnv(t, "/chat");
  const writeMethods = [];
  globalThis.fetch = async (url, init = {}) => {
    const raw = String(url);
    const method = (init.method || "GET").toUpperCase();
    if (method !== "GET") writeMethods.push({ url: raw, method });
    if (raw.includes("/packs")) return Response.json(CONSULTING_PACK_PAYLOAD);
    if (raw.includes("/settings/overview")) {
      return Response.json({
        account: { display_name: "Demo" },
        workspace: { id: 1, slug: "demo", name: "Demo", is_demo: true },
        counts: {},
      });
    }
    if (raw.includes("/onboarding/state")) {
      return Response.json({
        onboarding: { should_show_wizard: false, should_show_tour: false, show_checklist: false, focus_domains: [] },
        workspace: { id: 1, slug: "demo", name: "Demo", is_demo: true },
        llm: { configured: false, source: "none", presets: [] },
        checklist: { role_configured: true, model_ready: false, first_practice_done: false, material_or_competency_checked: false, completed_count: 1, total_count: 4 },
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
        { activeWorkspace: "demo" },
        h(AppStateProvider, null, h(InterviewAppearance, null, h(RouterProvider, { router }))),
      ),
    );
    await flush();
  });

  await act(async () => {
    view.root.findByProps({ "data-testid": "shell-pack-switcher" }).props.onClick();
  });
  const opt = view.root.findByProps({ "data-testid": "shell-pack-option-ai-engineering" });
  assert.equal(opt.props.disabled, true);
  await act(async () => {
    await opt.props.onClick();
    await flush();
  });
  assert.equal(writeMethods.length, 0);
  await act(async () => view.unmount());
});
