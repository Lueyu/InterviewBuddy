import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { AppStateProvider } from "../src/components/AppState.tsx";
import { getLocale, setLocale } from "../src/i18n.ts";
import { InterviewAppearance } from "../src/interview/appearance.tsx";
import InterviewSettings from "../src/interview/InterviewSettings.tsx";
import {
  FigureCanvas,
  UnifiedProse,
  parseCalloutAlert,
  stabilizeStreamingMarkdown,
} from "../src/interview/kit/UnifiedProse.tsx";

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

function setupBrowserEnv() {
  const previousLocale = getLocale();
  const prevDescriptors = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    document: Object.getOwnPropertyDescriptor(globalThis, "document"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
    sessionStorage: Object.getOwnPropertyDescriptor(globalThis, "sessionStorage"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
    navigator: Object.getOwnPropertyDescriptor(globalThis, "navigator"),
  };

  const localStorage = createMemoryStorage();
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
    confirm: () => {
      throw new Error("window.confirm must never be called");
    },
    prompt: () => {
      throw new Error("window.prompt must never be called");
    },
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

// ============================================================================
// 1. UnifiedProse Helpers & Rendering Tests
// ============================================================================

test("stabilizeStreamingMarkdown closes unclosed code fences and unclosed $$ math blocks safely", () => {
  const partialCode = "### 原理\n```python\ndef rrf(k):\n    return 1 / k";
  const stabilizedCode = stabilizeStreamingMarkdown(partialCode);
  assert.ok(stabilizedCode.endsWith("\n```"));

  const closedCode = "```python\nx = 1\n```";
  assert.equal(stabilizeStreamingMarkdown(closedCode), closedCode);

  const partialMath = "公式如下：\n$$\n\\sum_{i=1}^n \\frac{1}{k + r_i}";
  const stabilizedMath = stabilizeStreamingMarkdown(partialMath);
  assert.ok(stabilizedMath.endsWith("\n$$"));

  const closedMath = "$$E = mc^2$$";
  assert.equal(stabilizeStreamingMarkdown(closedMath), closedMath);

  // $$ inside a closed code block must NOT falsely append $$
  const bashCodeWithDollars = "```bash\necho $$\n```";
  assert.equal(stabilizeStreamingMarkdown(bashCodeWithDollars), bashCodeWithDollars);
});

test("parseCalloutAlert recognizes GFM TIP, IMPORTANT, WARNING, and NOTE alerts", () => {
  const imp = parseCalloutAlert("[!IMPORTANT]\n量化延迟预算 < 100ms");
  assert.equal(imp?.kind, "important");
  assert.equal(imp?.titleZh, "面试必答得分点");
  assert.equal(imp?.titleEn, "Important");
  assert.match(imp?.body ?? "", /100ms/);

  const tip = parseCalloutAlert("[!TIP] 先给一句话结论");
  assert.equal(tip?.kind, "tip");
  assert.equal(tip?.titleZh, "核心直觉");
  assert.equal(tip?.body, "先给一句话结论");

  const warn = parseCalloutAlert("[!WARNING]\n避免忽略冷启动尾延迟");
  assert.equal(warn?.kind, "warning");
  assert.equal(warn?.titleZh, "常见追问陷阱");

  const note = parseCalloutAlert("[!NOTE]\n仅限生产环境 P99 指标");
  assert.equal(note?.kind, "note");
  assert.equal(note?.titleZh, "补充说明");

  assert.equal(parseCalloutAlert("普通引用文本"), null);
});

test("UnifiedProse renders H2, semantic callouts, IDE code header with copy, tables, FigureCanvas images, Lightbox, and inline figure anchors", async () => {
  const env = setupBrowserEnv();
  setLocale("zh-CN");

  const markdown = [
    "## 混合检索架构",
    "",
    "> [!IMPORTANT]",
    "> **必答要点**：量化延迟预算 `< 100ms`，同时说明 `RRF` 融合系数。",
    "",
    "<!-- figure:arch_flow -->",
    "",
    "```python",
    "def rrf(rank, k=60):",
    "    return 1.0 / (k + rank)",
    "```",
    "",
    "| 阶段 | P99 延迟 |",
    "| --- | --- |",
    "| 向量召回 | 18ms |",
    "",
    "![图 1 · 架构示意图](https://example.com/rag-arch.png)",
    "",
    "![危险链接](javascript:alert(1))",
  ].join("\n");

  let view;
  try {
    await act(async () => {
      view = create(
        h(UnifiedProse, {
          text: markdown,
          inlineFigures: {
            arch_flow: h(
              FigureCanvas,
              { title: "RAG 流水线", caption: "图 0 · 检索重排链路", basisLabel: "实测架构" },
              h("svg", { "data-testid": "inline-arch-svg" }),
            ),
          },
        }),
      );
    });

    // H2 heading
    const h2s = view.root.findAllByType("h2");
    assert.equal(h2s.length, 1);
    assert.match(textContent(h2s[0]), /混合检索架构/);

    // Semantic callout card
    const callout = view.root.findByProps({ "data-callout-kind": "important" });
    assert.match(textContent(callout), /面试必答得分点/);
    assert.match(textContent(callout), /量化延迟预算/);

    // Inline figure anchor rendered between paragraphs
    const inlineAnchor = view.root.findByProps({ "data-figure-key": "arch_flow" });
    assert.ok(inlineAnchor.findByProps({ "data-testid": "inline-arch-svg" }));
    assert.match(textContent(inlineAnchor), /RAG 流水线/);

    // IDE code header bar + copy interaction
    const langBadge = view.root.findByProps({ "data-testid": "code-lang-badge" });
    assert.equal(textContent(langBadge).trim(), "Python");
    const copyBtn = view.root.findByProps({ "data-testid": "code-copy-btn" });
    assert.match(textContent(copyBtn), /复制代码/);
    await act(async () => {
      await copyBtn.props.onClick();
    });
    assert.match(textContent(view.root.findByProps({ "data-testid": "code-copy-btn" })), /已复制 ✓/);
    assert.match(env.getClipboardText(), /def rrf/);

    // Frameless table wrap
    const tableWrap = view.root.findByProps({ className: "cp-prose-table-wrap" });
    assert.match(textContent(tableWrap), /向量召回/);

    // Safe https:// image renders real <img> inside FigureCanvas; unsafe javascript: image is blocked
    const imgs = view.root.findAllByType("img");
    assert.equal(imgs.length, 1);
    assert.equal(imgs[0].props.src, "https://example.com/rag-arch.png");
    assert.equal(imgs[0].props.alt, "图 1 · 架构示意图");

    // Lightbox zoom opens & closes on FigureCanvas
    const zoomBtns = view.root.findAllByProps({ "data-testid": "figure-zoom-btn" });
    assert.ok(zoomBtns.length >= 2, "Expected FigureCanvas zoom button on inline figure & image");
    await act(async () => {
      zoomBtns[0].props.onClick();
    });
    const lightbox = view.root.findByProps({ "data-testid": "figure-lightbox" });
    assert.equal(lightbox.props.role, "dialog");
    assert.equal(lightbox.props["aria-modal"], "true");

    const closeBtn = lightbox.findByProps({ className: "cp-figure-lightbox-close" });
    await act(async () => {
      closeBtn.props.onClick();
    });
    assert.equal(view.root.findAllByProps({ "data-testid": "figure-lightbox" }).length, 0);
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

// ============================================================================
// 2. Settings v5 4-Tab IA, OAuth & Memory Deletion, Multi-Model Provider Pool
// ============================================================================

test("InterviewSettings v5 renders 4-tab left secondary navigation synced to ?tab=, removes OAuth and Memory Review card, and manages guided local-only BYOK setup", async () => {
  const env = setupBrowserEnv();
  setLocale("zh-CN");
  const requests = [];

  const modelsPayload = {
    default_model_id: "server::deepseek::deepseek-chat",
    fast_model_id: "server::deepseek::deepseek-chat",
    models: [
      {
        id: "server::deepseek::deepseek-chat",
        provider: "deepseek",
        provider_name: "DeepSeek",
        model: "deepseek-chat",
        storage: "server_env",
        is_default: true,
      },
    ],
    browser_models: [],
    edge_models: [
      {
        id: "edge::openai::gpt-4.1-mini",
        provider: "openai",
        provider_name: "OpenAI",
        model: "gpt-4.1-mini",
        base_url_host: "api.openai.com",
        device_name: "Lueyu-Laptop",
        storage: "edge_daemon",
        transport: "edge_daemon",
        is_default: true,
      },
    ],
    server_models: [
      {
        id: "server::deepseek::deepseek-chat",
        provider: "deepseek",
        provider_name: "DeepSeek",
        model: "deepseek-chat",
        storage: "server_env",
        is_default: true,
      },
    ],
    local_byok_only: true,
    has_legacy_cloud_keys: false,
  };

  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(String(url), "http://localhost").pathname;
    const method = options.method ?? "GET";
    const body = options.body ? JSON.parse(String(options.body)) : undefined;
    requests.push({ path, method, body });

    if (path.endsWith("/settings/models") && method === "GET") {
      return Response.json(modelsPayload);
    }
    if (path.endsWith("/settings/local-byok/test") && method === "POST") {
      return Response.json({ ok: true, latency_ms: 92, model: body.model || "deepseek-chat", storage: body.transport });
    }
    if (path.endsWith("/settings/llm-sharing") && method === "GET") {
      return Response.json({ enabled: true });
    }
    if (path.endsWith("/settings/overview")) {
      return Response.json({
        account: { display_name: "Lueyu", email: "lueyu@example.com" },
        workspace: { id: 1, name: "Personal", slug: "personal", is_demo: false },
        counts: { memory: 3 },
      });
    }
    if (path.endsWith("/ops/health")) {
      return Response.json({
        ok: true,
        database: true,
        llm: { configured: true, model: "deepseek-chat" },
        worker: { alive: true, age_seconds: 5 },
      });
    }
    if (path.endsWith("/observatory/traces")) {
      return Response.json({ items: [] });
    }
    if (path.endsWith("/auth/developer-tokens")) {
      return Response.json({ items: [] });
    }
    return Response.json({});
  };

  const router = createMemoryRouter(
    [
      {
        path: "/settings",
        element: h(AppStateProvider, null, h(InterviewAppearance, null, h(InterviewSettings))),
      },
    ],
    { initialEntries: ["/settings"] },
  );

  let view;
  try {
    await act(async () => {
      view = create(h(RouterProvider, { router }));
    });

    // 1. Verify 6-tab left secondary navigation (models, agent, devices, appearance, account, diagnostics)
    const nav = view.root.findByProps({ "data-testid": "settings-secondary-nav" });
    const tabs = nav.findAllByProps({ role: "tab" });
    assert.equal(tabs.length, 6);
    assert.deepEqual(
      tabs.map((t) => t.props["data-tab"]),
      ["models", "agent", "devices", "appearance", "account", "diagnostics"],
    );
    assert.equal(tabs[0].props["aria-selected"], true);

    // 2. Verify Models tab renders guided local-BYOK setup (zero CNY billing clutter)
    const modelsText = textContent(view.toJSON());
    assert.match(modelsText, /连接你的 AI 模型/);
    assert.doesNotMatch(modelsText, /30 秒配好/);
    assert.match(modelsText, /本机电脑助手（钥匙串直连）/);
    assert.doesNotMatch(modelsText, /本机守护进程|Local daemon/);
    assert.match(modelsText, /浏览器保存的密钥会随相关请求发给应用后端/);
    assert.doesNotMatch(modelsText, /零计费门槛|密钥仅留在你的本机/);
    assert.match(modelsText, /语音模型/);
    assert.equal(/每日预算|日预算|元\/百万/.test(modelsText), false);

    // Switch to Browser Local mode -> select DeepSeek -> paste key -> test & enable locally
    await act(async () => {
      view.root.findByProps({ "data-testid": "mode-browser-local" }).props.onClick();
    });
    await act(async () => {
      view.root.findByProps({ "data-testid": "preset-chip-deepseek" }).props.onClick();
    });
    const selected = view.root.findByProps({ "data-testid": "local-byok-model-select" });
    const option = selected.findAllByType("option").find((item) => item.props.value === selected.props.value);
    assert.ok(option);
    assert.equal(textContent(option), "DeepSeek Chat (V3)");
    assert.match(textContent(view.root.findByProps({ htmlFor: "lms-model-input" })), /deepseek-chat/);
    await act(async () => {
      view.root.findByProps({ "data-testid": "local-byok-key-input" }).props.onChange({
        target: { value: "sk-local-v5-test" },
      });
    });
    await act(async () => {
      await view.root.findByProps({ "data-testid": "local-byok-test-enable-btn" }).props.onClick();
    });
    assert.ok(
      requests.some((r) => r.path.endsWith("/settings/local-byok/test") && r.method === "POST"),
      "Expected POST /settings/local-byok/test",
    );
    assert.equal(
      requests.some((r) => r.method === "PUT" && r.path.includes("/settings/models")),
      false,
      "Local BYOK must not PUT keys into cloud registry",
    );

    // Expand progressive disclosures (Voice + Advanced)
    await act(async () => {
      view.root.findByProps({ "data-testid": "toggle-voice-section" }).props.onClick();
      view.root.findByProps({ "data-testid": "toggle-advanced-section" }).props.onClick();
    });
    assert.ok(view.root.findByProps({ "data-testid": "advanced-local-options" }));

    // 3. Switch to Appearance tab -> syncs ?tab=appearance, shows theme + onboarding replay
    await act(async () => {
      view.root.findByProps({ "data-testid": "settings-tab-appearance" }).props.onClick();
    });
    assert.equal(router.state.location.search, "?tab=appearance");
    assert.ok(view.root.findByProps({ "data-testid": "cp-onboarding-replay-card" }));

    // 4. Switch to Account tab -> syncs ?tab=account, ZERO OAuth bindings, ZERO /auth/identities call
    await act(async () => {
      view.root.findByProps({ "data-testid": "settings-tab-account" }).props.onClick();
    });
    assert.equal(router.state.location.search, "?tab=account");
    const accountText = textContent(view.toJSON());
    assert.equal(/GitHub|WeChat|微信|第三方绑定/i.test(accountText), false);
    assert.equal(
      requests.some((r) => r.path.includes("/auth/identities")),
      false,
      "Settings must never fetch /auth/identities after OAuth removal",
    );

    // 5. Switch to Diagnostics tab -> syncs ?tab=diagnostics, shows Diagnostics + Owner Developer PAT
    await act(async () => {
      view.root.findByProps({ "data-testid": "settings-tab-diagnostics" }).props.onClick();
    });
    assert.equal(router.state.location.search, "?tab=diagnostics");
    assert.ok(view.root.findByProps({ "data-testid": "cp-developer-tokens-card" }));
    assert.match(textContent(view.toJSON()), /运行诊断与追踪/);

    // 6. Verify Memory Review card is completely absent in Settings
    assert.equal(view.root.findAllByProps({ "data-section": "memory" }).length, 0);
    assert.equal(/记忆与候选审核/.test(textContent(view.toJSON())), false);
  } finally {
    if (view) await act(async () => view.unmount());
    router.dispose();
    env.cleanup();
  }
});

test("short chat answers retain line breaks while Markdown hard breaks stay single", async () => {
  const css = await readFile(new URL("../src/interview/chat/chat.css", import.meta.url), "utf8");
  assert.match(css, /\.ia-chat-prose \.cp-prose p:not\(:has\(br\)\)\s*{\s*white-space:\s*pre-line;/);
  const env = setupBrowserEnv();
  let view;
  try {
    await act(async () => {
      view = create(h(UnifiedProse, { text: "海棠\n商户号与退款单号\n\n上行  \n下行" }));
    });
    const paragraphs = view.root.findAllByType("p");
    assert.deepEqual(paragraphs[0].children, ["海棠\n商户号与退款单号"]);
    assert.equal(paragraphs[1].findAllByType("br").length, 1);
  } finally {
    if (view) await act(async () => view.unmount());
    env.cleanup();
  }
});

test("Static hygiene invariants: tokens-v4 prose vars, OAuth & Memory removal, zero inline styles across v5 files", async () => {
  const [tokensCss, proseTsx, proseCss, settingsTsx, accountSecTsx, modelsPanelTsx] =
    await Promise.all([
      readFile(new URL("../src/interview/styles/tokens-v4.css", import.meta.url), "utf8"),
      readFile(new URL("../src/interview/kit/UnifiedProse.tsx", import.meta.url), "utf8"),
      readFile(new URL("../src/interview/kit/unifiedProse.css", import.meta.url), "utf8"),
      readFile(new URL("../src/interview/InterviewSettings.tsx", import.meta.url), "utf8"),
      readFile(new URL("../src/interview/settings/AccountSecuritySection.tsx", import.meta.url), "utf8"),
      readFile(new URL("../src/interview/settings/ModelsRegistryPanel.tsx", import.meta.url), "utf8"),
    ]);

  // Prose design tokens (Warm Xuan-Paper Day Ink & Pine-Soot Chalk)
  assert.match(tokensCss, /--cp-prose-body:\s*#1c1a17;/i);
  assert.match(tokensCss, /--cp-prose-body:\s*#e6e1d8;/i);
  assert.match(tokensCss, /--cp-prose-measure:\s*72ch;/i);
  assert.match(proseCss, /\.cp-prose\s+h2/);
  assert.match(proseCss, /\.cp-figure-canvas/);

  // Complete removal of OAuth bindings from AccountSecuritySection
  for (const forbidden of [
    "OAuthIcons",
    "WeChatQrModal",
    "identities",
    "unlinkIdentity",
    "GitHubBrandIcon",
    "GoogleBrandIcon",
    "WeChatBrandIcon",
    "workspaceLlm",
  ]) {
    assert.equal(
      accountSecTsx.includes(forbidden),
      false,
      `AccountSecuritySection.tsx must not reference removed symbol: ${forbidden}`,
    );
  }

  // Complete removal of Memory Review card from InterviewSettings
  assert.equal(settingsTsx.includes('sectionId="memory"'), false);
  assert.equal(settingsTsx.includes("记忆与候选审核"), false);
  assert.equal(settingsTsx.includes("/chat?memory=1"), false);

  // Zero inline style={{}}, zero window.confirm/prompt, zero barrel kit imports
  for (const [name, src] of [
    ["UnifiedProse.tsx", proseTsx],
    ["InterviewSettings.tsx", settingsTsx],
    ["AccountSecuritySection.tsx", accountSecTsx],
    ["ModelsRegistryPanel.tsx", modelsPanelTsx],
  ]) {
    assert.equal(/\bstyle=\{\{/.test(src), false, `${name} must not use inline style={{}}`);
    assert.equal(/window\.(confirm|prompt)\b/.test(src), false, `${name} must not call window.confirm/prompt`);
    assert.equal(/from\s+["']\.\.?\/kit["']/.test(src), false, `${name} must not barrel-import kit`);
  }
});

test("Typography breathing guardrails: parent container resets must not clobber .cp-prose margins, headings, or monospace/math tracking", async () => {
  const [baseCss, tokensCss, proseCss, chatCss, examCss, libraryCss, publicCss] = await Promise.all([
    readFile(new URL("../src/styles/base.css", import.meta.url), "utf8"),
    readFile(new URL("../src/interview/styles/tokens-v4.css", import.meta.url), "utf8"),
    readFile(new URL("../src/interview/kit/unifiedProse.css", import.meta.url), "utf8"),
    readFile(new URL("../src/interview/chat/chat.css", import.meta.url), "utf8"),
    readFile(new URL("../src/interview/exam/exam.css", import.meta.url), "utf8"),
    readFile(new URL("../src/interview/library/library.css", import.meta.url), "utf8"),
    readFile(new URL("../src/public/public.css", import.meta.url), "utf8"),
  ]);

  // Numeric typography bounds for CJK prose readability
  const lh = Number(tokensCss.match(/--cp-prose-line-height:\s*([\d.]+);/)?.[1]);
  assert.ok(Number.isFinite(lh) && lh >= 1.75, `Expected --cp-prose-line-height >= 1.75, got ${lh}`);
  const tracking = Number(tokensCss.match(/--cp-prose-tracking:\s*([\d.]+)em;/)?.[1]);
  assert.ok(Number.isFinite(tracking) && tracking > 0 && tracking <= 0.03, `Expected subtle positive CJK tracking, got ${tracking}em`);
  const prosePMargin = Number(proseCss.match(/\.cp-prose\s+p\s*\{[^}]*margin(?:-block)?:\s*(\d+)px/s)?.[1]);
  assert.ok(Number.isFinite(prosePMargin) && prosePMargin >= 12, `Expected .cp-prose p vertical margin >= 12px, got ${prosePMargin}px`);

  // Parent container resets must stay lower specificity (:where) so .cp-prose rules win
  assert.doesNotMatch(chatCss, /(^|\n)\s*\.ia-chat\s+(h[1-4]|p)\s*[,{]/, "chat.css must wrap bare heading/paragraph resets in :where(...)");
  assert.doesNotMatch(chatCss, /\.ia-chat-prose\s+:is\(h1,\s*h2,\s*h3,\s*h4\)\s*\{/, "chat.css must not flatten .cp-prose heading sizes");
  assert.doesNotMatch(examCss, /\.ia-exam\s+:where\([^)]*\):not\(/, "exam.css must wrap :not(...) inside :where(...) to avoid (0,3,0) specificity escalation");
  assert.match(examCss, /:where\(\.interview-app\s+\.ia-exam\)\s+:where\([^)]*\):where\(:not\(\.cp-prose \*,\s*\.study-prose \*\)\)/);
  assert.doesNotMatch(libraryCss, /(^|\n)\s*\.ial-page\s+(h[1-4]|p)\s*[,{]/, "library.css must wrap bare heading/paragraph defaults in :where(...)");

  // Monospace, CodeMirror, tabular metrics, and KaTeX must reset inherited positive letter-spacing
  assert.match(baseCss, /\.katex[^{]*\{[^}]*letter-spacing:\s*0;/s);
  assert.match(baseCss, /\.cm-editor[^{]*\{[^}]*letter-spacing:\s*0;/s);
  assert.match(tokensCss, /\.cp-tabular\s*\{[^}]*letter-spacing:\s*0;/s);
  assert.match(publicCss, /\.ib-ed-mono\s*\{[^}]*letter-spacing:\s*0;/s);
});

test("Settings B4 polish: balanced 5+5 desktop provider chip grid and crisp mobile agent.md textarea rhythm", async () => {
  const [modelsCss, agentCss] = await Promise.all([
    readFile(new URL("../src/interview/settings/local-model-setup.css", import.meta.url), "utf8"),
    readFile(new URL("../src/interview/settings/agent-instructions.css", import.meta.url), "utf8"),
  ]);

  // Models: scope 5-col desktop grid strictly to .lms-chip-group (leaves TTS/ASR rows & mobile wrap intact)
  assert.match(
    modelsCss,
    /@container\s+settings\s+\(min-width:\s*47rem\)\s*\{[^@]*\.ia-settings\s+\.lms-chip-group\s+\.lms-chip-row\s*\{[^}]*display:\s*grid;[^}]*grid-template-columns:\s*repeat\(5,\s*minmax\(0,\s*1fr\)\);/s,
    "Provider chips must use a balanced 5-column desktop grid inside @container settings (min-width: 47rem)",
  );
  assert.match(
    modelsCss,
    /\.ia-settings\s+\.lms-chip-group\s+\.lms-chip-row\s+\.lms-chip\s*\{[^}]*justify-content:\s*center;[^}]*white-space:\s*nowrap;/s,
    "Desktop provider chips must stay centered and single-line inside equal grid tracks",
  );

  // Agent mobile: preserve iOS Safari 16px focus-zoom safety while tightening line-height/padding for 6 whole 22px lines
  const mobileBlock = agentCss.slice(agentCss.indexOf("@media (max-width: 768px)"));
  assert.match(mobileBlock, /textarea\.ia-agent-md-textarea[^{]*\{[^}]*font-size:\s*max\(16px,\s*1rem\);/s);
  assert.match(
    mobileBlock,
    /textarea\.ia-agent-md-textarea\s*\{[^}]*min-height:\s*148px;[^}]*padding:\s*0;[^}]*border:\s*8px\s+solid\s+transparent;[^}]*border-inline-width:\s*10px;[^}]*line-height:\s*1\.375;/s,
  );
  assert.match(
    mobileBlock,
    /textarea\.ia-agent-md-textarea:focus\s*\{[^}]*border-color:\s*transparent;[^}]*outline:\s*2px\s+solid/s,
  );
  assert.match(agentCss, /@media\s*\(pointer:\s*coarse\)\s*\{[^}]*textarea\.ia-agent-md-textarea\s*\{[^}]*resize:\s*none;/s);

  // Reset template ghost button keeps honest disabled state with legible contrast
  assert.match(
    agentCss,
    /\.ia-agent-footer-actions\s+\.cp-btn--ghost:disabled\s*\{[^}]*opacity:\s*0\.72;/s,
  );
});
