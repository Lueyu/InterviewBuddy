import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { TimedExam } from "../src/interview/exam/TimedExam.tsx";
import { CANONICAL_FORMATS, answered, canonicalFormat } from "../src/interview/exam/examState.ts";
import { OnboardingProvider } from "../src/interview/onboarding/OnboardingContext.tsx";
import { OnboardingWizard } from "../src/interview/onboarding/OnboardingWizard.tsx";
import { answerPayload } from "../src/lib/coreLoop.ts";

function createMemoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem(k) {
      return map.has(k) ? map.get(k) : null;
    },
    setItem(k, v) {
      map.set(k, String(v));
    },
    removeItem(k) {
      map.delete(k);
    },
    clear() {
      map.clear();
    },
  };
}

function collectText(node) {
  if (node == null) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (typeof node === "object" && "children" in node) return collectText(node.children);
  return "";
}

async function flush() {
  for (let i = 0; i < 6; i++) {
    await act(async () => {
      await Promise.resolve();
    });
  }
}

async function withMockBrowser(fetchImpl, fn) {
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
  const prevDocument = Object.getOwnPropertyDescriptor(globalThis, "document");
  const prevLocalStorage = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const prevSessionStorage = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage");
  const prevFetch = Object.getOwnPropertyDescriptor(globalThis, "fetch");

  const localStorage = createMemoryStorage();
  const sessionStorage = createMemoryStorage();
  const mockWindow = {
    innerWidth: 1440,
    innerHeight: 900,
    localStorage,
    sessionStorage,
    location: { pathname: "/onboarding", search: "", assign() {} },
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    setInterval: globalThis.setInterval.bind(globalThis),
    clearInterval: globalThis.clearInterval.bind(globalThis),
    dispatchEvent() {
      return true;
    },
    addEventListener() {},
    removeEventListener() {},
  };
  const mockDocument = {
    documentElement: { dataset: {}, lang: "zh-CN" },
    addEventListener() {},
    removeEventListener() {},
    querySelector: () => null,
  };

  Object.defineProperty(globalThis, "window", { value: mockWindow, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: mockDocument, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  if (fetchImpl) {
    Object.defineProperty(globalThis, "fetch", { value: fetchImpl, configurable: true, writable: true });
  }

  try {
    return await fn({ localStorage, sessionStorage });
  } finally {
    const restore = (k, d) => {
      if (d) Object.defineProperty(globalThis, k, d);
      else delete globalThis[k];
    };
    restore("window", prevWindow);
    restore("document", prevDocument);
    restore("localStorage", prevLocalStorage);
    restore("sessionStorage", prevSessionStorage);
    restore("fetch", prevFetch);
  }
}

test("OnboardingWizard offers both active flagship career tracks and generates starter pack on Step 3", async () => {
  const savedPayloads = [];
  const statePayload = {
    onboarding: {
      version: 2,
      wizard_completed_at: null,
      wizard_skipped_at: null,
      tour_completed_at: null,
      tour_skipped_at: null,
      checklist_dismissed: false,
      focus_domains: [],
      should_show_wizard: true,
      should_show_tour: false,
      show_checklist: true,
    },
    workspace: {
      id: 42,
      slug: "u-consultant",
      name: "Consultant Workspace",
      pack_id: "ai-engineering",
      industry_key: "tech_ai",
      default_practical_format: "code",
      show_repo_connector: true,
      target_role: "",
      target_level: "senior_3_5",
      is_demo: false,
      has_existing_profile: false,
    },
    llm: {
      configured: true,
      source: "byok",
      provider: "deepseek",
      base_url: "https://api.deepseek.com/v1",
      model: "deepseek-chat",
      preset_id: "deepseek",
      presets: [],
    },
    checklist: {
      role_configured: false,
      model_ready: true,
      first_practice_done: false,
      material_or_competency_checked: false,
      completed_count: 1,
      total_count: 4,
    },
  };

  await withMockBrowser(
    async (url, init = {}) => {
      const path = String(url);
      if (path.endsWith("/onboarding/state") && (init.method || "GET") === "GET") {
        return Response.json(statePayload);
      }
      if (path.endsWith("/onboarding/state") && init.method === "PATCH") {
        const body = JSON.parse(init.body);
        if (body.action === "save_profile") {
          savedPayloads.push(body);
          statePayload.workspace.industry_key = body.industry_key;
          statePayload.workspace.pack_id = body.pack_id || statePayload.workspace.pack_id;
          statePayload.workspace.target_role = body.target_role;
          statePayload.onboarding.focus_domains = body.focus_domains;
        }
        return Response.json(statePayload);
      }
      if (path.endsWith("/onboarding/starter-pack/generate") && init.method === "POST") {
        return Response.json({
          status: "ready",
          generated_count: 2,
          items: [
            {
              id: 501,
              short_code: "SP-FIN01",
              title: "RAG 检索召回与独立评测设计",
              qtype: "code",
              format: "code",
              difficulty: 4,
              skill_name: "Agent 工程评测",
            },
          ],
        });
      }
      return Response.json({});
    },
    async () => {
      let tree;
      act(() => {
        tree = create(
          h(MemoryRouter, { initialEntries: ["/onboarding"] }, h(OnboardingProvider, null, h(OnboardingWizard))),
        );
      });
      await flush();

      // Step 1 presents BOTH active flagship career cards (`tech_ai` & `management_consulting`)
      const industryCards = tree.root
        .findAllByType("button")
        .filter((b) => String(b.props["data-testid"] || "").startsWith("cp-industry-"));
      assert.deepEqual(
        industryCards.map((c) => c.props["data-testid"]),
        ["cp-industry-tech_ai", "cp-industry-management_consulting"],
      );
      assert.ok(tree.root.findByProps({ "data-testid": "cp-ob-binding-notice" }));

      const engineeringCard = tree.root.findByProps({ "data-testid": "cp-industry-tech_ai" });
      act(() => engineeringCard.props.onClick());

      // Add a custom learning direction
      const customInput = tree.root.findByProps({ "aria-label": "添加自定义学习方向" });
      act(() => customInput.props.onChange({ target: { value: "RAG 独立评测" } }));
      act(() => customInput.props.onKeyDown({ key: "Enter", preventDefault() {} }));

      // Save Step 1 -> Step 2
      const cta1 = tree.root.findAllByType("button").find((b) => String(b.props.className || "").includes("cp-ob-cta-btn"));
      await act(async () => {
        await cta1.props.onClick();
      });
      assert.equal(savedPayloads.length, 1);
      assert.equal(savedPayloads[0].industry_key, "tech_ai");
      assert.equal(savedPayloads[0].pack_id, "ai-engineering");
      assert.equal(savedPayloads[0].target_role, "AI Agent 应用开发工程师");
      assert.ok(savedPayloads[0].focus_domains.includes("RAG 独立评测"));

      // Step 2 -> Step 3 live starter pack preview
      const cta2 = tree.root.findAllByType("button").find((b) => String(b.props.className || "").includes("cp-ob-cta-btn"));
      await act(async () => {
        await cta2.props.onClick();
      });
      await flush();

      const step3Text = collectText(tree.toJSON());
      assert.match(step3Text, /RAG 检索召回/);
      assert.match(step3Text, /3 \/ 3/);
      act(() => tree.unmount());
    },
  );
});

test("case_proposal format renders structured 3-section studio and composes answerPayload", async () => {
  assert.ok(CANONICAL_FORMATS.includes("case_proposal"));
  assert.equal(canonicalFormat("case_proposal"), "case_proposal");

  const qView = {
    order_no: 1,
    short_code: "CASE-01",
    title: "某新能源汽车品牌东南亚市场进入与渠道策略推演",
    qtype: "case_proposal",
    answer_format: "case_proposal",
    options: null,
    difficulty: 4,
    skill: "MECE 商业案例拆解",
    code_snippet: "已知：进口整车关税 40%，CKD 组装免税。",
    answer: null,
  };

  const payload = answerPayload(qView, {
    framework: "mece_case",
    sections: [
      { key: "diagnosis", title: "核心问题", body: "关税约束下需采用本地组装。" },
      { key: "analysis", title: "多维拆解", body: "优先切入曼谷核心商圈。" },
      { key: "proposal", title: "落地方案", body: "首年 2 家直营 + 8 家经销商。" },
    ],
  });
  assert.match(payload.text_answer, /【核心问题】/);
  assert.match(payload.text_answer, /本地组装/);
  assert.equal(payload.structured_answer.framework, "mece_case");
  assert.equal(answered(payload.structured_answer), true);

  await withMockBrowser(
    async () => Response.json({ ok: true, revision: 1 }),
    async () => {
      const attempt = {
        id: 88,
        title: "咨询案例诊断卷",
        kind: "bank_exam",
        status: "ACTIVE",
        duration_minutes: 30,
        started_at: new Date().toISOString(),
        server_now: new Date().toISOString(),
        questions: [qView],
      };

      let tree;
      act(() => {
        tree = create(
          h(MemoryRouter, { initialEntries: ["/exam/88"] }, h(TimedExam, { attempt, receivedAt: 0, refresh: async () => attempt })),
        );
      });
      await flush();

      const studio = tree.root.findByProps({ "data-testid": "cp-case-proposal-studio" });
      assert.ok(studio);
      const renderedText = collectText(tree.toJSON());
      assert.match(renderedText, /案例背景与已知条件/);
      assert.match(renderedText, /MECE 商业拆解/);
      assert.match(renderedText, /问题-原因-对策/);
      act(() => tree.unmount());
    },
  );
});

test("OnboardingWizard renders locked career badge and new-account link when consulting track is already bound", async () => {
  const savedPayloads = [];
  const statePayload = {
    onboarding: {
      version: 2,
      wizard_completed_at: null,
      wizard_skipped_at: null,
      tour_completed_at: null,
      tour_skipped_at: null,
      checklist_dismissed: false,
      focus_domains: ["MECE 商业案例拆解"],
      should_show_wizard: true,
      should_show_tour: false,
      show_checklist: true,
    },
    pack_binding: {
      pack_id: "management-consulting",
      pack_name_zh: "管理咨询",
      pack_name_en: "Management Consulting",
      locked: true,
      locked_at: "2026-12-19T12:00:00Z",
      can_switch: false,
      recommended_action: "register_new_account",
      message_zh: "当前账号已绑定「管理咨询」方向；如需备战其他方向，建议新建账号。",
      message_en: "Bound to Management Consulting. Create a new account to switch.",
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
    workspace: {
      id: 43,
      slug: "u-bound-mc",
      name: "Consulting Workspace",
      pack_id: "management-consulting",
      industry_key: "management_consulting",
      default_practical_format: "case_proposal",
      show_repo_connector: false,
      target_role: "管理咨询顾问",
      target_level: "senior_3_5",
      is_demo: false,
      has_existing_profile: true,
    },
    llm: {
      configured: true,
      source: "shared",
      provider: "deepseek",
      base_url: "https://api.deepseek.com/v1",
      model: "deepseek-chat",
      preset_id: "deepseek",
      presets: [],
    },
    checklist: {
      role_configured: true,
      model_ready: true,
      first_practice_done: false,
      material_or_competency_checked: false,
      completed_count: 2,
      total_count: 4,
    },
  };

  await withMockBrowser(
    async (url, init = {}) => {
      const path = String(url);
      if (path.endsWith("/onboarding/state") && (init.method || "GET") === "GET") {
        return Response.json(statePayload);
      }
      if (path.endsWith("/onboarding/state") && init.method === "PATCH") {
        const body = JSON.parse(init.body);
        if (body.action === "save_profile") savedPayloads.push(body);
        return Response.json(statePayload);
      }
      if (path.includes("/onboarding/starter-pack")) {
        return Response.json({
          status: "ready",
          generated_count: 1,
          items: [{ id: 43, title: "消费品渠道盈利能力诊断 Case", format: "case_proposal", difficulty: 3 }],
        });
      }
      return Response.json({});
    },
    async () => {
      let tree;
      act(() => {
        tree = create(
          h(MemoryRouter, { initialEntries: ["/onboarding"] }, h(OnboardingProvider, null, h(OnboardingWizard))),
        );
      });
      await flush();

      const lockedBadge = tree.root.findByProps({ "data-testid": "cp-ob-pack-locked-badge" });
      assert.match(collectText(lockedBadge), /管理咨询/);
      const switchLink = tree.root.findByProps({ "data-testid": "cp-ob-switch-account-link" });
      assert.equal(switchLink.props.to, "/register?switch_track=1&pack=ai-engineering");
      assert.equal(tree.root.findAllByProps({ "data-testid": "cp-industry-tech_ai" }).length, 0);

      // Step 1 -> Step 2 saves role/level while preserving bound pack_id
      const cta1 = tree.root.findAllByType("button").find((b) => String(b.props.className || "").includes("cp-ob-cta-btn"));
      await act(async () => {
        await cta1.props.onClick();
      });
      assert.equal(savedPayloads.length, 1);
      assert.equal(savedPayloads[0].pack_id, "management-consulting");
      assert.equal(savedPayloads[0].industry_key, "management_consulting");

      // Step 2 -> Step 3 renders consulting ready workspace & starter case
      const cta2 = tree.root.findAllByType("button").find((b) => String(b.props.className || "").includes("cp-ob-cta-btn"));
      await act(async () => {
        await cta2.props.onClick();
      });
      await flush();
      assert.match(collectText(tree.toJSON()), /消费品渠道盈利能力诊断 Case/);
      act(() => tree.unmount());
    },
  );
});
