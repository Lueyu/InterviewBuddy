import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { createMemoryRouter, MemoryRouter, RouterProvider } from "react-router-dom";
import { workspaceStorageKey } from "../src/api/client.ts";
import { AppQueryProvider } from "../src/query/client.tsx";
import { AppStateProvider } from "../src/components/AppState.tsx";
import { getLocale, setLocale } from "../src/i18n.ts";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import InterviewShell from "../src/interview/InterviewShell.tsx";
import {
  BUILTIN_SKILLS,
  FEATURED_EMPTY_SKILLS,
  getBuiltinSkill,
  matchPressureIntent,
} from "../src/interview/chat/builtinSkills.ts";
import ChatWorkspace from "../src/interview/chat/ChatWorkspace.tsx";
import { HoldToTalkButton } from "../src/interview/voice/HoldToTalkButton.tsx";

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
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    clear: () => map.clear(),
    _map: map,
  };
}

function makePointerDown(target) {
  const evt = new Event("pointerdown");
  Object.defineProperty(evt, "target", { value: target, configurable: true });
  return evt;
}

function setupEnv({ initialStorage = {} } = {}) {
  const prevLocale = getLocale();
  const prev = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
    sessionStorage: Object.getOwnPropertyDescriptor(globalThis, "sessionStorage"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
    navigator: Object.getOwnPropertyDescriptor(globalThis, "navigator"),
    MediaRecorder: Object.getOwnPropertyDescriptor(globalThis, "MediaRecorder"),
  };

  const localStorage = createMemoryStorage(initialStorage);
  const sessionStorage = createMemoryStorage();
  const docTarget = new EventTarget();
  const doc = Object.assign(docTarget, {
    activeElement: null,
    documentElement: { lang: "zh-CN", dataset: {} },
    querySelector: () => null,
  });
  const win = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
    navigator: { language: "zh-CN", languages: ["zh-CN"] },
    matchMedia: () => Object.assign(new EventTarget(), { matches: false }),
    getComputedStyle: () => ({ lineHeight: "22px", paddingTop: "4px", paddingBottom: "4px" }),
  });

  Object.defineProperty(globalThis, "window", { value: win, configurable: true, writable: true });
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: localStorage, configurable: true, writable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: sessionStorage, configurable: true, writable: true });

  return {
    win,
    doc,
    localStorage,
    cleanup() {
      setLocale(prevLocale);
      for (const [key, desc] of Object.entries(prev)) {
        if (desc) Object.defineProperty(globalThis, key, desc);
        else delete globalThis[key];
      }
    },
  };
}

const MODELS_REGISTRY_FIXTURE = {
  version: 2,
  default_model_id: "gemini::gemini-2.5-pro",
  fast_model_id: "gemini::gemini-2.5-flash",
  models: [
    {
      id: "gemini::gemini-2.5-pro",
      model: "gemini-2.5-pro",
      label: "Gemini 2.5 Pro",
      provider_id: "gemini",
      provider: "gemini",
      provider_name: "Google Gemini",
      enabled: true,
      has_key: true,
      capabilities: { vision: true, native_pdf: true, reasoning: true },
    },
    {
      id: "deepseek::deepseek-chat",
      model: "deepseek-chat",
      label: "DeepSeek Chat (V3)",
      provider_id: "deepseek",
      provider: "deepseek",
      provider_name: "DeepSeek",
      enabled: true,
      has_key: true,
      capabilities: { vision: false, native_pdf: false, reasoning: false },
    },
  ],
};

// ============================================================================
// 1. All 11 Built-in Skills, /grill Quick Params, & Payload Wiring
// ============================================================================

test("All 5 Core built-in skills render in bar launcher with zero clutter, mount /grill quick-params, and wire active_skill/skill_params/model_id", async () => {
  assert.equal(BUILTIN_SKILLS.length, 8);
  assert.deepEqual(
    BUILTIN_SKILLS.map((s) => s.id),
    ["exam", "grill", "mianjing", "review", "plan", "learn", "writing-skills", "pack"],
  );
  assert.deepEqual(
    FEATURED_EMPTY_SKILLS.map((s) => s.id),
    ["grill", "exam", "mianjing", "plan"],
  );
  assert.equal(getBuiltinSkill("/GRILL")?.id, "grill");
  assert.equal(getBuiltinSkill("/star")?.id, "review");
  assert.deepEqual(matchPressureIntent("调整面试官压力挡位"), { open_widget: true });
  assert.deepEqual(matchPressureIntent("把面试官压力调成高压追问"), {
    open_widget: true,
    requested_mode: "stress",
  });

  const env = setupEnv();
  const postedMessages = [];

  globalThis.fetch = async (url, options = {}) => {
    const u = new URL(String(url), "http://localhost");
    const method = (options.method || "GET").toUpperCase();
    if (u.pathname.endsWith("/settings/models")) return Response.json(MODELS_REGISTRY_FIXTURE);
    if (u.pathname.endsWith("/study/sessions/10") && method === "GET") {
      return Response.json({ id: 10, title: "Grill Session", status: "active", context: {}, messages: [] });
    }
    if (u.pathname.endsWith("/study/sessions/10/messages") && method === "POST") {
      postedMessages.push(JSON.parse(String(options.body)));
      return Response.json({ status: "completed", assistant_message_id: 201 });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [{ path: "/chat/:sessionId", element: h(ChatWorkspace) }],
    { initialEntries: ["/chat/10"] },
  );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 25));
    });

    // Open [/ 技能] launcher -> all 5 Core skills + /study workbench summon, zero .ia-minimal-secondary-row
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-skills-trigger" }).props.onClick();
    });
    const popover = view.root.findByProps({ "data-testid": "composer-trigger-popover" });
    assert.equal(popover.findAll((n) => Boolean(n.props?.["data-skill-id"])).length, 8);
    assert.equal(popover.findAllByProps({ "data-testid": "composer-tool-study" }).length, 1);
    assert.equal(
      popover.findAll((n) => String(n.props?.className ?? "").includes("ia-minimal-secondary-row")).length,
      0,
    );

    // Select /grill -> mounts pill + target/intensity quick-params
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-tool-grill" }).props.onClick();
    });
    assert.match(textContent(view.root.findByProps({ "data-testid": "composer-active-skill-pill" })), /项目深度追问/);

    const targetSelect = view.root.findByProps({ "data-testid": "skill-param-target" });
    const intensitySelect = view.root.findByProps({ "data-testid": "skill-param-intensity" });
    assert.equal(targetSelect.props.value, "project");
    assert.equal(intensitySelect.props.value, "deep");

    await act(async () => {
      targetSelect.props.onChange({ target: { value: "design" } });
      intensitySelect.props.onChange({ target: { value: "devil" } });
    });

    // Immediate Enter with empty textarea submits /grill with defaults + modified quick params
    const textarea = view.root.findByProps({ "aria-label": "聊天输入" });
    await act(async () => {
      textarea.props.onKeyDown({ key: "Enter", shiftKey: false, nativeEvent: {}, preventDefault() {} });
      await new Promise((r) => setTimeout(r, 25));
    });

    assert.equal(postedMessages.length, 1);
    assert.equal(postedMessages[0].active_skill, "grill");
    assert.deepEqual(postedMessages[0].skill_params, { mode: "grill", target: "design", intensity: "devil" });
    assert.equal(postedMessages[0].model_id, "gemini::gemini-2.5-pro");
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

// ============================================================================
// 2. Add Context Multimodal Banner, Model Switch Vision Warning, & Pin Toggle
// ============================================================================

test("Add Context reflects live multimodal status bar, offers local docs/folder/images without URL/@asset clutter, authorizes local folder, and warns on text-only model with image", async () => {
  const env = setupEnv();
  const posted = [];
  const folderPosts = [];
  let topology = "cloud";
  let revoked = false;

  globalThis.fetch = async (url, options = {}) => {
    const u = new URL(String(url), "http://localhost");
    const method = (options.method || "GET").toUpperCase();
    if (u.pathname.endsWith("/runtime/capabilities")) {
      if (topology === "unavailable") throw new Error("offline");
      return Response.json({ topology });
    }
    if (u.pathname.endsWith("/study/sessions/12/authorized-folder") && method === "DELETE") {
      return Response.json({ revoked, session_id: 12 });
    }
    if (u.pathname.endsWith("/settings/models")) return Response.json(MODELS_REGISTRY_FIXTURE);
    if (u.pathname.endsWith("/study/sessions/12") && method === "GET") {
      return Response.json({ id: 12, title: "Context Session", status: "active", context: {}, messages: [] });
    }
    if (u.pathname.endsWith("/study/sessions/12/authorized-folder") && method === "POST") {
      const body = JSON.parse(String(options.body));
      folderPosts.push(body);
      return Response.json({
        session_id: 12,
        authorized_folder: {
          folder_name: body.folder_name,
          file_count: body.files.length,
          sample_paths: body.files.map((f) => f.path),
        },
      });
    }
    if (u.pathname.endsWith("/study/sessions/12/messages") && method === "POST") {
      posted.push(JSON.parse(String(options.body)));
      return Response.json({ status: "completed", assistant_message_id: 301 });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      { path: "/chat/:sessionId", element: h(ChatWorkspace) },
      { path: "/settings", element: h("div", null, "Settings") },
    ],
    { initialEntries: ["/chat/12"] },
  );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 25));
    });

    // Default model Gemini 2.5 Pro supports vision -> green multimodal status bar & enabled image/folder buttons
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-plus-trigger" }).props.onClick();
      await new Promise((r) => setTimeout(r, 25));
    });
    const greenBar = view.root.findByProps({ "data-testid": "add-context-multimodal-bar" });
    assert.match(textContent(greenBar), /文档与图片就绪/);
    assert.match(String(greenBar.props.title ?? ""), /Gemini 2\.5 Pro.*支持多模态/);
    assert.equal(view.root.findByProps({ "data-testid": "add-context-image-btn" }).props.disabled, false);
    assert.equal(view.root.findAllByProps({ "data-testid": "ctx-pick-folder" }).length, 1);
    assert.equal(view.root.findAllByProps({ "data-testid": "chat-knowledge-scope-bar" }).length, 1);
    // URL input and station asset tabs must NOT exist in Add Context popover
    assert.equal(view.root.findAllByProps({ "data-testid": "add-context-url-input" }).length, 0);

    // Authorize a local folder via folder input
    const mockFile = new File(["def run(): return 1\n"], "main.py", { type: "text/plain" });
    Object.defineProperty(mockFile, "webkitRelativePath", { value: "demo-repo/src/main.py" });
    let reads = 0;
    mockFile.text = async () => {
      reads += 1;
      return "def run(): return 1\n";
    };
    const pick = () => act(async () => {
      view.root.findByProps({ "data-testid": "composer-folder-input" }).props.onChange({
        target: { files: [mockFile], value: "" },
      });
      await new Promise((r) => setTimeout(r, 25));
    });
    for (topology of ["cloud", "unknown", "unavailable"]) {
      await pick();
      assert.equal(reads, 0);
      assert.equal(folderPosts.length, 0);
      assert.equal(view.root.findAllByProps({ "data-testid": "composer-authorized-folder-chip" }).length, 0);
      assert.match(textContent(view.root), /未读取文件/);
    }
    topology = "self_hosted";
    const read = mockFile.text;
    mockFile.text = async () => {
      topology = "cloud";
      return read();
    };
    await pick();
    assert.equal(reads, 1);
    assert.equal(folderPosts.length, 0);
    assert.match(textContent(view.root), /未发送文件/);
    topology = "self_hosted";
    mockFile.text = read;
    await pick();
    assert.equal(reads, 2);
    assert.equal(folderPosts.length, 1);
    assert.equal(folderPosts[0].folder_name, "demo-repo");
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-authorized-folder-chip" }).length, 1);
    for (revoked of [false, true]) {
      await act(async () => {
        view.root.findByProps({ "data-testid": "composer-revoke-folder-btn" }).props.onClick();
        await new Promise((r) => setTimeout(r, 25));
      });
      assert.equal(view.root.findAllByProps({ "data-testid": "composer-authorized-folder-chip" }).length, revoked ? 0 : 1);
      if (!revoked) assert.match(textContent(view.root), /撤销/);
    }

    // Switch model to DeepSeek Chat (V3) (text-only) -> yellow status bar + disabled image button
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-model-picker" }).props.onClick();
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "model-option-deepseek::deepseek-chat" }).props.onClick();
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-plus-trigger" }).props.onClick();
    });
    const yellowBar = view.root.findByProps({ "data-testid": "add-context-multimodal-bar" });
    assert.match(textContent(yellowBar), /DeepSeek Chat.*仅文本/);
    assert.match(String(yellowBar.props.title ?? ""), /DeepSeek Chat.*仅支持纯文本/);
    assert.equal(view.root.findByProps({ "data-testid": "add-context-image-btn" }).props.disabled, true);
    const modelsLink = view.root
      .findAllByType("a")
      .find((a) => a.props["data-testid"] === "add-context-models-link");
    assert.ok(modelsLink);
    assert.equal(modelsLink.props.href, "/settings?tab=models");

    // Multi-skill selection + send with DeepSeek Chat
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-skills-trigger" }).props.onClick();
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-tool-grill" }).props.onClick();
      view.root.findByProps({ "data-testid": "composer-tool-review" }).props.onClick();
    });
    await act(async () => {
      view.root.findByProps({ "aria-label": "聊天输入" }).props.onChange({ target: { value: "拷打 InterviewBuddy 并精修回答" } });
    });
    await act(async () => {
      view.root.findByProps({ className: "ia-chat-composer-box" }).props.onSubmit({ preventDefault() {} });
      await new Promise((r) => setTimeout(r, 25));
    });

    assert.equal(posted.length, 1);
    assert.equal(posted[0].model_id, "deepseek::deepseek-chat");
    assert.deepEqual(posted[0].active_skills, ["grill", "review"]);

    // Attaching an image while text-only DeepSeek model is active emits inline vision warning
    const imgFile = new File(["fake-png"], "diagram.png", { type: "image/png" });
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-file-input" }).props.onChange({
        target: { files: [imgFile], value: "" },
      });
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "model-vision-warning" }).length, 1);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

// ============================================================================
// 3. Baseline #3 & #4: Popover & Voice Toast Click-Outside + 5s Auto-Dismiss
// ============================================================================

test("Baseline #3 & #4: clicking outside dismisses Skill/AddContext/Model popovers and HoldToTalkButton voice toast (plus 5s auto-dismiss)", async () => {
  const env = setupEnv();
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/settings/models")) return Response.json(MODELS_REGISTRY_FIXTURE);
    return Response.json({ items: [] });
  };

  const outsideTarget = {};
  const router = createMemoryRouter(
    [{ path: "/chat", element: h(ChatWorkspace) }],
    { initialEntries: ["/chat"] },
  );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 20));
    });

    // Open Skill popover -> click outside (e.g. textarea) -> immediately closes
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-skills-trigger" }).props.onClick();
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-trigger-popover" }).length, 1);
    await act(async () => {
      env.doc.dispatchEvent(makePointerDown(outsideTarget));
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-trigger-popover" }).length, 0);

    // Open Add Context popover -> click outside -> immediately closes
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-plus-trigger" }).props.onClick();
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-add-context-popover" }).length, 1);
    await act(async () => {
      env.doc.dispatchEvent(makePointerDown(outsideTarget));
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-add-context-popover" }).length, 0);

    // Open Model Picker -> click outside -> immediately closes
    await act(async () => {
      view.root.findByProps({ "data-testid": "composer-model-picker" }).props.onClick();
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-model-picker-menu" }).length, 1);
    await act(async () => {
      env.doc.dispatchEvent(makePointerDown(outsideTarget));
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "composer-model-picker-menu" }).length, 0);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
  }

  // Test HoldToTalkButton Baseline #4: click-outside dismissal + 5000ms auto-dismiss timer
  const timers = [];
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  globalThis.setTimeout = (fn, ms, ...args) => {
    const id = origSetTimeout(fn, ms, ...args);
    timers.push({ id, ms, fn });
    return id;
  };
  globalThis.clearTimeout = (id) => origClearTimeout(id);

  // Trigger a non-actionable transient notice via empty transcription response
  Object.defineProperty(globalThis, "navigator", {
    value: {
      language: "zh-CN",
      mediaDevices: {
        getUserMedia: async () => ({ getTracks: () => [{ stop() {} }] }),
      },
    },
    configurable: true,
    writable: true,
  });
  globalThis.MediaRecorder = class FakeRecorder {
    static isTypeSupported() {
      return true;
    }
    state = "inactive";
    mimeType = "audio/webm";
    start() {
      this.state = "recording";
    }
    stop() {
      this.state = "inactive";
      this.ondataavailable?.({ data: new Blob(["x".repeat(512)], { type: "audio/webm" }) });
      this.onstop?.();
    }
  };
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/audio/transcribe")) {
      return Response.json({ text: "", provider: "siliconflow", model: "sensevoice" });
    }
    return Response.json({});
  };

  let voiceView;
  try {
    setLocale("zh-CN");
    await act(async () => {
      voiceView = create(
        h(MemoryRouter, null, h(HoldToTalkButton, { onTranscript() {}, testId: "voice-test" })),
      );
    });

    const triggerVoice = async () => {
      const btn = voiceView.root.findByProps({ className: "cp-voice-trigger cp-voice-trigger--bar" });
      await act(async () => {
        btn.props.onPointerDown({ button: 0, pointerType: "mouse", clientY: 100, preventDefault() {}, currentTarget: {} });
        await new Promise((r) => origSetTimeout(r, 10));
      });
      const stopBtn = voiceView.root.findByProps({ "aria-label": "说完，上传录音转写" });
      await act(async () => {
        stopBtn.props.onClick();
        await new Promise((r) => origSetTimeout(r, 20));
      });
    };

    // 1) Notice appears -> clicking outside dismisses it immediately
    await triggerVoice();
    assert.equal(voiceView.root.findAllByProps({ "data-testid": "voice-test-status" }).length, 1);
    assert.match(textContent(voiceView.root.findByProps({ "data-testid": "voice-test-status" })), /没有识别到语音/);
    assert.ok(timers.some((t) => t.ms === 5000), "Expected 5000ms auto-dismiss timer for transient voice notice");

    await act(async () => {
      env.doc.dispatchEvent(makePointerDown(outsideTarget));
    });
    assert.equal(voiceView.root.findAllByProps({ "data-testid": "voice-test-status" }).length, 0);

    // 2) Notice appears again -> firing the 5000ms auto-dismiss callback clears it automatically
    timers.length = 0;
    await triggerVoice();
    assert.equal(voiceView.root.findAllByProps({ "data-testid": "voice-test-status" }).length, 1);
    const fiveSecTimer = timers.findLast((t) => t.ms === 5000);
    assert.ok(fiveSecTimer);
    await act(async () => {
      fiveSecTimer.fn();
    });
    assert.equal(voiceView.root.findAllByProps({ "data-testid": "voice-test-status" }).length, 0);
  } finally {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
    if (voiceView) await act(async () => voiceView.unmount());
    env.cleanup();
  }
});

// ============================================================================
// 4. Inline Pressure Card, Inline Reference Card, UnifiedProse Streaming &
//    Topbar Prompt Assembly Inspector (with Skipped Study Plan)
// ============================================================================

test("ChatWorkspace renders InlinePressureCard on pressure intent, InlineReferenceCard with UnifiedProse, streaming UnifiedProse without flicker, and Topbar 2-tab Prompt Assembly Inspector", async () => {
  const env = setupEnv();
  const sseChunk =
    'data: {"id":603,"status":"generating","content":"### KV Cache 原理\\n```python\\ndef cache(k, v):\\n    return k","model":"gemini-2.5-pro","attempt":1,"error":null,"stage":"流式生成"}\n\n';

  let packRequests = 0;
  globalThis.fetch = async (url) => {
    const u = new URL(String(url), "http://localhost");
    if (u.pathname.endsWith("/packs")) {
      packRequests++;
      return Response.json({ default_pack_id: "ai-engineering", packs: [] });
    }
    if (u.pathname.endsWith("/settings/overview")) {
      return Response.json({ account: { display_name: "Lueyu" }, workspace: { name: "个人工作区", is_demo: false } });
    }
    if (u.pathname.endsWith("/settings/models")) return Response.json(MODELS_REGISTRY_FIXTURE);
    if (u.pathname.endsWith("/study/sessions/33/messages/603/stream")) {
      let sent = false;
      const stream = new ReadableStream({
        pull(controller) {
          if (!sent) {
            sent = true;
            controller.enqueue(new TextEncoder().encode(sseChunk));
          }
        },
      });
      return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    }
    if (u.pathname.endsWith("/study/sessions/33")) {
      return Response.json({
        id: 33,
        title: "v5 Stream & Inspector Session",
        status: "active",
        context: {},
        messages: [
          {
            id: 600,
            request_id: "r1",
            role: "user",
            content: "调整面试官压力挡位",
            status: "completed",
            attempt: 1,
          },
          {
            id: 601,
            request_id: "r1",
            role: "assistant",
            agent_role: "interviewer",
            action: "critique",
            content: "好的，已为你打开面试官压力挡位调节卡片。",
            status: "completed",
            attempt: 1,
            model: "gemini-2.5-pro",
            agent_question_id: 88,
            pressure_control: { open_widget: true, rule_id: "v5_pressure_control" },
            sources: [{ kind: "question", id: 88, label: "Q-88 评分要点", text: "> [!IMPORTANT]\n> 必须量化 P99 延迟预算。" }],
            trace: {
              duration_ms: 1400,
              model: "gemini-2.5-pro",
              prefix_cache: { prompt_tokens: 1500, cached_tokens: 1100, cache_hit_rate: 0.73 },
              prompt_assembly_snapshot: {
                total_tokens: 1620,
                prefix_cache_tokens: 1100,
                prefix_sha256: "deadbeef12345678",
                turn_profile: "single_question_conceptual",
                layer0_blocks: [{ kind: "base_system_prompt", label: "核心系统角色", tokens: 1100, cache_stable: true }],
                layer1_injected: [
                  { kind: "semantic_memory", label: "短期聚焦：KV Cache 优化", tokens: 95, score: 0.91, source_id: "55", tier: "short_term" },
                ],
                layer2_available_tools: ["get_study_plan_status"],
                layer2_tool_pulls: [],
                skipped_blocks: [
                  { kind: "study_plan", label: "每日学习计划", reason: "single_question_turn_gated", saved_tokens: 520, source_id: "study_plan" },
                ],
              },
            },
          },
          {
            id: 602,
            request_id: "r2",
            role: "user",
            content: "讲解 KV Cache",
            status: "completed",
            attempt: 1,
          },
          {
            id: 603,
            request_id: "r2",
            role: "assistant",
            agent_role: "coach",
            content: "",
            status: "generating",
            attempt: 1,
          },
        ],
      });
    }
    return Response.json({ items: [] });
  };

  const router = createMemoryRouter(
    [
      {
        element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewShell))),
        children: [{ path: "/chat/:sessionId", element: h(ChatWorkspace) }],
      },
    ],
    { initialEntries: ["/chat/33"] },
  );

  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(AppQueryProvider, { scopeKey: "account-A:workspace-1" }, h(RouterProvider, { router })));
      await new Promise((r) => setTimeout(r, 35));
    });

    assert.equal(packRequests, 1, "Shell and chat share a single industry pack read per workspace");

    // 1) InlinePressureCard rendered inline & syncs pressure + interrupt toggle to localStorage
    const pressureCard = view.root.findByProps({ "data-testid": "inline-pressure-card" });
    const stressBtn = pressureCard
      .findAllByProps({ role: "radio" })
      .find((r) => /高压追问/.test(textContent(r)));
    assert.ok(stressBtn);
    await act(async () => {
      stressBtn.props.onClick();
    });
    assert.equal(env.localStorage.getItem(workspaceStorageKey("cp-interviewer-pressure")), "stress");

    const interruptSwitch = pressureCard.findByProps({ role: "switch" });
    await act(async () => {
      interruptSwitch.props.onClick();
    });
    assert.equal(env.localStorage.getItem(workspaceStorageKey("cp-interviewer-interrupt")), "1");

    // 2) InlineReferenceCard rendered collapsed beneath question-linked reply #601 & expands with UnifiedProse
    const refToggle = view.root.findByProps({ "data-testid": "inline-reference-toggle-601" });
    assert.equal(refToggle.props["aria-expanded"], false);
    await act(async () => {
      refToggle.props.onClick();
    });
    const refBody = view.root.findByProps({ "data-testid": "inline-reference-body-601" });
    assert.match(textContent(refBody), /必须量化 P99 延迟预算/);

    // 3) Streaming message #603 uses <UnifiedProse streaming={true} /> (ZERO raw .ia-chat-stream <p>!)
    assert.equal(
      view.root.findAll((n) => String(n.props?.className ?? "").includes("ia-chat-stream")).length,
      0,
      "Streaming assistant reply must use UnifiedProse, never raw .ia-chat-stream",
    );
    const streamingProse = view.root.findAll((n) =>
      String(n.props?.className ?? "").includes("cp-prose") && n.props["data-streaming"] === "true",
    );
    assert.equal(streamingProse.length, 1, "Expected UnifiedProse with data-streaming='true' on generating message");

    // 4) Topbar [Prompt 透视] button toggles pure 2-tab ContextInspector with skipped Study Plan transparency
    const topbarBtn = view.root.findByProps({ "data-testid": "topbar-prompt-inspector-btn" });
    assert.equal(topbarBtn.props["aria-pressed"], false);
    await act(async () => {
      topbarBtn.props.onClick();
    });
    assert.equal(view.root.findByProps({ "data-testid": "topbar-prompt-inspector-btn" }).props["aria-pressed"], true);
    const inspector = view.root.findByProps({ className: "ia-inspector" });
    assert.equal(inspector.props["data-inspector-tab"], "prompt");
    assert.equal(inspector.findAllByProps({ role: "radio" }).length, 2, "Only 2 tabs in ContextInspector");
    const skipped = inspector.findByProps({ "data-testid": "prompt-skipped-section" });
    assert.match(textContent(skipped), /每日学习计划/);
    assert.match(textContent(skipped), /520 tok/);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

// ============================================================================
// 5. Dynamic Empty-State Hero (Cold-Start /profile CTA vs Live Prep Capsule)
//    & Frozen intent_routing_v1.json Parity Guard
// ============================================================================

test("Dynamic Empty-State Hero adapts between cold-start /profile CTA and personalized Live Prep Capsule, and intent_routing_v1.json remains untouched", async () => {
  const env = setupEnv();

  // Cold-start workspace: zero projects, zero JD, zero tasks (with Pack repo skill injected)
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/packs")) {
      return Response.json({
        default_pack_id: "ai-engineering",
        packs: [
          {
            id: "ai-engineering",
            version: "1.0.0",
            name_zh: "AI Engineering",
            name_en: "AI Engineering",
            description_zh: "AI",
            description_en: "AI",
            industry_key: "tech_ai",
            legacy_industry_aliases: [],
            default_practical_format: "code",
            is_default: true,
            tracks: [],
            allowed_tools: [],
            workflows: [],
            pack_skills: ["repo"],
            skills: [
              {
                name: "repo",
                title: "背景与项目扫描",
                description: "Scan repository or resume",
                command: "/repo",
                tags: [],
                pack_id: "ai-engineering",
              },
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
            project_dimensions: [],
            settings_defaults: {},
          },
        ],
      });
    }
    if (path.endsWith("/dashboard")) {
      return Response.json({ workspace: { target_role: "", pack_id: "ai-engineering" }, stats: { evidence_total: 0 }, domains: [], today_tasks: [] });
    }
    return Response.json({ items: [] });
  };

  const coldRouter = createMemoryRouter([{ path: "/chat", element: h(ChatWorkspace) }], { initialEntries: ["/chat"] });
  let coldView;
  try {
    setLocale("zh-CN");
    await act(async () => {
      coldView = create(h(RouterProvider, { router: coldRouter }));
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(coldView.root.findByProps({ "data-testid": "minimal-chat-hero" }).props["data-hero-stage"], "cold_start");
    const cta = coldView.root.findByProps({ "data-testid": "empty-hero-profile-cta" });
    await act(async () => {
      cta.props.onClick();
    });
    assert.match(textContent(coldView.root.findByProps({ "data-testid": "composer-active-skill-pill" })), /背景与项目扫描/);
  } finally {
    if (coldView) await act(async () => coldView.unmount());
    coldRouter.dispose();
  }

  // Personalized workspace: has target role + today task -> shows clickable Live Prep Capsule
  globalThis.fetch = async (url) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (path.endsWith("/dashboard")) {
      return Response.json({
        workspace: { target_role: "AI Agent 架构师", target_level: "L6" },
        stats: { evidence_total: 8, today_tasks: 1 },
        domains: [{ name: "Agent 编排", level: 2, target_level: 4, status: "BELOW_TARGET" }],
        today_tasks: [{ id: 1, title: "完成 RAG 混合检索压测复盘", est_minutes: 25 }],
      });
    }
    return Response.json({ items: [{ id: 1, name: "InterviewBuddy" }] });
  };

  const warmRouter = createMemoryRouter([{ path: "/chat", element: h(ChatWorkspace) }], { initialEntries: ["/chat"] });
  let warmView;
  try {
    await act(async () => {
      warmView = create(h(RouterProvider, { router: warmRouter }));
      await new Promise((r) => setTimeout(r, 20));
    });
    assert.equal(warmView.root.findByProps({ "data-testid": "minimal-chat-hero" }).props["data-hero-stage"], "personalized");
    const capsule = warmView.root.findByProps({ "data-testid": "empty-hero-prep-capsule" });
    assert.match(textContent(capsule), /完成 RAG 混合检索压测复盘/);
    await act(async () => {
      capsule.props.onClick();
    });
    assert.match(textContent(warmView.root.findByProps({ "data-testid": "composer-active-skill-pill" })), /备战排期与 JD 校准/);
  } finally {
    if (warmView) await act(async () => warmView.unmount());
    warmRouter.dispose();
    env.cleanup();
  }

  // Verify intent_routing_v1.json byte-identical to backend frozen spec
  const feSpec = await readFile(new URL("../src/interview/chat/intent_routing_v1.json", import.meta.url));
  const beSpec = await readFile(
    new URL("../../server/app/ai/harness/routing/intent_routing_v1.json", import.meta.url),
  );
  assert.equal(Buffer.compare(feSpec, beSpec), 0, "intent_routing_v1.json must stay byte-identical to backend spec");
});

test("Standalone @ selects an actual workspace project and sends its ID; email and composing text stay inert", async () => {
  const env = setupEnv();
  const posted = [];
  globalThis.fetch = async (url, options = {}) => {
    const u = new URL(String(url), "http://localhost");
    const method = (options.method || "GET").toUpperCase();
    if (u.pathname.endsWith("/settings/models")) return Response.json(MODELS_REGISTRY_FIXTURE);
    if (u.pathname.endsWith("/projects"))
      return Response.json({ items: [{ id: 42, name: "合成上下文项目" }] });
    if (u.pathname.endsWith("/study/sessions/92") && method === "GET")
      return Response.json({
        id: 92,
        title: "Mention",
        status: "active",
        context: { project_id: 99 },
        messages: [],
      });
    if (u.pathname.endsWith("/study/sessions/92/messages") && method === "POST") {
      posted.push(JSON.parse(String(options.body)));
      return Response.json({ status: "completed", assistant_message_id: 901 });
    }
    return Response.json({ items: [] });
  };
  const router = createMemoryRouter([{ path: "/chat/:sessionId", element: h(ChatWorkspace) }], {
    initialEntries: ["/chat/92"],
  });
  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 25));
    });
    const input = () => view.root.findByProps({ "aria-label": "聊天输入" });
    await act(async () =>
      input().props.onChange({ target: { value: "name@example.com", selectionStart: 16 } }),
    );
    assert.equal(
      view.root.findAllByProps({ "data-testid": "composer-add-context-popover" }).length,
      0,
    );
    await act(async () => {
      input().props.onCompositionStart();
      input().props.onChange({ target: { value: "@", selectionStart: 1 } });
    });
    assert.equal(
      view.root.findAllByProps({ "data-testid": "composer-add-context-popover" }).length,
      0,
    );
    await act(async () => {
      input().props.onCompositionEnd({ currentTarget: { value: "项目", selectionStart: 2 } });
      input().props.onChange({ target: { value: "@", selectionStart: 1 } });
      await new Promise((r) => setTimeout(r, 25));
    });
    await act(async () =>
      view.root.findByProps({ "data-testid": "ctx-project-42" }).props.onClick(),
    );
    assert.equal(input().props.value, "");
    assert.match(
      textContent(view.root.findByProps({ "data-testid": "composer-context-chip-project-42" })),
      /合成上下文项目/,
    );
    await act(async () => {
      input().props.onChange({ target: { value: "分析失败恢复", selectionStart: 6 } });
    });
    await act(async () => {
      input().props.onKeyDown({ key: "Enter", nativeEvent: {}, preventDefault() {} });
      await new Promise((r) => setTimeout(r, 30));
    });
    assert.equal(posted.length, 1);
    assert.equal(posted[0].project_id, 42, "explicit choice overrides prior session project");
    assert.deepEqual(posted[0].context_attachments, [
      { kind: "project", ref_id: 42, label: "合成上下文项目", pinned: false },
    ]);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("Project picker guides empty libraries and never offers a Demo write", async () => {
  const { AddContextPopover } = await import("../src/interview/chat/AddContextPopover.tsx");
  for (const demo of [false, true]) {
    const env = setupEnv({ initialStorage: demo ? { "cp-workspace": "demo" } : {} });
    let view;
    const added = [];
    let projectReads = 0;
    globalThis.fetch = async (url) => {
      if (String(url).includes("/projects")) projectReads++;
      return Response.json({ items: [] });
    };
    try {
      await act(async () => {
        view = create(
          h(
            MemoryRouter,
            null,
            h(AddContextPopover, {
              open: true,
              selectedModel: null,
              repoScanEnabled: true,
              pptxRedactionEnabled: false,
              caseExhibitEnabled: false,
              onPickDocFiles() {},
              onPickFolder() {},
              onPickImageFiles() {},
              onClose() {},
              onAddContext: (item) => added.push(item),
            }),
          ),
        );
        await new Promise((r) => setTimeout(r, 20));
      });
      assert.match(
        textContent(view.root.findByProps({ "data-testid": "ctx-existing-projects" })),
        /还没有项目/,
      );
      assert.equal(
        view.root.findAll((n) => String(n.props?.["data-testid"] ?? "").startsWith("ctx-project-"))
          .length,
        0,
      );
      assert.equal(projectReads, 1);
      assert.equal(added.length, 0);
    } finally {
      if (view) await act(async () => view.unmount());
      env.cleanup();
    }
  }
});

test("library topic opens an editable composer with no automatic send and preserves the ordinary draft", async () => {
  const env = setupEnv();
  const sends = [];
  globalThis.fetch = async (url, options) => {
    const path = new URL(String(url), "http://localhost").pathname;
    if (options?.method === "POST" && path.includes("/study/sessions")) sends.push(path);
    return Response.json(path.endsWith("/settings/models") ? MODELS_REGISTRY_FIXTURE : { items: [] });
  };
  const router = createMemoryRouter([{ path: "/chat", element: h(ChatWorkspace) }], { initialEntries: ["/chat"] });
  let view;
  try {
    setLocale("zh-CN");
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 30));
    });
    const field = () => view.root.findByProps({ "aria-label": "聊天输入" });
    const topic = "结合知识库里的《设计评审》讲解重点";
    await act(async () => field().props.onChange({ target: { value: "保留原草稿" } }));
    await act(async () => { await router.navigate("/chat?" + new URLSearchParams({ topic })); });
    assert.equal(field().props.value, topic);
    await act(async () => field().props.onChange({ target: { value: topic + "和证据" } }));
    await act(async () => { await router.navigate("/chat"); });
    assert.equal(field().props.value, "保留原草稿");
    await act(async () => { await router.navigate(-1); });
    assert.equal(field().props.value, topic + "和证据");
    assert.deepEqual(sends, []);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("a restored project cannot be duplicated or silently carried into the turn that removes it", async () => {
  const env = setupEnv();
  const posted = [];
  const project = { id: 42, name: "挂载幂等检查" };
  const pinned = { kind: "project", ref_id: 42, label: project.name, pinned: true };
  globalThis.fetch = async (url, options = {}) => {
    const { pathname } = new URL(String(url), "http://localhost");
    if (pathname.endsWith("/settings/models")) return Response.json(MODELS_REGISTRY_FIXTURE);
    if (pathname.endsWith("/projects")) return Response.json({ items: [project] });
    if (pathname.endsWith("/study/sessions/73")) return Response.json({
      id: 73, title: "Pinned", status: "active", messages: [],
      context: { pinned_contexts: posted.length ? [] : [pinned] },
    });
    if (pathname.endsWith("/study/sessions/73/messages") && options.method === "POST") {
      posted.push(JSON.parse(String(options.body)));
      return Response.json({ status: "completed", assistant_message_id: 903 });
    }
    return Response.json({ items: [] });
  };
  const router = createMemoryRouter([{ path: "/chat/:sessionId", element: h(ChatWorkspace) }], {
    initialEntries: ["/chat/73"],
  });
  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
      await new Promise((r) => setTimeout(r, 25));
    });
    const input = () => view.root.findByProps({ "aria-label": "聊天输入" });
    const strips = () => view.root.findAll(n => String(n.props["data-testid"] || "").startsWith("composer-context-chip-"));
    assert.equal(strips().length, 1);
    await act(async () => input().props.onChange({ target: { value: "@", selectionStart: 1 } }));
    await act(async () => view.root.findByProps({ "data-testid": "ctx-project-42" }).props.onClick());
    assert.equal(strips().length, 1, "restored and selected project are the same reference");
    await act(async () => view.root.findByProps({ "data-testid": "context-rm-project-42" }).props.onClick());
    assert.equal(strips().length, 0);
    await act(async () => input().props.onChange({ target: { value: "解释索引", selectionStart: 4 } }));
    await act(async () => {
      input().props.onKeyDown({ key: "Enter", nativeEvent: {}, preventDefault() {} });
      await new Promise((r) => setTimeout(r, 30));
    });
    assert.equal(posted.length, 1);
    assert.equal(posted[0].project_id, undefined);
    assert.deepEqual(posted[0].context_attachments, [{ ...pinned, pinned: false, unpin: true }]);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});
