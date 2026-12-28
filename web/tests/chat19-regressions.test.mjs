import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { createMemoryRouter, MemoryRouter, RouterProvider } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { getLocale, setLocale } from "../src/i18n.ts";
import ChatWorkspace from "../src/interview/chat/ChatWorkspace.tsx";
import { ModelPickerButton, inferModelCapabilities } from "../src/interview/chat/ModelPickerButton.tsx";
import { SessionInterviewChecklistBar } from "../src/interview/chat/SessionInterviewChecklistBar.tsx";
import { UnifiedProse } from "../src/interview/kit/UnifiedProse.tsx";

function textContent(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textContent).join(" ");
  if (typeof node === "object" && "children" in node) return textContent(node.children);
  return "";
}

function createMemoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem(key) {
      return map.has(key) ? map.get(key) : null;
    },
    setItem(key, value) {
      map.set(key, String(value));
    },
    removeItem(key) {
      map.delete(key);
    },
    clear() {
      map.clear();
    },
  };
}

function setupBrowserEnv(initialStorage = {}) {
  const previousLocale = getLocale();
  const prevDescriptors = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
    sessionStorage: Object.getOwnPropertyDescriptor(globalThis, "sessionStorage"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
    navigator: Object.getOwnPropertyDescriptor(globalThis, "navigator"),
  };

  const localStorage = createMemoryStorage(initialStorage);
  const sessionStorage = createMemoryStorage();
  let clipboardText = "";
  const mockNavigator = {
    language: "zh-CN",
    languages: ["zh-CN"],
    clipboard: {
      writeText: async (txt) => {
        clipboardText = String(txt);
      },
    },
  };

  const viewport = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
    navigator: mockNavigator,
    matchMedia: () => Object.assign(new EventTarget(), { matches: false }),
  });

  Object.defineProperty(globalThis, "window", { value: viewport, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "navigator", { value: mockNavigator, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", {
    value: {
      activeElement: null,
      documentElement: { dataset: {} },
    },
    configurable: true,
    writable: true,
  });

  return {
    getClipboardText: () => clipboardText,
    cleanup() {
      setLocale(previousLocale);
      for (const [key, desc] of Object.entries(prevDescriptors)) {
        if (desc) Object.defineProperty(globalThis, key, desc);
        else delete globalThis[key];
      }
    },
  };
}

test("UnifiedProse strips paired, single-bar, ASCII-bar, and unclosed streaming DSML markup", async () => {
  const env = setupBrowserEnv({ "interviewbuddy.locale": "zh-CN" });
  setLocale("zh-CN");
  const dsmlSample = [
    "这是核心结论。",
    '<｜｜DSML｜｜function_calls><｜｜DSML｜｜invoke name="render_diagram"></｜｜DSML｜｜invoke></｜｜DSML｜｜function_calls>',
    '<｜DSML｜tool_calls><｜DSML｜invoke name="render_table"></｜DSML｜invoke></｜DSML｜tool_calls>',
    '<|DSML|invoke name="render_micro_check"><|DSML|parameter name="title">unfinished',
  ].join("\n");

  let proseView;
  try {
    await act(async () => {
      proseView = create(h(UnifiedProse, { text: dsmlSample, streaming: true }));
    });
    const proseOut = textContent(proseView.toJSON());
    assert.match(proseOut, /这是核心结论/);
    assert.ok(!proseOut.includes("DSML"));
    assert.ok(!proseOut.includes("function_calls"));
  } finally {
    if (proseView) await act(async () => proseView.unmount());
    env.cleanup();
  }
});

test("manual choice and agent event survive catalogue refresh without leaking to another chat", async () => {
  const env = setupBrowserEnv();
  const models = ["history", "manual", "agent", "default"].map(model => ({
    id: "gateway::" + model, model, provider_id: "gateway", has_key: true,
  }));
  globalThis.fetch = async () => Response.json({ models, default_model_id: models[3].id });
  let picked = null;
  let view;
  const render = (sessionId, sessionModelId) => h(MemoryRouter, null, h(ModelPickerButton, {
    sessionId, sessionModelId, selectedModel: picked, onSelectModel: m => { picked = m; },
  }));
  try {
    await act(async () => { view = create(render(9, models[0].id)); });
    assert.equal(picked?.id, models[0].id);
    await act(async () => view.root.findByProps({ "data-testid": "composer-model-picker" }).props.onClick());
    await act(async () => view.root.findByProps({ "data-testid": "model-option-" + models[1].id }).props.onClick());
    await act(async () => view.update(render(9, models[0].id)));
    await act(async () => { window.dispatchEvent(new Event("interview-context-changed")); });
    assert.equal(picked?.id, models[1].id);
    await act(async () => {
      window.dispatchEvent(new CustomEvent("cp-chat-model-updated", { detail: { modelId: models[2].id } }));
    });
    assert.equal(picked?.id, models[2].id);
    await act(async () => view.update(render(9, "local::deleted::old")));
    assert.equal(picked?.id, models[2].id);
    await act(async () => view.update(render(10, null)));
    assert.equal(picked?.id, models[3].id);
    await act(async () => view.update(render(9, models[0].id)));
    assert.equal(picked?.id, models[2].id);
    await act(async () => view.update(render(undefined, null)));
    assert.equal(picked?.id, models[3].id);
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("a failed registry request is visible and never starts a legacy settings read", async () => {
  const env = setupBrowserEnv();
  const calls = [];
  globalThis.fetch = async (url) => {
    calls.push(new URL(String(url)).pathname);
    throw new TypeError("Load request cancelled");
  };
  let view;
  try {
    await act(async () => {
      view = create(h(MemoryRouter, null, h(ModelPickerButton, {
        selectedModel: null, onSelectModel: () => assert.fail("do not reset the selection"),
      })));
    });
    await act(async () => new Promise(resolve => setTimeout(resolve, 30)));
    assert.equal(calls.length, 1);
    assert.match(calls[0], /\/settings\/models$/);
    await act(async () => view.root.findByProps({ "data-testid": "composer-model-picker" }).props.onClick());
    assert.match(textContent(view.toJSON()), /模型列表读取失败|Could not load models/);
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("history only restores unique model references, never the first of multiple providers", async () => {
  const env = setupBrowserEnv();
  const models = ["a", "b"].map(provider_id => ({
    id: "local::" + provider_id + "::shared", model: "shared", provider_id, has_key: true,
  }));
  models.push({ id: "a::shared", model: "shared", provider_id: "a", has_key: true });
  models.push({ id: "local::a::unique", model: "unique", provider_id: "a", has_key: true });
  globalThis.fetch = async () => Response.json({ models, default_model_id: models[0].id });
  let view;
  let picked = null;
  const render = sessionModelId => h(MemoryRouter, null, h(ModelPickerButton, {
    sessionId: 9, sessionModelId, selectedModel: picked, onSelectModel: m => { picked = m; },
  }));
  try {
    await act(async () => { view = create(render("b::shared")); });
    assert.equal(picked?.id, models[1].id);
    await act(async () => view.update(render("a::shared")));
    assert.equal(picked?.id, "a::shared");
    await act(async () => view.update(render("unique")));
    assert.equal(picked?.id, "local::a::unique");
    await act(async () => view.update(render("shared")));
    assert.equal(picked, null);
    await act(async () => view.update(render("local::a::shared")));
    assert.equal(picked?.id, models[0].id);
    await act(async () => view.update(render("local::deleted::shared")));
    assert.equal(picked, null);
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("the composer identifies a namespaced model in a narrow trigger and keeps the full route accessible", async () => {
  const env = setupBrowserEnv();
  const model = "channel/deepseek-v4.1-flash";
  const entry = {
    id: "custom::" + model, model, label: "Custom endpoint · " + model, provider: "custom",
    enabled: true, has_key: true, capabilities: inferModelCapabilities(model),
  };
  globalThis.fetch = async () => Response.json({ models: [entry] });
  let view;
  try {
    for (const matches of [true, false]) {
      window.matchMedia = () => Object.assign(new EventTarget(), { matches });
      await act(async () => {
        view = create(h(MemoryRouter, null, h(ModelPickerButton, {
          selectedModel: entry, onSelectModel: () => {},
        })));
      });
      const trigger = view.root.findByProps({ "data-testid": "composer-model-picker" });
      const visible = trigger.findByProps({ className: "cp-model-picker-label" });
      assert.deepEqual(visible.children, ["deepseek-v4.1-flash"]);
      assert.ok(trigger.props["aria-label"].includes(model));
      assert.ok(trigger.props.title.includes(model));
      await act(async () => view.unmount());
      view = null;
    }
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("inferModelCapabilities and ModelPickerButton recognize kimi-k3.1-pro vision even with stale false flags", async () => {
  const env = setupBrowserEnv({ "interviewbuddy.locale": "zh-CN" });
  setLocale("zh-CN");
  assert.equal(inferModelCapabilities("kimi-k3.1-pro").vision, true);
  assert.equal(inferModelCapabilities("kimi-k2.5").vision, true);
  assert.equal(inferModelCapabilities("kimi-vl").vision, true);
  assert.equal(inferModelCapabilities("deepseek-chat").vision, false);

  globalThis.fetch = async (url) => {
    const path = new URL(url, "http://localhost").pathname;
    if (path.endsWith("/settings/models")) {
      return Response.json({
        default_model_id: "gateway::deepseek-v4-flash",
        models: [
          {
            id: "gateway::deepseek-v4-flash",
            model: "deepseek-v4-flash",
            label: "DeepSeek Flash",
            enabled: true,
            has_key: true,
            capabilities: { vision: false, native_pdf: false, reasoning: false },
          },
          {
            id: "gateway::kimi-k3.1-pro",
            model: "kimi-k3.1-pro",
            label: "Kimi K3.1 Pro",
            enabled: true,
            has_key: true,
            capabilities: { vision: false, native_pdf: false, reasoning: false },
          },
        ],
      });
    }
    return Response.json({});
  };

  let picked = null;
  let view;
  try {
    await act(async () => {
      view = create(
        h(
          MemoryRouter,
          null,
          h(ModelPickerButton, {
            selectedModel: null,
            onSelectModel: (m) => {
              picked = m;
            },
          }),
        ),
      );
    });
    // Wait for async fetch
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    const trigger = view.root.findByProps({ "data-testid": "composer-model-picker" });
    await act(async () => {
      trigger.props.onClick();
    });
    const menuText = textContent(view.toJSON());
    assert.match(menuText, /Kimi K3\.1 Pro/);
    assert.match(menuText, /视觉/);

    const kimiItem = view.root.findByProps({ "data-testid": "model-option-gateway::kimi-k3.1-pro" });
    await act(async () => {
      kimiItem.props.onClick();
    });
    assert.equal(picked?.id, "gateway::kimi-k3.1-pro");
    assert.equal(picked?.capabilities?.vision, true);
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("SessionInterviewChecklistBar shows neutral OCR label and post-import quick actions", async () => {
  const env = setupBrowserEnv({ "interviewbuddy.locale": "zh-CN" });
  setLocale("zh-CN");
  let startedGrill = 0;
  let startedMock = 0;
  let view;
  try {
    await act(async () => {
      view = create(
        h(SessionInterviewChecklistBar, {
          staging: {
            import_id: 4,
            source_label: "微信图片_面经.jpg",
            parse_mode: "ocr_fallback",
            just_imported: true,
            active_index: 0,
            show_commit_card: false,
            items: [
              {
                item_id: 21,
                order_no: 1,
                title: "项目介绍和深挖",
                suggested_skill_key: "agent",
                teach_status: "pending",
                selected_to_save: true,
                is_duplicate_of: null,
                saved_question_id: null,
              },
              {
                item_id: 22,
                order_no: 2,
                title: "口述算法题",
                suggested_skill_key: "backend",
                teach_status: "pending",
                selected_to_save: true,
                is_duplicate_of: null,
                saved_question_id: null,
              },
            ],
          },
          onSelectQuestion: () => {},
          onOpenCommitCard: () => {},
          onStartGrill: () => {
            startedGrill += 1;
          },
          onStartMock: () => {
            startedMock += 1;
          },
        }),
      );
    });
    const txt = textContent(view.toJSON());
    assert.ok(!txt.includes("自动降级"), "Must never label OCR as 自动降级");
    assert.match(txt, /OCR 文字识别/);
    assert.match(txt, /精讲第 1 题/);

    const quickRow = view.root.findByProps({ "data-testid": "checklist-post-import-actions" });
    const quickButtons = quickRow.findAll((n) => n.type === "button");
    const grillBtn = quickButtons.find((b) => textContent(b).includes("/grill"));
    const mockBtn = quickButtons.find((b) => textContent(b).includes("模拟面试"));
    assert.ok(grillBtn && mockBtn, "Post-import quick actions must include /grill and mock interview");
    await act(async () => {
      grillBtn.props.onClick();
      mockBtn.props.onClick();
    });
    assert.equal(startedGrill, 1);
    assert.equal(startedMock, 1);
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("ChatWorkspace renders ocr_fallback chip, strips DSML in prose/Copy, positions visual blocks cleanly, and forwards model_id", async () => {
  const env = setupBrowserEnv({ "interviewbuddy.locale": "zh-CN" });
  setLocale("zh-CN");
  const sentBodies = [];

  const sessionPayload = {
    id: 19,
    title: "AI Agent 面试复盘",
    status: "active",
    active_mode: "free",
    context: {
      active_model_id: "gateway::kimi-k3.1-pro",
      interview_import: {
        import_id: 4,
        source_label: "微信图片_面经.jpg",
        parse_mode: "ocr_fallback",
        just_imported: true,
        active_index: 0,
        show_commit_card: false,
        items: [
          {
            item_id: 21,
            order_no: 1,
            title: "项目介绍和深挖",
            suggested_skill_key: "agent",
            teach_status: "teaching",
            selected_to_save: true,
            is_duplicate_of: null,
            saved_question_id: null,
          },
          {
            item_id: 22,
            order_no: 2,
            title: "口述算法题",
            suggested_skill_key: "backend",
            teach_status: "pending",
            selected_to_save: true,
            is_duplicate_of: null,
            saved_question_id: null,
          },
        ],
      },
    },
    messages: [
      {
        id: 65,
        role: "user",
        request_id: "req-65",
        content: "导入面经",
        status: "completed",
        attachments: [
          { name: "微信图片_面经.jpg", kind: "image", mode: "ocr_fallback" },
          { name: "failed.png", kind: "image", mode: "vision_failed" },
          { name: "board.jpg", kind: "image", mode: "pending" },
          { name: "board.png", kind: "image", mode: "vision" },
        ],
      },
      {
        id: 72,
        role: "assistant",
        request_id: "req-72",
        agent_role: "coach",
        status: "completed",
        content:
          '这张图里最关键的一层是 L5「评测兜底」。\n<｜｜DSML｜｜function_calls><｜｜DSML｜｜invoke name="render_micro_check"></｜｜DSML｜｜invoke></｜｜DSML｜｜function_calls>',
        blocks: [
          {
            id: "b-diag",
            type: "diagram",
            kind: "layered_architecture",
            basis: "teaching",
            title: "防先验知识污染五层架构",
            summary: "五层隔离与评测兜底",
            layers: [
              {
                level: "L5",
                label: "评测兜底",
                tone: "accent",
                nodes: [{ label: "Gate", detail: "回归校验" }],
              },
            ],
            edges: [],
            sources: [],
          },
          {
            id: "b-check",
            type: "micro_check",
            title: "30 秒自测",
            summary: "检验理解",
            kind: "single_choice",
            prompt: "核心作用是什么？",
            options: ["防止模型幻觉覆盖上下文", "增加延时"],
            answer_index: 0,
            explanation: "隔离先验知识并做兜底校验。",
          },
        ],
        sources: [],
      },
    ],
  };

  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url, "http://localhost").pathname;
    if (path.endsWith("/settings/models")) {
      return Response.json({
        default_model_id: "gateway::deepseek-v4-flash",
        models: [
          {
            id: "gateway::deepseek-v4-flash",
            model: "deepseek-v4-flash",
            label: "DeepSeek Flash",
            enabled: true,
            has_key: true,
          },
          {
            id: "gateway::kimi-k3.1-pro",
            model: "kimi-k3.1-pro",
            label: "Kimi K3.1 Pro",
            enabled: true,
            has_key: true,
          },
        ],
      });
    }
    if (path.endsWith("/study/sessions/19/messages") && options.method === "POST") {
      sentBodies.push(JSON.parse(options.body));
      return Response.json({ status: "completed", assistant_message_id: 73 });
    }
    if (path.endsWith("/study/sessions/19/import-staging") && options.method === "PATCH") {
      return Response.json({ staging: sessionPayload.context.interview_import });
    }
    if (path.endsWith("/study/sessions/19/note-jobs")) {
      return Response.json({
        items: [
          { id: 75, request_id: "session-note-19-v1-m2", status: "SUCCEEDED", note_id: 984 },
        ],
        session_summary: {
          has_note: true,
          note_id: 984,
          note_title: "视觉识别复盘",
          version_id: 1,
          active_message_count: 2,
          covered_message_count: 2,
          new_message_count: 0,
          new_turn_count: 0,
          can_organize: true,
        },
      });
    }
    if (path.endsWith("/study/sessions/19")) {
      return Response.json(sessionPayload);
    }
    if (path.endsWith("/study/sessions")) {
      return Response.json({ items: [sessionPayload] });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      { path: "/chat", element: h(ChatWorkspace) },
      { path: "/chat/:sessionId", element: h(ChatWorkspace) },
    ],
    { initialEntries: ["/chat/19"] },
  );

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 40));
    });

    const noteBtn = view.root.findByProps({ "data-testid": "session-header-note-btn" });
    assert.match(textContent(noteBtn), /查看笔记|View Notes/);
    assert.equal(view.root.findAllByProps({ className: "ia-chat-note" }).length, 0);

    // 1. User attachment chip shows OCR (never "Doc") for mode === "ocr_fallback"
    const attachStrip = view.root.findByProps({ "data-testid": "user-message-attachments" });
    const attachText = textContent(attachStrip);
    assert.match(attachText, /OCR/);
    assert.match(attachText, /识别失败|Read failed/);
    assert.match(attachText, /图片|Image/);
    assert.match(attachText, /视觉识别|Vision/);
    assert.ok(!attachText.includes("Doc"), "ocr_fallback must not display Doc chip");

    // 2. DSML stripped from rendered assistant message
    const fullText = textContent(view.toJSON());
    assert.ok(!fullText.includes("DSML"));
    assert.ok(!fullText.includes("自动降级"));

    // 3. Visual block placement: diagram appears before prose, micro_check appears after prose, preserving data-block-type
    const serialized = JSON.stringify(view.toJSON());
    const diagPos = serialized.indexOf('"data-block-type":"diagram"');
    const prosePos = serialized.indexOf('"className":"ia-chat-prose"');
    const checkPos = serialized.indexOf('"data-block-type":"micro_check"');
    assert.ok(diagPos !== -1 && prosePos !== -1 && checkPos !== -1, "All block types and prose must render");
    assert.ok(diagPos < prosePos, "Primary diagram block must render before prose when referenced");
    assert.ok(prosePos < checkPos, "Interactive micro_check must remain below prose");

    // 4. Copy action copies DSML-free text
    const copyButtons = view.root.findAll(
      (n) => n.type === "button" && textContent(n).includes("复制") && n.props?.onClick,
    );
    if (copyButtons.length > 0) {
      await act(async () => {
        copyButtons[0].props.onClick();
      });
      assert.ok(!env.getClipboardText().includes("DSML"), "Copy must strip DSML");
      assert.match(env.getClipboardText(), /L5「评测兜底」/);
    }

    // 5. Clicking checklist Q2 pill forwards model_id === "gateway::kimi-k3.1-pro"
    const q2Pill = view.root.findByProps({ "data-question-order": 2 });
    await act(async () => {
      await q2Pill.props.onClick();
    });
    assert.ok(sentBodies.length >= 1, "Checklist click must send a message");
    assert.equal(sentBodies[0].model_id, "gateway::kimi-k3.1-pro");

    // 6. Composer send() also forwards model_id === "gateway::kimi-k3.1-pro"
    const textarea = view.root.findByProps({ "aria-label": "聊天输入" });
    await act(async () => {
      textarea.props.onChange({ target: { value: "继续深挖第 2 题的边界情况" } });
    });
    const form = view.root.findByProps({ className: "ia-chat-composer-box" });
    await act(async () => {
      await form.props.onSubmit({ preventDefault() {} });
    });
    assert.ok(sentBodies.length >= 2, "Composer submit must send a message");
    assert.equal(sentBodies[1].model_id, "gateway::kimi-k3.1-pro");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("ModelPickerButton preserves chosen kimi-k3.1-pro across new->sessionId transition before session loads", async () => {
  const env = setupBrowserEnv({ "interviewbuddy.locale": "zh-CN" });
  setLocale("zh-CN");

  globalThis.fetch = async (url) => {
    const path = new URL(url, "http://localhost").pathname;
    if (path.endsWith("/settings/models")) {
      return Response.json({
        default_model_id: "gateway::deepseek-chat",
        models: [
          {
            id: "gateway::deepseek-chat",
            model: "deepseek-chat",
            label: "deepseek-chat",
            enabled: true,
            has_key: true,
            capabilities: { vision: false, native_pdf: false, reasoning: false },
          },
          {
            id: "gateway::kimi-k3.1-pro",
            model: "kimi-k3.1-pro",
            label: "kimi-k3.1-pro",
            enabled: true,
            has_key: true,
            capabilities: { vision: true, native_pdf: true, reasoning: true },
          },
        ],
      });
    }
    return Response.json({});
  };

  let picked = null;
  let view;
  const renderPicker = (sessionId, sessionModelId) =>
    h(
      MemoryRouter,
      null,
      h(ModelPickerButton, {
        sessionId,
        sessionModelId,
        selectedModel: picked,
        onSelectModel: (m) => {
          picked = m;
        },
      }),
    );

  try {
    await act(async () => {
      view = create(renderPicker(undefined, null));
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(picked?.id, "gateway::deepseek-chat");

    // User explicitly switches to kimi-k3.1-pro on /chat
    const trigger = view.root.findByProps({ "data-testid": "composer-model-picker" });
    await act(async () => {
      trigger.props.onClick();
    });
    const kimiItem = view.root.findByProps({ "data-testid": "model-option-gateway::kimi-k3.1-pro" });
    await act(async () => {
      kimiItem.props.onClick();
    });
    assert.equal(picked?.id, "gateway::kimi-k3.1-pro");

    // Navigate to newly created session 99 while session detail is still loading (sessionModelId === null)
    await act(async () => {
      view.update(renderPicker(99, null));
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(picked?.id, "gateway::kimi-k3.1-pro", "Must not revert to default deepseek-chat during session load");

    await act(async () => {
      view.update(renderPicker(99, "gateway::kimi-k3.1-pro"));
    });
    await act(async () => {
      view.update(renderPicker(undefined, null));
    });
    assert.equal(picked?.id, "gateway::deepseek-chat", "a new chat must use the configured default");
    await act(async () => {
      view.update(renderPicker(99, "gateway::kimi-k3.1-pro"));
    });
    assert.equal(picked?.id, "gateway::kimi-k3.1-pro", "history keeps the model used in that chat");
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});
