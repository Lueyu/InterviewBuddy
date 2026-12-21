import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { renderToStaticMarkup } from "react-dom/server";
import ExamWorkspace from "../src/interview/exam/ExamWorkspace.tsx";
import { OnboardingProvider } from "../src/interview/onboarding/OnboardingContext.tsx";
import { TwinOverviewTab } from "../src/interview/settings/TwinOverviewTab.tsx";

function installFetchMock(handler) {
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
  const prevDoc = Object.getOwnPropertyDescriptor(globalThis, "document");
  const prevLocal = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const prevSession = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage");
  const original = globalThis.fetch;
  const mem = () => {
    const m = new Map();
    return {
      getItem: (k) => (m.has(k) ? m.get(k) : null),
      setItem: (k, v) => m.set(k, String(v)),
      removeItem: (k) => m.delete(k),
      clear: () => m.clear(),
    };
  };
  const localStorage = mem();
  const sessionStorage = mem();
  const win = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    matchMedia: () => Object.assign(new EventTarget(), { matches: false }),
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
  });
  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", {
    value: { documentElement: { lang: "zh-CN", dataset: {} } },
    configurable: true,
    writable: true,
  });
  globalThis.fetch = async (input, init = {}) => {
    const url = typeof input === "string" ? input : input.url;
    const method = (init.method || "GET").toUpperCase();
    const body = typeof init.body === "string" ? JSON.parse(init.body) : undefined;
    const out = await handler({ url, method, body });
    return {
      ok: true,
      status: 200,
      headers: new Headers({ "content-type": "application/json" }),
      json: async () => out,
      text: async () => JSON.stringify(out),
    };
  };
  return () => {
    globalThis.fetch = original;
    for (const [k, d] of [
      ["window", prevWindow],
      ["document", prevDoc],
      ["localStorage", prevLocal],
      ["sessionStorage", prevSession],
    ]) {
      if (d) Object.defineProperty(globalThis, k, d);
      else delete globalThis[k];
    }
  };
}

function makeLiveTask(id, title) {
  return {
    id,
    source: "background_task",
    kind: "ai_live_exam",
    status: "queued",
    title,
    stage: "queued",
    progress_pct: 5,
    target_count: 6,
    completed_count: 0,
    retry_round: 0,
    max_retry_rounds: 3,
    timeout_seconds: 300,
    elapsed_ms: 0,
    model_name: null,
    origin_session_id: null,
    result_exam_id: null,
    result_url: null,
    stages: [],
    thinking_log: [],
    error_detail: null,
    can_cancel: true,
    can_retry: false,
    can_fallback_bank: false,
    config: {},
    created_at: new Date().toISOString(),
    started_at: null,
    updated_at: new Date().toISOString(),
    finished_at: null,
  };
}

test("TwinOverviewTab domain CTA carries both skill key and readable topic", () => {
  const html = renderToStaticMarkup(
    h(
      MemoryRouter,
      null,
      h(TwinOverviewTab, {
        domains: [
          {
            key: "rag",
            name_zh: "RAG 与知识检索",
            name_en: "RAG & Retrieval",
            status: "unknown",
            independent_count: 0,
            score_estimate: null,
            calibrated: false,
          },
        ],
        dueRetests: [],
        sprintTimeline: null,
        autoNoiseCount: 0,
        pendingCandidatesCount: 0,
        isEn: false,
        onOpenMemoryTab: () => {},
      }),
    ),
  );
  assert.match(html, /href="\/exam\?skill=rag&amp;topic=RAG/);
});

test("ExamWorkspace honors /exam?skill=rag query param and submits skill_key + topic", async () => {
  const posted = [];
  const restore = installFetchMock(({ url, method, body }) => {
    if (method === "GET" && url.includes("/exams")) return { history: [], active_exam: null };
    if (method === "GET" && url.includes("/onboarding/state")) {
      return { workspace: { default_practical_format: "code" }, onboarding: { should_show_wizard: false } };
    }
    if (method === "POST" && url.includes("/tasks/live-exam")) {
      posted.push(body);
      return makeLiveTask("task_rag_1", "AI 实时出卷 · rag");
    }
    return {};
  });

  let view;
  try {
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          { initialEntries: ["/exam?skill=rag"] },
          h(
            OnboardingProvider,
            null,
            h(Routes, null, h(Route, { path: "/exam", element: h(ExamWorkspace) })),
          ),
        ),
      );
    });

    const input = view.root.findByProps({ id: "cp-exam-topic-input" });
    assert.equal(input.props.value, "rag");

    const form = view.root.findByType("form");
    await act(async () => {
      await form.props.onSubmit({ preventDefault() {} });
    });

    assert.equal(posted.length, 1);
    assert.equal(posted[0].interview_agent.topic, "rag");
    assert.equal(posted[0].interview_agent.skill_key, "rag");
  } finally {
    if (view) act(() => view.unmount());
    restore();
  }
});

test("ExamWorkspace preserves skill_key for prefilled topic and clears it when user overrides topic", async () => {
  const posted = [];
  const restore = installFetchMock(({ url, method, body }) => {
    if (method === "GET" && url.includes("/exams")) return { history: [], active_exam: null };
    if (method === "GET" && url.includes("/onboarding/state")) {
      return { workspace: { default_practical_format: "code" }, onboarding: { should_show_wizard: false } };
    }
    if (method === "POST" && url.includes("/tasks/live-exam")) {
      posted.push(body);
      return makeLiveTask(`task_rag_${posted.length}`, "AI 实时出卷");
    }
    return {};
  });

  let view;
  try {
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          { initialEntries: ["/exam?skill=rag&topic=RAG%20%E4%B8%8E%E7%9F%A5%E8%AF%86%E6%A3%80%E7%B4%A2"] },
          h(
            OnboardingProvider,
            null,
            h(Routes, null, h(Route, { path: "/exam", element: h(ExamWorkspace) })),
          ),
        ),
      );
    });

    const input = view.root.findByProps({ id: "cp-exam-topic-input" });
    assert.equal(input.props.value, "RAG 与知识检索");

    const form = view.root.findByType("form");
    await act(async () => {
      await form.props.onSubmit({ preventDefault() {} });
    });
    assert.equal(posted[0].interview_agent.skill_key, "rag");
    assert.equal(posted[0].interview_agent.topic, "RAG 与知识检索");

    // User manually changes focus topic -> implicit skill_key must clear so override wins
    act(() => {
      view.root.findByProps({ id: "cp-exam-topic-input" }).props.onChange({ target: { value: "Agent 状态机" } });
    });
    await act(async () => {
      await view.root.findByType("form").props.onSubmit({ preventDefault() {} });
    });
    assert.equal(posted[1].interview_agent.topic, "Agent 状态机");
    assert.equal(posted[1].interview_agent.skill_key, null);
  } finally {
    if (view) act(() => view.unmount());
    restore();
  }
});

test("ExamWorkspace preserves consulting practical_format isolation alongside Twin skill_key", async () => {
  const posted = [];
  const restore = installFetchMock(({ url, method, body }) => {
    if (method === "GET" && url.includes("/exams")) return { history: [], active_exam: null };
    if (method === "GET" && url.includes("/onboarding/state")) {
      return {
        workspace: {
          pack_id: "management-consulting",
          industry_key: "management_consulting",
          default_practical_format: "case_proposal",
        },
        pack_binding: { pack_id: "management-consulting", locked: true },
        ui_capabilities: { code_ide: false, repo_scan: false, case_exhibit: true },
        onboarding: { should_show_wizard: false },
      };
    }
    if (method === "POST" && url.includes("/tasks/live-exam")) {
      posted.push(body);
      return makeLiveTask("task_mc_1", "AI 实时出卷 · 盈利能力拆解");
    }
    return {};
  });

  let view;
  try {
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          { initialEntries: ["/exam?skill=profitability&topic=%E7%9B%88%E5%88%A9%E8%83%BD%E5%8A%9B%E6%8B%86%E8%A7%A3"] },
          h(
            OnboardingProvider,
            null,
            h(Routes, null, h(Route, { path: "/exam", element: h(ExamWorkspace) })),
          ),
        ),
      );
    });

    const input = view.root.findByProps({ id: "cp-exam-topic-input" });
    assert.equal(input.props.value, "盈利能力拆解");

    await act(async () => {
      await view.root.findByType("form").props.onSubmit({ preventDefault() {} });
    });

    assert.equal(posted.length, 1);
    const ia = posted[0].interview_agent;
    assert.equal(ia.skill_key, "profitability");
    assert.equal(ia.topic, "盈利能力拆解");
    assert.equal(ia.practical_format, "case_proposal");
    assert.equal(ia.question_types.includes("code"), false);
    assert.equal(ia.question_types.includes("spot_bug"), false);
  } finally {
    if (view) act(() => view.unmount());
    restore();
  }
});
