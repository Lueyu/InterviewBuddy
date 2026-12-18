import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api } from "../src/api/client.ts";
import { knowledgeApi } from "../src/api/knowledge.ts";
import { podcastApi } from "../src/api/podcasts.ts";
import { BenchmarkCard } from "../src/interview/chat/DataCards.tsx";
import InterviewNotes from "../src/interview/library/InterviewNotes.tsx";
import Library from "../src/interview/library/Library.tsx";
import Podcasts from "../src/interview/library/Podcasts.tsx";
import { usePodcastAudio } from "../src/podcasts/usePodcastAudio.ts";

const mounted = new WeakMap();

function setupEnv(t, { withDocument = false } = {}) {
  const prior = {
    window: globalThis.window,
    document: globalThis.document,
    sessionStorage: globalThis.sessionStorage,
    localStorage: globalThis.localStorage,
    URL: globalThis.URL,
  };
  const win = Object.assign(new EventTarget(), {
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    localStorage: {
      getItem() {
        return null;
      },
      setItem() {},
      removeItem() {},
    },
    matchMedia() {
      return { matches: false, addEventListener() {}, removeEventListener() {} };
    },
  });
  globalThis.window = win;
  if (withDocument) {
    globalThis.document = Object.assign(new EventTarget(), { visibilityState: "visible" });
  }
  globalThis.localStorage = win.localStorage;
  globalThis.sessionStorage = {
    getItem() {
      return null;
    },
    setItem() {},
    removeItem() {},
  };
  let urlSeq = 0;
  const revoked = [];
  class MockURL extends prior.URL {
    static createObjectURL() {
      urlSeq += 1;
      return `blob:mock-${urlSeq}`;
    }
    static revokeObjectURL(url) {
      revoked.push(url);
    }
  }
  globalThis.URL = MockURL;
  mounted.set(t, []);
  t.after(async () => {
    await act(async () => {
      for (const view of mounted.get(t)) view.unmount();
    });
    Object.assign(globalThis, prior);
  });
  return { revoked };
}

function makeFakeAudio() {
  const target = new EventTarget();
  let _src = "";
  let _defaultRate = 1.0;
  let _rate = 1.0;
  let _paused = true;
  let _ended = false;
  let _currentTime = 0;
  let _duration = Number.NaN;
  const calls = { play: 0, pause: 0, load: 0, ratesOnPlay: [] };
  const audio = {
    addEventListener: target.addEventListener.bind(target),
    removeEventListener: target.removeEventListener.bind(target),
    dispatchEvent: target.dispatchEvent.bind(target),
    readyState: 4,
    get src() {
      return _src;
    },
    set src(val) {
      _src = val;
      // Mirror HTMLMediaElement resource selection resetting playbackRate to defaultPlaybackRate.
      _rate = _defaultRate;
      _ended = false;
    },
    removeAttribute(name) {
      if (name === "src") _src = "";
    },
    load() {
      calls.load += 1;
      _rate = _defaultRate;
    },
    get defaultPlaybackRate() {
      return _defaultRate;
    },
    set defaultPlaybackRate(v) {
      _defaultRate = v;
    },
    get playbackRate() {
      return _rate;
    },
    set playbackRate(v) {
      _rate = v;
    },
    get paused() {
      return _paused;
    },
    get ended() {
      return _ended;
    },
    set ended(v) {
      _ended = v;
    },
    get currentTime() {
      return _currentTime;
    },
    set currentTime(v) {
      _currentTime = v;
    },
    get duration() {
      return _duration;
    },
    set duration(v) {
      _duration = v;
    },
    play() {
      calls.play += 1;
      calls.ratesOnPlay.push({ rate: _rate, defaultRate: _defaultRate });
      _paused = false;
      _ended = false;
      return Promise.resolve();
    },
    pause() {
      calls.pause += 1;
      _paused = true;
    },
    calls,
  };
  return audio;
}

function makeFakeDialog() {
  return {
    open: false,
    showModal() {
      this.open = true;
    },
    close() {
      this.open = false;
    },
  };
}

function collectText(node) {
  if (node == null || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join("");
  if (typeof node === "object") {
    if ("children" in node && node.children != null) return collectText(node.children);
    if ("props" in node && node.props?.children != null) return collectText(node.props.children);
  }
  return "";
}

async function mountView(t, element, { route, createNodeMock } = {}) {
  let view;
  await act(async () => {
    const wrapped = route ? h(MemoryRouter, { initialEntries: [route] }, element) : element;
    view = create(wrapped, createNodeMock ? { createNodeMock } : undefined);
  });
  await act(async () => {
    await Promise.resolve();
  });
  mounted.get(t).push(view);
  return view;
}

function makeBenchmarkRows8() {
  return [
    {
      skill: { key: "rag", name: "RAG 检索与重排" },
      target_level: 4.0,
      current_level: 4.2,
      weight_pct: 15,
      status: "MEETS",
      evidence_coverage: 3,
    },
    {
      skill: { key: "agent", name: "Agent 编排" },
      target_level: 4.0,
      current_level: 3.96,
      weight_pct: 15,
      status: "BELOW",
      evidence_coverage: 2,
    },
    {
      skill: { key: "eval", name: "评测体系" },
      target_level: 3.5,
      current_level: 0,
      weight_pct: 10,
      status: " unknown ",
      evidence_coverage: 0,
    },
    {
      skill: { key: "prompt", name: "提示工程" },
      target_level: 3.5,
      current_level: 3.5,
      weight_pct: 10,
      status: "MEETS",
      evidence_coverage: 2,
    },
    {
      skill: { key: "safety", name: "安全与护栏" },
      target_level: 3.5,
      current_level: Number.NaN,
      weight_pct: Number.NaN,
      status: "BELOW",
      evidence_coverage: 1,
    },
    {
      skill: { key: "serving", name: "推理部署" },
      target_level: 3.5,
      current_level: -1,
      weight_pct: 10,
      status: "BELOW",
      evidence_coverage: 2,
    },
    {
      skill: { key: "memory", name: "记忆架构" },
      target_level: 4.5,
      current_level: 2.1,
      weight_pct: 15,
      status: "BELOW",
      evidence_coverage: 2,
    },
    {
      skill: { key: "ops", name: "可观测性" },
      target_level: 3.0,
      current_level: null,
      weight_pct: 10,
      status: "UNKNOWN",
      evidence_coverage: 0,
    },
    // Invalid target_level === 0 must be excluded so it cannot inflate pass counts.
    {
      skill: { key: "zero-target", name: "无效零目标域" },
      target_level: 0,
      current_level: 0,
      weight_pct: 5,
      status: "MEETS",
      evidence_coverage: 2,
    },
  ];
}

test("BenchmarkCard keeps all 8 seed domains in EvidenceGauge/summary/details and never leaks 0 for UNKNOWN", async (t) => {
  setupEnv(t);
  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/benchmark") {
      return {
        standard: { role: "AI Engineer", level: "Senior", is_seed: true },
        rows: makeBenchmarkRows8(),
      };
    }
    throw new Error(`Unexpected GET ${reqPath}`);
  });

  const view = await mountView(t, h(BenchmarkCard), { route: "/" });
  const text = collectText(view.toJSON());

  // Domain #7 ("记忆架构", 2.1 vs 4.5, gap 2.4) is the largest gap — must NOT be truncated by slice(0, 6)!
  assert.match(text, /优先检查「记忆架构」/);
  assert.match(text, /还有 4 个维度缺少证据/);
  assert.match(text, /4\s*\/\s*8/);
  assert.doesNotMatch(text, /无效零目标域/);
  assert.doesNotMatch(text, /实测 0\b/, "<details> must never render '实测 0' for UNKNOWN rows");
  assert.doesNotMatch(text, /LNaN|L-1\.0/);
  assert.doesNotMatch(text, /匹配度按岗位权重计算/);
  assert.doesNotMatch(text, /域 UNKNOWN/);

  // Inspect <details> list items: all 8 valid rows present, UNKNOWN rows explicitly display UNKNOWN
  const detailItems = view.root.findByProps({ className: "ia-chat-data-list" }).findAllByType("li");
  assert.equal(detailItems.length, 8);
  const evalLi = detailItems.find((li) => collectText(li).includes("评测体系"));
  assert.ok(evalLi);
  assert.match(collectText(evalLi), /实测\s+UNKNOWN/);
});

test("usePodcastAudio clamps playbackRate, persists across load/play/replay/reset, and sanitizes non-finite durations", async (t) => {
  setupEnv(t, { withDocument: true });
  const fakeAudio = makeFakeAudio();
  const progressCalls = [];
  let hook;

  function Harness() {
    hook = usePodcastAudio({
      load: async () => new Blob(["fake-mp3-bytes"], { type: "audio/mpeg" }),
      progress: (id, pos, flush) => progressCalls.push({ id, pos, flush }),
      ended: () => {},
    });
    return h("audio", { ref: hook.element });
  }

  await mountView(t, h(Harness), {
    createNodeMock: (el) => (el.type === "audio" ? fakeAudio : null),
  });

  // Clamping & NaN guard
  await act(async () => {
    hook.setPlaybackRate(5.0);
  });
  assert.equal(hook.playbackRate, 2.0);
  await act(async () => {
    hook.setPlaybackRate(0.2);
  });
  assert.equal(hook.playbackRate, 0.75);
  await act(async () => {
    hook.setPlaybackRate(Number.NaN);
  });
  assert.equal(hook.playbackRate, 0.75);
  await act(async () => {
    hook.setPlaybackRate(1.35);
  });
  assert.equal(hook.playbackRate, 1.35);
  assert.equal(fakeAudio.playbackRate, 1.35);
  assert.equal(fakeAudio.defaultPlaybackRate, 1.35);

  // Non-finite / negative duration sanitized on select() and seek()
  await act(async () => {
    hook.select(
      {
        id: 11,
        title: "无效时长测试",
        topic: "RAG",
        status: "ready",
        duration_seconds: -20,
        position_seconds: 0,
        familiarity: "unmarked",
      },
      0,
      false,
    );
  });
  assert.equal(hook.duration, 0);
  await act(async () => {
    hook.seek(45);
  });
  assert.equal(hook.position, 0, "seek must clamp to 0 when duration is 0/negative");

  // Select real episode with autoplay -> fetchSource sets src -> rate must stay 1.35
  await act(async () => {
    hook.select(
      {
        id: 12,
        title: "Agent 调度架构",
        topic: "Agent",
        status: "ready",
        duration_seconds: 180,
        position_seconds: 30,
        familiarity: "unmarked",
      },
      30,
      true,
    );
    await Promise.resolve();
    await Promise.resolve();
  });
  assert.equal(fakeAudio.playbackRate, 1.35);
  assert.equal(fakeAudio.defaultPlaybackRate, 1.35);
  assert.ok(fakeAudio.calls.ratesOnPlay.length >= 1);
  assert.equal(fakeAudio.calls.ratesOnPlay.at(-1).rate, 1.35);

  // loadedmetadata with Infinity duration falls back to episode duration & preserves rate
  await act(async () => {
    fakeAudio.duration = Number.POSITIVE_INFINITY;
    fakeAudio.dispatchEvent(new Event("loadedmetadata"));
  });
  assert.equal(hook.duration, 180);
  assert.equal(fakeAudio.currentTime, 30);
  assert.equal(fakeAudio.playbackRate, 1.35);

  // Replay after ended preserves rate
  await act(async () => {
    fakeAudio.ended = true;
    hook.play();
    fakeAudio.dispatchEvent(new Event("playing"));
  });
  assert.equal(fakeAudio.playbackRate, 1.35);
  assert.equal(fakeAudio.defaultPlaybackRate, 1.35);

  // reset() keeps DOM playbackRate synchronized with hook state
  await act(async () => {
    hook.reset();
  });
  assert.equal(fakeAudio.playbackRate, 1.35);
  assert.equal(fakeAudio.defaultPlaybackRate, 1.35);
  assert.equal(hook.duration, 0);
});

test("Podcasts online player renders crisp speed radio pills, hides offline/ZIP controls, disables waveform scrub on zero duration, and syncs mini-bar", async (t) => {
  setupEnv(t, { withDocument: true });
  const fakeAudio = makeFakeAudio();
  const fakeDialog = makeFakeDialog();

  let episodes = [
    {
      id: 21,
      title: "RAG 重排架构详解",
      topic: "RAG",
      status: "ready",
      duration_seconds: 240,
      position_seconds: 40,
      familiarity: "unfamiliar",
      script_text: "脚本正文",
    },
    {
      id: 22,
      title: "零时长边界测试",
      topic: "Eval",
      status: "ready",
      duration_seconds: 0,
      position_seconds: 0,
      familiarity: "unmarked",
      script_text: "",
    },
  ];

  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/podcasts") return { episodes, playlists: [] };
    throw new Error(`Unexpected GET ${reqPath}`);
  });
  t.mock.method(podcastApi, "audio", async () => new Blob(["audio-data"], { type: "audio/mpeg" }));
  t.mock.method(podcastApi, "update", async () => ({}));

  const view = await mountView(t, h(Podcasts), {
    route: "/library/podcasts?episode=21",
    createNodeMock: (el) => {
      if (el.type === "audio") return fakeAudio;
      if (el.type === "dialog") return fakeDialog;
      return null;
    },
  });

  // Offline download / ZIP export / device copies UI must be completely removed
  const fullText = collectText(view.toJSON());
  assert.doesNotMatch(fullText, /下载与设备副本|保存音频到此设备|查看设备副本|导出当前范围 MP3/);

  // Verify crisp speed radio pills map 1:1 to exact speeds
  const speedGroup = view.root.findByProps({ "data-testid": "podcast-speed-pills" });
  assert.equal(speedGroup.props.role, "radiogroup");
  const expectedPills = [
    ["0.8x", "0.8x 倍速"],
    ["1.0x", "1.0x 倍速"],
    ["1.25x", "1.25x 倍速"],
    ["1.5x", "1.5x 倍速"],
  ];
  const speedRadios = () => speedGroup.findAllByProps({ role: "radio" });
  assert.equal(speedRadios().length, 4, "Speed radio group must expose 4 presets");
  for (const [label, expectedReadout] of expectedPills) {
    const btn = speedRadios().find((b) => collectText(b).trim() === label);
    assert.ok(btn, `speed pill ${label} must exist`);
    await act(async () => {
      btn.props.onClick();
    });
    const readout = collectText(view.root.findByProps({ className: "cp-pod-speed-readout" }));
    assert.equal(readout.trim(), expectedReadout);
    assert.equal(
      speedRadios().find((b) => collectText(b).trim() === label)?.props["aria-checked"],
      true,
    );
  }

  // Keyboard navigation wraps cleanly across presets
  const maxBtn = speedRadios().find((b) => collectText(b).trim() === "1.5x");
  await act(async () => {
    maxBtn.props.onKeyDown({ key: "ArrowLeft", preventDefault() {} });
  });
  assert.equal(
    collectText(view.root.findByProps({ className: "cp-pod-speed-readout" })).trim(),
    "1.25x 倍速",
  );
  await act(async () => {
    speedRadios()[2].props.onKeyDown({ key: "End", preventDefault() {} });
  });
  assert.equal(
    collectText(view.root.findByProps({ className: "cp-pod-speed-readout" })).trim(),
    "1.5x 倍速",
  );

  // Close player -> mini-bar shows synced title & speed cycle wraps 1.5x -> 0.8x
  const collapseBtn = view.root
    .findAllByType("button")
    .find((b) => collectText(b).trim() === "收起播放器");
  assert.ok(collapseBtn);
  await act(async () => {
    collapseBtn.props.onClick();
  });
  const miniBar = view.root.findByProps({ "aria-label": "播客迷你播放器" });
  assert.match(collectText(miniBar), /RAG 重排架构详解/);
  const speedCycleBtn = view.root.findByProps({ "aria-label": "切换倍速" });
  assert.equal(collectText(speedCycleBtn).trim(), "1.5x");
  await act(async () => {
    speedCycleBtn.props.onClick();
  });
  assert.equal(collectText(view.root.findByProps({ "aria-label": "切换倍速" })).trim(), "0.8x");

  // Audio error while mini-bar is collapsed must surface exactly one alert
  await act(async () => {
    fakeAudio.dispatchEvent(new Event("error"));
  });
  const audioAlerts = view.root
    .findAllByProps({ role: "alert" })
    .filter((node) => collectText(node).includes("音频无法播放，请重试"));
  assert.equal(audioAlerts.length, 1);

  // Open zero-duration episode #22: LiveWaveform must NOT be an interactive slider, range & ±15s disabled
  const viewZero = await mountView(t, h(Podcasts), {
    route: "/library/podcasts?episode=22",
    createNodeMock: (el) => {
      if (el.type === "audio") return makeFakeAudio();
      if (el.type === "dialog") return makeFakeDialog();
      return null;
    },
  });
  const waveSliders = viewZero.root.findAllByProps({
    role: "slider",
    "aria-label": "播放进度波形条",
  });
  assert.equal(waveSliders.length, 0, "LiveWaveform must not mount as slider when duration === 0");
  const rangeInput = viewZero.root.findByProps({ type: "range" });
  assert.equal(rangeInput.props.disabled, true);
  const back15 = viewZero.root.findAllByType("button").find((b) => collectText(b).includes("15s"));
  assert.equal(back15.props.disabled, true);
});

test("InterviewNotes renders untrusted XSS strictly as escaped text and keeps RL feedback toast visible after dismiss", async (t) => {
  setupEnv(t);
  const xssPayload =
    '<script>alert("xss")</script><img src=x onerror="alert(2)">\n超长无空格URL_https://example.com/' +
    "a".repeat(120);
  let admittedState = [
    {
      id: 81,
      question_id: 81,
      short_code: "Q-W5-81",
      title: "如何防止 RAG 检索注入？",
      topic: "safety",
      difficulty: 4,
      trace_id: 701,
      ai_action: "ADAPT",
      confidence: 0.92,
      ai_rationale: xssPayload,
      matched_project: "HybridRAG Engine",
      answer_markdown: "隔离外部文档指令并校验来源。\n\n<script>alert('bad')</script>",
    },
  ];

  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/bank/curation/admitted") return { items: admittedState, total: admittedState.length };
    if (reqPath === "/bank/curation/filtered") return { items: [], total: 0, window_days: 30 };
    if (reqPath === "/bank/interview-sets") return { items: [] };
    throw new Error(`Unexpected GET ${reqPath}`);
  });
  t.mock.method(api, "post", async (reqPath) => {
    if (reqPath === "/bank/curation/701/feedback") {
      admittedState = [];
      return { trace_id: 701, action: "dismiss", explicit_reward: -1, archived: true };
    }
    throw new Error(`Unexpected POST ${reqPath}`);
  });

  const view = await mountView(t, h(InterviewNotes), { route: "/library/notes" });

  // Untrusted XSS payload must be rendered strictly as text, zero injected <script>/<img> nodes
  assert.equal(view.root.findAllByType("script").length, 0);
  assert.ok(
    view.root
      .findAllByType("img")
      .every((img) => img.props.onError == null && img.props.src !== "x"),
  );
  const rationaleBox = view.root.findByProps({ "data-testid": "curation-rationale-701" });
  assert.match(collectText(rationaleBox), /alert\("xss"\)/);

  // Dismissing records RL -1 and keeps status toast visible
  const dismissBtn = view.root.findByProps({ "data-testid": "curation-dismiss-701" });
  await act(async () => {
    dismissBtn.props.onClick();
    await Promise.resolve();
    await Promise.resolve();
  });
  const statusNotices = view.root
    .findAllByProps({ role: "status" })
    .map((n) => collectText(n).trim());
  assert.ok(
    statusNotices.some((msg) => msg.includes("不适合我")),
    "Dismiss feedback status notice must remain visible",
  );
});

test("Library avoids 0 flash while loading podcasts and every --cp-* var in library.css exists in tokens-v4.css", async (t) => {
  setupEnv(t);
  t.mock.method(knowledgeApi, "getSummary", async () => ({
    counts_by_kind: { uploaded_file: 0, library_note: 0, library_question: 0, library_interview_set: 0, project_dossier: 0, jd_source: 0 },
    total_ready: 0,
  }));
  let resolveSummary;
  const summaryPending = new Promise((resolve) => {
    resolveSummary = resolve;
  });

  t.mock.method(api, "get", async (reqPath) => {
    if (reqPath === "/library/summary") return summaryPending;
    throw new Error(`Unexpected GET ${reqPath}`);
  });

  const view = await mountView(
    t,
    h(Routes, null, h(Route, { path: "/library", element: h(Library) })),
    { route: "/library" },
  );

  // While /library/summary is still loading, podcasts card must show "—", NEVER flash "0 期节目"
  const podcastsCard = view.root.findByProps({
    "data-testid": "bento-card-podcasts",
  });
  const loadingText = collectText(podcastsCard);
  assert.match(loadingText, /—/);
  assert.doesNotMatch(loadingText, /\b0\s*期/);

  // Resolve summary -> now shows 2 期节目 and featured episode title
  await act(async () => {
    resolveSummary({
      counts: {
        memory: 0,
        core_memory: 0,
        projects: 1,
        questions: 12,
        wrong_questions: 2,
        admitted_notes: 0,
        interview_sets: 0,
        notes: 0,
        study_notes: 2,
        podcasts_previewable: 2,
        materials: 4,
        history: 3,
        dream_pending: 1,
      },
      recent_note_titles: [],
      audio_capabilities: { tts_configured: true, asr_configured: false },
      podcasts: {
        episodes: [
          {
            id: 1,
            title: "RAG 调优复盘",
            topic: "RAG",
            status: "ready",
            duration_seconds: 180,
            position_seconds: 45,
          },
          {
            id: 2,
            title: "Agent 状态机",
            topic: "Agent",
            status: "ready",
            duration_seconds: 200,
            position_seconds: 0,
          },
        ],
        playlists: [],
      },
    });
    await Promise.resolve();
    await Promise.resolve();
  });
  const loadedText = collectText(
    view.root.findByProps({ "data-testid": "bento-card-podcasts" }),
  );
  assert.match(loadedText, /2\s*期节目/);
  assert.match(loadedText, /RAG 调优复盘/);

  // Programmatic CSS token parity & cleanup check across library.css and library-v3-bento.css
  const libraryCss = readFileSync(path.resolve("src/interview/library/library.css"), "utf8");
  const bentoCss = readFileSync(path.resolve("src/interview/library/library-v3-bento.css"), "utf8");
  const tokensCss = readFileSync(path.resolve("src/interview/styles/tokens-v4.css"), "utf8");
  const definedTokens = new Set(
    [...tokensCss.matchAll(/(--cp-[a-z0-9-]+)\s*:/gi)].map((m) => m[1]),
  );
  const referencedTokens = [
    ...new Set([
      ...[...libraryCss.matchAll(/var\((--cp-[a-z0-9-]+)/gi)].map((m) => m[1]),
      ...[...bentoCss.matchAll(/var\((--cp-[a-z0-9-]+)/gi)].map((m) => m[1]),
    ]),
  ];
  assert.ok(referencedTokens.length >= 20, "expected W5/v3 styles to reference --cp-* tokens");
  const missingTokens = referencedTokens.filter((tok) => !definedTokens.has(tok));
  assert.deepEqual(
    missingTokens,
    [],
    `undefined --cp-* tokens in library css: ${missingTokens.join(", ")}`,
  );
  assert.match(libraryCss, /\.cp-lib-grid-6\s+\.ial-destination/);
  assert.match(libraryCss, /\.cp-split-source[\s\S]*overflow-wrap:\s*anywhere/);
  assert.match(libraryCss, /\.ial-button\.ial-primary\s+\.ial-icon[\s\S]*invert\(1\)/);
  assert.match(
    libraryCss,
    /\[data-interview-theme="dark"\]\s+\.ial-page\s+\.ial-button\.ial-primary\s+\.ial-icon[\s\S]*invert\(0\.12\)/,
  );
  assert.match(libraryCss, /\.ial-head\s*>\s*\.ial-button[\s\S]*white-space:\s*nowrap/);

  const notesSrc = readFileSync(path.resolve("src/interview/library/InterviewNotes.tsx"), "utf8");
  assert.doesNotMatch(notesSrc, /window\.(confirm|prompt)/);
});
