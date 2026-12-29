import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import React from "react";
import { create, act } from "react-test-renderer";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api } from "../src/api/client.ts";
import {
  cleanCurriculumLessonTitle,
  curriculumApi,
  formatCurriculumLessonHeading,
} from "../src/api/curriculum.ts";
import { knowledgeApi } from "../src/api/knowledge.ts";
import { setLocale } from "../src/i18n.ts";
import { AddContextPopover } from "../src/interview/chat/AddContextPopover.tsx";
import Composer from "../src/interview/chat/Composer.tsx";
import { SkillLauncherPopover } from "../src/interview/chat/SkillLauncherPopover.tsx";
import { BUILTIN_SKILLS } from "../src/interview/chat/builtinSkills.ts";
import Library from "../src/interview/library/Library.tsx";
import { Materials } from "../src/interview/library/Collections.tsx";
import { AppQueryProvider, createAppQueryClient } from "../src/query/client.tsx";

const h = React.createElement;

function textOf(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join(" ");
  if (typeof node === "object") {
    if ("children" in node && node.children != null) return textOf(node.children);
    if (node.props && "children" in node.props) return textOf(node.props.children);
  }
  return "";
}

function installDomEnv(t) {
  const prevWindow = globalThis.window;
  const prevDocument = globalThis.document;
  const prevNavigator = globalThis.navigator;
  const prevLocalStorage = globalThis.localStorage;
  const prevFetch = globalThis.fetch;
  globalThis.fetch = async () => Response.json({ items: [], packs: [] });
  const store = new Map();
  const storage = {
    getItem: (k) => store.get(String(k)) ?? null,
    setItem: (k, v) => store.set(String(k), String(v)),
    removeItem: (k) => store.delete(String(k)),
    clear: () => store.clear(),
  };
  const listeners = new Map();
  globalThis.localStorage = storage;
  globalThis.window = {
    location: { origin: "http://localhost:5173", pathname: "/chat", search: "", href: "http://localhost:5173/chat" },
    localStorage: storage,
    innerWidth: 1440,
    innerHeight: 900,
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    addEventListener(type, fn) {
      const set = listeners.get(type) ?? new Set();
      set.add(fn);
      listeners.set(type, set);
    },
    removeEventListener(type, fn) {
      listeners.get(type)?.delete(fn);
    },
    dispatchEvent(evt) {
      for (const fn of listeners.get(evt?.type) ?? []) fn(evt);
      return true;
    },
    getComputedStyle: () => ({ lineHeight: "22", paddingTop: "4", paddingBottom: "4", maxHeight: "" }),
  };
  globalThis.document = {
    documentElement: { lang: "zh-CN", setAttribute() {}, dataset: {} },
    activeElement: null,
    querySelector: () => null,
    addEventListener() {},
    removeEventListener() {},
  };
  Object.defineProperty(globalThis, "navigator", { value: { userAgent: "node-test" }, configurable: true });
  setLocale("zh-CN");
  t.after(() => {
    globalThis.window = prevWindow;
    globalThis.document = prevDocument;
    Object.defineProperty(globalThis, "navigator", { value: prevNavigator, configurable: true });
    globalThis.localStorage = prevLocalStorage;
    globalThis.fetch = prevFetch;
  });
}

test("Curriculum title normalization strips duplicated 00/第0讲 prefixes cleanly", () => {
  assert.equal(
    cleanCurriculumLessonTitle("第 0 讲 · 00 · 2027年2月上海 AI Agent 社招总作战计划"),
    "2027年2月上海 AI Agent 社招总作战计划",
  );
  assert.equal(
    formatCurriculumLessonHeading("第 0 讲 · 00 · 2027年2月上海 AI Agent 社招总作战计划", 0, false),
    "第 0 讲 · 2027年2月上海 AI Agent 社招总作战计划",
  );
  assert.equal(
    formatCurriculumLessonHeading("04 · Hybrid RAG v2 检索架构", 4, false),
    "第 4 讲 · Hybrid RAG v2 检索架构",
  );
});

test("AddContextPopover shows online Edge WSS local folders, custom folder attach, and honest offline pairing CTA", async (t) => {
  installDomEnv(t);
  t.mock.method(api, "get", async (path) => {
    if (path === "/projects") return { items: [{ id: 7, name: "InterviewBuddy" }] };
    return { items: [] };
  });
  t.mock.method(knowledgeApi, "getSummary", async () => ({
    counts_by_kind: { uploaded_file: 4, library_note: 2, library_question: 10, library_interview_set: 1, project_dossier: 1, jd_source: 0 },
    total_ready: 18,
  }));

  const added = [];
  const removed = [];
  const onlineDevices = [
    {
      id: "dev-1",
      name: "Work-PC",
      online: true,
      transport: "wss",
      rtt_ms: 14,
      revoked_at: null,
      authorized_roots: ["D:\\agent-interview", "D:\\personal-webpage"],
    },
  ];

  // 1) Online state
  let view;
  await act(async () => {
    view = create(
      h(
        MemoryRouter,
        { initialEntries: ["/chat"] },
        h(AddContextPopover, {
          open: true,
          selectedModel: {
            id: "google::gemini-2.5-pro",
            label: "Gemini 2.5 Pro",
            capabilities: { vision: true },
          },
          repoScanEnabled: true,
          liveDevices: onlineDevices,
          attachedContextIds: new Set(["local-folder:D:\\agent-interview"]),
          onPickDocFiles() {},
          onPickFolder() {},
          onPickImageFiles() {},
          onClose() {},
          onAddContext: (item) => added.push(item),
          onRemoveContext: (id) => removed.push(id),
        }),
      ),
    );
    await new Promise((r) => setTimeout(r, 20));
  });

  assert.equal(view.root.findAllByProps({ "data-testid": "ctx-live-device-badge" }).length, 1);
  assert.match(textOf(view.root.findByProps({ "data-testid": "ctx-live-device-badge" })), /Work-PC/);
  assert.equal(view.root.findAllByProps({ "data-testid": "ctx-local-device-offline" }).length, 0);

  // Clicking already-attached local folder toggles removal
  await act(async () => {
    view.root.findByProps({ "data-testid": "ctx-local-folder-agent-interview" }).props.onClick();
  });
  assert.deepEqual(removed, ["local-folder:D:\\agent-interview"]);

  // Clicking unattached local folder adds local_folder context
  await act(async () => {
    view.root.findByProps({ "data-testid": "ctx-local-folder-personal-webpage" }).props.onClick();
  });
  assert.equal(added.length, 1);
  assert.equal(added[0].kind, "local_folder");
  assert.equal(added[0].ref_id, "D:\\personal-webpage");

  // Custom local path form attaches local_folder
  await act(async () => {
    view.root.findByProps({ "data-testid": "ctx-add-local-path-toggle" }).props.onClick();
  });
  const pathForm = view.root.findByProps({ "data-testid": "ctx-custom-local-path-form" });
  const pathInput = pathForm.findByType("input");
  await act(async () => {
    pathInput.props.onChange({ target: { value: "E:\\llm-eval-suite" } });
  });
  await act(async () => {
    pathForm.findByType("button").props.onClick();
  });
  assert.equal(added.length, 2);
  assert.equal(added[1].kind, "local_folder");
  assert.equal(added[1].ref_id, "E:\\llm-eval-suite");
  assert.equal(added[1].label, "llm-eval-suite");
  await act(async () => view.unmount());

  // 2) Offline state: honest offline card + pairing CTA
  let offlineView;
  await act(async () => {
    offlineView = create(
      h(
        MemoryRouter,
        { initialEntries: ["/chat"] },
        h(AddContextPopover, {
          open: true,
          selectedModel: { id: "deepseek::deepseek-chat", label: "DeepSeek Chat", capabilities: { vision: false } },
          repoScanEnabled: true,
          liveDevices: [],
          onPickDocFiles() {},
          onPickFolder() {},
          onPickImageFiles() {},
          onClose() {},
          onAddContext() {},
        }),
      ),
    );
    await new Promise((r) => setTimeout(r, 20));
  });
  assert.equal(offlineView.root.findAllByProps({ "data-testid": "ctx-local-device-offline" }).length, 1);
  assert.equal(offlineView.root.findAllByProps({ "data-testid": "ctx-connect-device-btn" }).length, 1);
  assert.equal(offlineView.root.findByProps({ "data-testid": "add-context-image-btn" }).props.disabled, true);
  await act(async () => offlineView.unmount());
});

test("Composer & SkillLauncherPopover support zero-latency /study summon without sending an LLM message", async (t) => {
  installDomEnv(t);
  t.mock.method(curriculumApi, "listLessons", async () => ({
    items: [{ id: 10, title: "00 · 总作战计划", mastery_status: "IN_PROGRESS", due_cards_count: 5 }],
    total_due_cards: 5,
  }));
  t.mock.method(curriculumApi, "getProgress", async () => ({
    summary: { total_lessons: 33, mastered_lessons: 2, due_cards: 12 },
    lessons: [],
    weak_tags: [],
    weak_cards: [],
  }));

  let studyCalls = [];
  let sendCalls = 0;
  let draft = "/study";
  let paletteOpen = false;

  let view;
  const renderComposer = () =>
    h(
      MemoryRouter,
      { initialEntries: ["/chat/12"] },
      h(Composer, {
        input: draft,
        put: (next) => {
          draft = next;
        },
        role: null,
        selectRole() {},
        palette: paletteOpen,
        togglePalette: (next) => {
          paletteOpen = next;
        },
        start() {},
        open() {},
        send: () => {
          sendCalls += 1;
        },
        disabled: false,
        running: false,
        interrupt() {},
        canRepoScan: true,
        onOpenStudyPane: (opts) => {
          studyCalls.push(opts);
        },
      }),
    );

  await act(async () => {
    view = create(renderComposer());
    await new Promise((r) => setTimeout(r, 20));
  });

  // 1) Typing /study + Enter invokes onOpenStudyPane with 0ms latency and ZERO send() calls
  const textarea = view.root.findByType("textarea");
  await act(async () => {
    textarea.props.onKeyDown({ key: "Enter", shiftKey: false, nativeEvent: {}, preventDefault() {} });
  });
  assert.equal(sendCalls, 0, "/study must NOT send a chat turn");
  assert.equal(studyCalls.length, 1);
  assert.equal(studyCalls[0].tab, "read");
  assert.equal(draft, "", "/study slash text must clear on summon");
  await act(async () => view.unmount());

  // 2) SkillLauncherPopover renders due SRS button and invokes srs/due summon
  studyCalls = [];
  let popView;
  await act(async () => {
    popView = create(
      h(
        MemoryRouter,
        { initialEntries: ["/chat/12"] },
        h(SkillLauncherPopover, {
          open: true,
          query: "",
          skills: BUILTIN_SKILLS,
          activeIndex: 0,
          onActiveIndexChange() {},
          onSelectSkill() {},
          onOpenStudyPane: (opts) => studyCalls.push(opts),
          showStudySummon: true,
          onClose() {},
        }),
      ),
    );
    await new Promise((r) => setTimeout(r, 20));
  });

  const dueBtn = popView.root.findByProps({ "data-testid": "composer-tool-study-due" });
  assert.match(textOf(dueBtn), /抽查 12/);
  await act(async () => dueBtn.props.onClick());
  assert.deepEqual(studyCalls, [{ tab: "srs", srsFilter: "due" }]);
  await act(async () => popView.unmount());
});

test("LibraryHome renders CurriculumResumeStrip from single /library/summary and Materials has first-class 系统精讲 tab", async (t) => {
  installDomEnv(t);
  t.mock.method(knowledgeApi, "getSummary", async () => ({
    counts_by_kind: { uploaded_file: 3, library_note: 5, library_question: 20, library_interview_set: 1, project_dossier: 2, jd_source: 1 },
    total_ready: 32,
  }));
  const requested = [];
  t.mock.method(api, "get", async (reqPath) => {
    requested.push(reqPath);
    if (reqPath === "/library/summary") {
      return {
        counts: {
          memory: 4,
          core_memory: 2,
          projects: 2,
          questions: 20,
          wrong_questions: 3,
          admitted_notes: 1,
          interview_sets: 1,
          notes: 2,
          study_notes: 5,
          curriculum_lessons: 33,
          podcasts_previewable: 1,
          materials: 6,
          history: 2,
        },
        curriculum: {
          total_lessons: 33,
          mastered_lessons: 2,
          in_progress_lessons: 1,
          due_cards: 419,
          weak_cards: 4,
          next_lesson_id: 99,
          next_lesson_title: "第 0 讲 · 00 · 2027年2月上海 AI Agent 社招总作战计划",
          next_lesson_order_no: 0,
          last_study_session_id: 12,
        },
        recent_note_titles: ["RAG 调优"],
        audio_capabilities: { tts_configured: true, asr_configured: false },
        podcasts: { episodes: [], playlists: [] },
      };
    }
    return { items: [] };
  });

  const client = createAppQueryClient();
  let libView;
  await act(async () => {
    libView = create(
      h(
        MemoryRouter,
        { initialEntries: ["/library"] },
        h(
          AppQueryProvider,
          { scopeKey: "u1:curr", client },
          h(Routes, null, h(Route, { path: "/library/:section?", element: h(Library) })),
        ),
      ),
    );
    await new Promise((r) => setTimeout(r, 30));
  });

  assert.deepEqual(requested, ["/library/summary"], "LibraryHome stays a single aggregated GET");
  const strip = libView.root.findByProps({ "data-testid": "library-curriculum-resume-strip" });
  const stripTxt = textOf(strip);
  assert.match(stripTxt, /系统精讲/);
  assert.match(stripTxt, /2\/33 讲/);
  assert.match(stripTxt, /到期抽查 · 419/);
  assert.doesNotMatch(stripTxt, /第 0 讲 · 00 ·/, "Duplicated lesson prefix must be stripped");
  const openTabLink = libView.root.findByProps({ "data-testid": "library-curriculum-open-tab" });
  const resumeSub = libView.root.findByProps({ id: "cp-bento-curriculum-resume-sub" });
  assert.equal(openTabLink.props["aria-describedby"], "cp-bento-curriculum-resume-sub");
  assert.match(textOf(resumeSub), /继续第 0 讲 · 2027年2月上海 AI Agent 社招总作战计划/);
  assert.match(textOf(libView.root.findByProps({ "data-testid": "bento-asset-docs" })), /PDF · Markdown · 讲义/);
  assert.match(textOf(libView.root.findByProps({ className: "cp-bento-memory-pill-desktop" })), /4 条有效 · 2 条核心置顶/);
  assert.match(textOf(libView.root.findByProps({ className: "cp-bento-memory-pill-mobile" })), /4 条 · 2 置顶/);
  await act(async () => libView.unmount());

  // Materials first-class ?tab=curriculum panel
  t.mock.method(curriculumApi, "listLessons", async () => ({
    items: [
      {
        id: 99,
        title: "第 0 讲 · 00 · 2027年2月上海 AI Agent 社招总作战计划",
        order_no: 0,
        mastery_status: "IN_PROGRESS",
        due_cards_count: 14,
        total_cards_count: 20,
        last_study_session_id: 12,
      },
    ],
    total_due_cards: 14,
  }));
  t.mock.method(curriculumApi, "getProgress", async () => ({
    summary: {
      total_lessons: 1,
      mastered_lessons: 0,
      in_progress_lessons: 1,
      unstarted_lessons: 0,
      completion_rate: 0,
      total_cards: 20,
      active_cards: 20,
      due_cards: 14,
      mastered_cards: 0,
      weak_cards_count: 2,
    },
    lessons: [],
    weak_tags: [],
    weak_cards: [],
  }));

  let matView;
  await act(async () => {
    matView = create(
      h(
        MemoryRouter,
        { initialEntries: ["/library/materials?tab=curriculum"] },
        h(Routes, null, h(Route, { path: "/library/materials", element: h(Materials) })),
      ),
    );
    await new Promise((r) => setTimeout(r, 30));
  });
  assert.equal(matView.root.findAllByProps({ "data-testid": "materials-tab-curriculum" }).length, 1);
  const panel = matView.root.findByProps({ "data-testid": "materials-curriculum-panel" });
  const panelTxt = textOf(panel);
  assert.match(panelTxt, /0\s*\/\s*1 讲/);
  assert.match(panelTxt, /今日到期抽查 · 14/);
  assert.match(panelTxt, /2027年2月上海 AI Agent 社招总作战计划/);
  assert.doesNotMatch(panelTxt, /第 0 讲 · 00 ·/);
  await act(async () => matView.unmount());
});

test("Static architecture guards: ChatHeroStudyCapsule retired, Bento equal-height alignment & session-safe study navigation", async () => {
  const chatWorkspace = await readFile(new URL("../src/interview/chat/ChatWorkspace.tsx", import.meta.url), "utf8");
  const chatAux = await readFile(new URL("../src/interview/chat/ChatWorkspaceAux.tsx", import.meta.url), "utf8");
  const bentoCss = await readFile(new URL("../src/interview/library/library-v3-bento.css", import.meta.url), "utf8");
  const effectsTs = await readFile(new URL("../src/interview/chat/useRetestAndClientEffects.ts", import.meta.url), "utf8");

  assert.doesNotMatch(chatWorkspace, /ChatHeroStudyCapsule/);
  assert.doesNotMatch(chatAux, /hero-study-capsule/);
  assert.match(bentoCss, /\.cp-bento-card\s*\{[\s\S]{0,220}height:\s*100%/);
  assert.match(bentoCss, /\.cp-bento-card-top\s*\{[\s\S]{0,160}flex:\s*1 1 auto/);
  assert.match(bentoCss, /\.cp-bento-card-foot\s*\{[\s\S]{0,160}margin-top:\s*auto/);
  assert.match(effectsTs, /\/chat\/\$\{h\.sessionId\}/);
});
