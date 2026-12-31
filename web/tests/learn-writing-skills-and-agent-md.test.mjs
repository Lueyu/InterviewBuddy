import assert from "node:assert/strict";
import test from "node:test";
import React from "react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import renderer, { act } from "react-test-renderer";
import { setLocale } from "../src/i18n.ts";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import {
  authoredSkillToBuiltinSpec,
  BUILTIN_SKILLS,
  mergeCoreAndPackSkills,
} from "../src/interview/chat/builtinSkills.ts";
import { SkillLauncherPopover } from "../src/interview/chat/SkillLauncherPopover.tsx";
import InterviewSettings from "../src/interview/InterviewSettings.tsx";
import { AppStateProvider } from "../src/components/AppState.tsx";

const h = React.createElement;
const { create } = renderer;

function makeStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    clear: () => map.clear(),
  };
}

function setupDom() {
  const prevWindow = globalThis.window;
  const prevLocal = globalThis.localStorage;
  const prevSession = globalThis.sessionStorage;
  const prevFetch = globalThis.fetch;
  const prevDoc = globalThis.document;
  const localStorage = makeStorage();
  const sessionStorage = makeStorage();
  const listeners = new Map();
  globalThis.localStorage = localStorage;
  globalThis.sessionStorage = sessionStorage;
  globalThis.window = {
    localStorage,
    sessionStorage,
    location: { origin: "http://localhost", pathname: "/settings", search: "?tab=agent", hash: "" },
    innerWidth: 1440,
    innerHeight: 900,
    matchMedia: () => ({
      matches: false,
      addEventListener() {},
      removeEventListener() {},
      addListener() {},
      removeListener() {},
    }),
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
      listeners.get(type)?.delete(fn);
    },
    dispatchEvent(evt) {
      for (const fn of listeners.get(evt?.type) || []) fn(evt);
      return true;
    },
  };
  globalThis.document = {
    activeElement: null,
    documentElement: { dataset: {}, setAttribute() {}, removeAttribute() {}, getAttribute: () => null },
    querySelector: () => null,
    addEventListener() {},
    removeEventListener() {},
  };
  return () => {
    globalThis.window = prevWindow;
    globalThis.localStorage = prevLocal;
    globalThis.sessionStorage = prevSession;
    globalThis.fetch = prevFetch;
    globalThis.document = prevDoc;
  };
}

function textContent(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textContent).join("");
  return (node.children || []).map(textContent).join("");
}

test("SkillLauncherPopover groups /learn, /writing-skills, and workspace custom skills in display order with Manage link", async () => {
  const teardown = setupDom();
  setLocale("zh-CN");
  const wsSkill = authoredSkillToBuiltinSpec({
    name: "kv-cache-drill",
    title: "KV-Cache 深挖拷打",
    description: "针对前缀冻结与动态尾注的三层反例追问",
    command: "/kv-cache-drill",
  });
  const merged = mergeCoreAndPackSkills(BUILTIN_SKILLS, [], [wsSkill]);
  assert.equal(merged[merged.length - 1].id, "kv-cache-drill");
  assert.equal(merged[merged.length - 2].id, "pack");
  assert.equal(merged[merged.length - 3].id, "writing-skills");
  assert.equal(merged[merged.length - 4].id, "learn");

  // Workspace override of a built-in skill moves cleanly to the workspace group tail (matches popover visual order)
  const overrideGrill = authoredSkillToBuiltinSpec({
    name: "grill",
    title: "自定义拷打",
    description: "覆盖默认拷打",
    command: "/grill",
  });
  const mergedOverride = mergeCoreAndPackSkills(BUILTIN_SKILLS, [], [overrideGrill]);
  assert.equal(mergedOverride[mergedOverride.length - 1].id, "grill");
  assert.equal(mergedOverride[mergedOverride.length - 1].category, "workspace");

  // Slash token regex supports hyphenated ASCII and CJK without matching ASCII punctuation range
  const slashRe = /^\/([a-z0-9_\u4e00-\u9fff-]*)$/i;
  assert.equal(slashRe.test("/writing-skills"), true);
  assert.equal(slashRe.test("/kv-cache-drill"), true);
  assert.equal(slashRe.test("/精讲"), true);
  assert.equal(slashRe.test("/面经"), true);
  assert.equal(slashRe.test("/a~b"), false);
  assert.equal(slashRe.test("/a{b"), false);

  let selectedId = null;
  const router = createMemoryRouter(
    [
      {
        path: "/",
        element: h(SkillLauncherPopover, {
          open: true,
          query: "",
          skills: merged,
          activeIndex: 0,
          onActiveIndexChange() {},
          onSelectSkill: (sk) => {
            selectedId = sk.id;
          },
          onClose() {},
          showStudySummon: false,
        }),
      },
      { path: "/settings", element: h("div", null, "Settings") },
    ],
    { initialEntries: ["/"] },
  );

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 30));
    });
    const txt = textContent(view.toJSON());
    assert.match(txt, /沉淀与定制/);
    assert.match(txt, /\/learn/);
    assert.match(txt, /\/writing-skills/);
    assert.match(txt, /工作区自定义技能/);
    assert.match(txt, /KV-Cache 深挖拷打/);

    assert.ok(
      view.root.findAllByProps({ "data-testid": "skill-popover-manage-link" }).length >= 1,
    );
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-tool-kv-cache-drill" }).props.onClick();
    });
    assert.equal(selectedId, "kv-cache-drill");
  } finally {
    if (view) await act(async () => view.unmount());
    teardown();
  }
});

test("Settings ?tab=agent renders editable agent.md, saves, undoes, and expands/edits workspace skills", async () => {
  const teardown = setupDom();
  setLocale("zh-CN");
  let savedPayloads = [];
  let deletedNames = [];

  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    const method = (options.method || "GET").toUpperCase();
    if (path.endsWith("/settings/overview")) {
      return Response.json({
        account: { display_name: "Lueyu", email: "lueyu@example.com" },
        workspace: { id: 1, name: "Personal", slug: "personal", is_demo: false, pack_id: "ai-engineering" },
        counts: { memory: 2 },
      });
    }
    if (path.endsWith("/settings/web-search") && method === "GET") {
      return Response.json({
        enabled: true,
        provider_configured: true,
        active_provider: "bocha",
        spend_fuse_tripped: false,
        effective_enabled: true,
        is_demo: false,
        limits: { max_calls_per_turn: 2, per_minute: 5, daily: 30, max_snippet_chars: 650 },
      });
    }
    if (path.endsWith("/settings/agent-md") && method === "GET") {
      return Response.json({
        path: "agent.md",
        exists: true,
        content: "## 对内讲解风格\n- 先给直觉类比\n\n## 对外考场标尺\n- 严守量化与源码边界。",
        version: 2,
        char_count: 42,
        max_chars: 600,
        explain_style: ["先给直觉类比"],
        exam_rubric: ["严守量化与源码边界。"],
        default_template: "## 对内讲解风格\n- 默认模板",
        readonly: false,
      });
    }
    if (path.endsWith("/settings/agent-md") && method === "PUT") {
      const body = JSON.parse(String(options.body));
      savedPayloads.push(body);
      return Response.json({
        path: "agent.md",
        exists: true,
        content: body.content,
        version: 3,
        char_count: body.content.length,
        max_chars: 600,
        explain_style: ["先给 3 行对比表"],
        exam_rubric: ["严守量化与源码边界。"],
        audit_id: 77,
        readonly: false,
      });
    }
    if (path.endsWith("/settings/agent-md/undo") && method === "POST") {
      return Response.json({
        path: "agent.md",
        exists: true,
        content: "## 对内讲解风格\n- 先给直觉类比\n\n## 对外考场标尺\n- 严守量化与源码边界。",
        version: 4,
        char_count: 42,
        max_chars: 600,
        explain_style: ["先给直觉类比"],
        exam_rubric: ["严守量化与源码边界。"],
        default_template: "## 对内讲解风格\n- 默认模板",
        readonly: false,
      });
    }
    if (path.endsWith("/settings/authored-skills") && method === "GET") {
      return Response.json({
        readonly: false,
        items: [
          {
            name: "kv-cache-drill",
            file_path: "skills/kv-cache-drill.md",
            title: "KV-Cache 深挖拷打",
            description: "当讨论前缀缓存命中率时触发",
            command: "/kv-cache-drill",
            tags: ["agent"],
            version: 1,
            content: "---\nname: kv-cache-drill\ndescription: 当讨论前缀缓存命中率时触发\n---\n\n# Body\n",
          },
        ],
      });
    }
    if (path.includes("/settings/authored-skills/kv-cache-drill") && method === "DELETE") {
      deletedNames.push("kv-cache-drill");
      return Response.json({ ok: true, deleted: "skills/kv-cache-drill.md" });
    }
    return Response.json({});
  };

  const router = createMemoryRouter(
    [
      {
        path: "/settings",
        element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewSettings))),
      },
      { path: "/chat", element: h("div", null, "Chat") },
    ],
    { initialEntries: ["/settings?tab=agent"] },
  );

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 30));
    });
    const ta = view.root.findByProps({ "data-testid": "settings-agent-md-textarea" });
    assert.match(ta.props.value, /先给直觉类比/);

    const nextMd = "## 对内讲解风格\n- 先给 3 行对比表\n\n## 对外考场标尺\n- 严守量化与源码边界。";
    await act(async () => {
      ta.props.onChange({ target: { value: nextMd } });
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "settings-agent-md-save-btn" }).props.onClick();
    });
    assert.equal(savedPayloads.length, 1);
    assert.equal(savedPayloads[0].content, nextMd);
    assert.equal(savedPayloads[0].expected_version, 2);

    // Undo button appears after save
    const undoBtn = view.root.findByProps({ "data-testid": "settings-agent-md-undo-btn" });
    await act(async () => {
      undoBtn.props.onClick();
    });
    assert.match(
      view.root.findByProps({ "data-testid": "settings-agent-md-textarea" }).props.value,
      /先给直觉类比/,
    );

    // Expand workspace skill row inline and delete with inline confirm (no nested modal)
    const rowWrap = view.root.findByProps({ "data-testid": "authored-skill-row-kv-cache-drill" });
    await act(async () => {
      rowWrap.findByType("button").props.onClick();
    });
    assert.equal(
      view.root.findAllByProps({ "data-testid": "authored-skill-editor-kv-cache-drill" }).length,
      1,
    );
    await act(async () => {
      view.root.findByProps({ "data-testid": "authored-skill-delete-kv-cache-drill" }).props.onClick();
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "authored-skill-delete-confirm-kv-cache-drill" }).props.onClick();
    });
    assert.deepEqual(deletedNames, ["kv-cache-drill"]);
  } finally {
    if (view) await act(async () => view.unmount());
    teardown();
  }
});
