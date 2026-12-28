import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { api } from "../src/api/client.ts";
import { knowledgeApi } from "../src/api/knowledge.ts";
import { setLocale } from "../src/i18n.ts";
import { safeCopyText } from "../src/interview/kit/clipboard.ts";
import { CoachRetakeCard } from "../src/interview/chat/CoachRetakeCard.tsx";
import { InChatBankCommitCard } from "../src/interview/chat/InChatBankCommitCard.tsx";
import { IngestProgressCard } from "../src/interview/chat/IngestProgressCard.tsx";
import { MemoryWritePill, memoryTypeLabel } from "../src/interview/chat/MemoryWritePill.tsx";
import { PolicyDecisionCard } from "../src/interview/chat/PolicyDecisionCard.tsx";
import { CurriculumImportModal } from "../src/interview/library/CurriculumImportModal.tsx";
import InterviewNotes from "../src/interview/library/InterviewNotes.tsx";
import ShortlistedJdsPanel, { skillHitLabel } from "../src/interview/library/ShortlistedJdsPanel.tsx";
import { ALLOWED_SETTINGS_FOCUS } from "../src/interview/routes.ts";
import { LocalModelSetupPanel } from "../src/interview/settings/ModelsRegistryPanel.tsx";
import { RagRetrievalSection } from "../src/interview/settings/RagRetrievalSection.tsx";
import { TwinProfile } from "../src/interview/settings/TwinProfile.tsx";
import { AnnotatedCodeBlock } from "../src/interview/study-pane/AnnotatedCodeBlock.tsx";
import { StudySrsPanel } from "../src/interview/study-pane/StudySrsPanel.tsx";
import { VoiceBattleReportView } from "../src/interview/voice/VoiceBattleReportView.tsx";
import { OsCommandTerminal } from "../src/public/PublicChrome.tsx";

function collectText(node) {
  if (!node) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(" ");
  if (node.children) return node.children.map(collectText).join(" ");
  return "";
}

function flush() {
  return new Promise((r) => setTimeout(r, 0));
}

function setupBasicDom(t) {
  const prev = {
    window: globalThis.window,
    document: globalThis.document,
    navigator: globalThis.navigator,
    localStorage: globalThis.localStorage,
    sessionStorage: globalThis.sessionStorage,
    fetch: globalThis.fetch,
  };
  globalThis.fetch = async (url) => {
    const p = String(url);
    if (p.includes("/settings/models")) {
      return Response.json({
        default_model_id: null,
        fast_model_id: null,
        models: [],
        local_byok_only: false,
        has_cloud_byok: false,
      });
    }
    if (p.includes("/settings/rag")) {
      return Response.json({
        editable: true,
        deployment_mode: "local_self_hosted",
        active_mode: "lexical_only",
        configured: false,
        doc_count: 3,
        stale_doc_count: 0,
        reindex: { running: false, total: 0, done: 0, failed: 0 },
      });
    }
    if (p.includes("/auth/llm-sharing")) {
      return Response.json({ enabled: false });
    }
    return Response.json({ items: [] });
  };
  const makeStore = () => {
    const map = new Map();
    return {
      getItem: (k) => (map.has(k) ? map.get(k) : null),
      setItem: (k, v) => map.set(k, String(v)),
      removeItem: (k) => map.delete(k),
      clear: () => map.clear(),
    };
  };
  const ls = makeStore();
  const ss = makeStore();
  globalThis.localStorage = ls;
  globalThis.sessionStorage = ss;
  globalThis.window = Object.assign(new EventTarget(), {
    localStorage: ls,
    sessionStorage: ss,
    location: { origin: "http://127.0.0.1:5173", hash: "", assign: () => {} },
    innerWidth: 1440,
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
  });
  globalThis.document = {
    documentElement: { setAttribute() {}, dataset: {} },
    body: {
      appendChild() {},
      removeChild() {},
    },
    createElement: () => ({
      value: "",
      style: {},
      setAttribute() {},
      select() {},
    }),
    execCommand: () => false,
    querySelector: () => null,
  };
  t.after(() => {
    setLocale("zh-CN");
    globalThis.window = prev.window;
    globalThis.document = prev.document;
    if (prev.navigator === undefined) delete globalThis.navigator;
    else Object.defineProperty(globalThis, "navigator", { configurable: true, value: prev.navigator });
    globalThis.localStorage = prev.localStorage;
    globalThis.sessionStorage = prev.sessionStorage;
    globalThis.fetch = prev.fetch;
  });
}

test("T4-01: ShortlistedJdsPanel renders and filters object skill_hits without React crash", async (t) => {
  setupBasicDom(t);
  assert.equal(skillHitLabel("RAG"), "RAG");
  assert.equal(skillHitLabel({ skill_key: "rag", skill_name: "Hybrid RAG", hits: 3 }), "Hybrid RAG");
  assert.equal(skillHitLabel({ skill_key: "mcp_tools", hits: 1 }), "mcp_tools");

  t.mock.method(knowledgeApi, "listJds", async () => ({
    target_jd: null,
    items: [
      {
        id: 101,
        title: "Senior AI Agent Engineer",
        company: "MiniMax",
        role: "Agent Engineer",
        level: "senior_3_5",
        status: "READY",
        collection_state: "SHORTLISTED",
        created_at: "2026-12-18T10:00:00Z",
        skill_hits: [
          { skill_key: "rag", skill_name: "Hybrid RAG", hits: 4 },
          { skill_key: "mcp_tools", hits: 2 },
          "Context Engineering",
        ],
      },
    ],
  }));

  let view;
  await act(async () => {
    view = create(h(MemoryRouter, null, h(ShortlistedJdsPanel)));
    await flush();
  });

  const text = collectText(view.toJSON());
  assert.match(text, /Hybrid RAG/);
  assert.match(text, /mcp_tools/);
  assert.match(text, /Context Engineering/);
  assert.doesNotMatch(text, /\[object Object\]/);

  // Search filters across object skill_hits cleanly
  const searchInput = view.root.find((n) => n.type === "input" && n.props.type === "search");
  await act(async () => {
    searchInput.props.onChange({ target: { value: "hybrid rag" } });
  });
  assert.ok(view.root.findByProps({ "data-testid": "jd-card-101" }));
  view.unmount();
});

test("T4-03: PolicyDecisionCard uploads under 'files' field and displays HITL FAILED status cleanly", async (t) => {
  setupBasicDom(t);
  const uploadCalls = [];
  t.mock.method(api, "upload", async (url, formData) => {
    uploadCalls.push({ url, keys: Array.from(formData.keys()) });
    return { items: [{ id: 1 }] };
  });

  let uploadView;
  await act(async () => {
    uploadView = create(
      h(
        MemoryRouter,
        null,
        h(PolicyDecisionCard, {
          card: {
            card_kind: "upload_handoff",
            upload_target: "knowledge_document",
            title: "上传文档到知识库",
          },
        }),
      ),
    );
  });
  const fileInput = uploadView.root.find((n) => n.type === "input" && n.props.type === "file");
  const fakeFile = new File(["# Notes"], "rag.md", { type: "text/markdown" });
  await act(async () => {
    await fileInput.props.onChange({ target: { files: [fakeFile] } });
  });
  assert.equal(uploadCalls.length, 1);
  assert.equal(uploadCalls[0].url, "/knowledge/documents");
  assert.deepEqual(uploadCalls[0].keys, ["files"]);
  uploadView.unmount();

  // HITL FAILED status renders explicit failure badge & detail (not Rejected / Pending)
  let failedView;
  await act(async () => {
    failedView = create(
      h(
        MemoryRouter,
        null,
        h(PolicyDecisionCard, {
          proposal: {
            invocation_id: 77,
            tool_name: "propose_resource_change",
            side_effect_level: "PROPOSAL_WRITE",
            idempotency_key: "fail-key-77",
            status: "FAILED",
            title: "写入技能文件",
            summary: "保存自定义 Skill",
            result: { ok: false, message: "磁盘权限不足，未写入" },
            revision: 2,
          },
        }),
      ),
    );
  });
  const failedText = collectText(failedView.toJSON());
  assert.match(failedText, /执行失败/);
  assert.match(failedText, /磁盘权限不足，未写入/);
  assert.doesNotMatch(failedText, /已驳回/);
  assert.ok(failedView.root.findByProps({ "data-hitl-status": "FAILED" }));
  failedView.unmount();
});

test("T4-04 & T4-05: TwinProfile default Voice Mock CTA navigates to /exam?voice=1 and VoiceBattleReportView links to /library/materials?tab=docs", async (t) => {
  setupBasicDom(t);
  let lastLoc = "";
  function LocationSpy() {
    const loc = useLocation();
    lastLoc = `${loc.pathname}${loc.search}`;
    return null;
  }

  const mockProfile = {
    pack: { id: "ai-engineering", label_zh: "AI Agent 工程", label_en: "AI Engineering" },
    domains: [],
    facts: [],
    habits: [],
    jd_battleground: {
      type: "jd_battleground_card",
      target_role: "AI Agent Engineer",
      green_home: [{ requirement: "RAG", evidence: "Code proof" }],
      yellow_defense: [],
      red_danger: [],
    },
    narratives: { pitch_1m: "1m", narrative_3m: "3m", deep_dive_10m: "10m" },
  };

  let twinView;
  await act(async () => {
    twinView = create(
      h(
        MemoryRouter,
        { initialEntries: ["/twin"] },
        h(
          Routes,
          null,
          h(Route, {
            path: "*",
            element: h("div", null, h(LocationSpy), h(TwinProfile, { initialProfile: mockProfile, initialTab: "projects" })),
          }),
        ),
      ),
    );
  });
  // Open JD drawer if collapsed, then click Start Voice Mock button
  const jdToggle = twinView.root.findAll((n) => n.type === "button" && collectText(n).includes("展开"));
  if (jdToggle.length > 0) {
    await act(async () => {
      jdToggle[0].props.onClick();
    });
  }
  const voiceBtns = twinView.root.findAll((n) => n.type === "button" && collectText(n).includes("开始语音模拟面"));
  assert.ok(voiceBtns.length > 0, "Expected Start Voice Mock button inside TwinProfile");
  await act(async () => {
    voiceBtns[0].props.onClick();
  });
  assert.match(lastLoc, /^\/exam\?voice=1&minutes=(15|30|45)$/);
  twinView.unmount();

  // T4-05: VoiceBattleReportView RAG doc links point to /library/materials?tab=docs(&doc=ID)
  let reportView;
  await act(async () => {
    reportView = create(
      h(
        MemoryRouter,
        null,
        h(VoiceBattleReportView, {
          report: {
            exam_id: 12,
            generation_mode: "llm",
            overall_score: 82,
            rag_references: [
              { doc_id: 42, title: "Hybrid RAG 设计", snippet: "RRF 融合" },
              { doc_id: 0, title: "未编号资料", snippet: "" },
            ],
            dimensions: [],
          },
        }),
      ),
    );
  });
  const links = reportView.root.findAll((n) => n.type === "a");
  const hrefs = links.map((a) => a.props.href);
  assert.ok(hrefs.includes("/library/materials?tab=docs&doc=42"), `Expected doc=42 link, got ${hrefs}`);
  assert.ok(hrefs.includes("/library/materials?tab=docs"), `Expected fallback docs link, got ${hrefs}`);
  assert.ok(!hrefs.some((href) => String(href).includes("/library/knowledge")));
  reportView.unmount();
});

test("T4-06 & T4-07: StudySrsPanel guards stale verdict; IngestProgressCard polls live status in queued_offline", async (t) => {
  setupBasicDom(t);
  const note = {
    id: 42,
    version_id: 1,
    note_id: 42,
    title: "Hybrid RAG",
    body: "",
    kind: "curriculum",
    mastery_status: "IN_PROGRESS",
    personal_notes_md: "",
    personal_notes_updated_at: null,
    sections: [],
    due_cards_count: 0,
    total_cards_count: 0,
    updated_at: "2026-12-18T12:00:00Z",
  };
  let srsView;
  await act(async () => {
    srsView = create(
      h(StudySrsPanel, {
        note,
        lessonCards: [],
        allDueCards: [],
        progress: null,
        cardsLoading: false,
        revealedAnswers: {},
        reviewingCardId: null,
        masteryGate: {
          active: false,
          status: "aborted",
          run_id: "mg-new-aborted",
          revision: 4,
          started_at: "2026-12-18T12:00:00Z",
          note_id: 42,
          note_title: "Hybrid RAG",
          card_ids: [],
          questions_per_gate: 3,
          pass_score: 80,
          missing_dimension_score_cap: 60,
          required_dimensions: [],
          current_round: 1,
          peeked: false,
          turns: [],
          last_verdict: {
            run_id: "mg-old-run",
            generation_mode: "llm",
            llm_calls: 1,
            tokens_used: 100,
            raw_score: 90,
            final_score: 90,
            capped: false,
            capped_reasons: [],
            missing_dimensions: [],
            peeked: false,
            verdict: "pass",
            passed: true,
            dimensions: [],
            weak_tags: [],
            summary: "Stale verdict from previous run",
            evaluated_at: "2026-12-18T11:00:00Z",
          },
        },
        gateBusy: false,
        onRevealCard: () => {},
        onReviewCard: () => {},
        onStartMasteryGate: () => {},
        onAbortMasteryGate: () => {},
        onJumpToLessonRead: () => {},
      }),
    );
  });
  assert.equal(srsView.root.findAllByProps({ "data-testid": "study-mastery-verdict-card" }).length, 0);
  srsView.unmount();

  // T4-07: IngestProgressCard queued_offline renders Refresh Status button & captures polled payload
  t.mock.method(api, "get", async (url) => {
    if (url === "/devices/tasks/dt_offline_7") {
      return {
        id: "dt_offline_7",
        status: "done",
        result: { summary: "已完成仓库扫描并生成项目卡" },
      };
    }
    return {};
  });
  let ingView;
  await act(async () => {
    ingView = create(
      h(
        MemoryRouter,
        null,
        h(IngestProgressCard, {
          card: {
            card_kind: "ingest_progress",
            stage: "queued_offline",
            title: "仓库导入排队中",
            task_id: "dt_offline_7",
            queued_offline: true,
          },
        }),
      ),
    );
  });
  const refreshBtn = ingView.root.findByProps({ "data-testid": "ingest-refresh-status-btn" });
  await act(async () => {
    await refreshBtn.props.onClick();
  });
  const ingText = collectText(ingView.toJSON());
  assert.match(ingText, /已完成仓库扫描并生成项目卡/);
  assert.equal(ingView.root.findByProps({ "data-policy-card-kind": "ingest_progress" }).props["data-ingest-stage"], "done");
  ingView.unmount();
});

test("T4-08, T4-09, T4-10: focus=rag wired, InterviewNotes loads ?batch=<id>, Composer accepts .pptx", async (t) => {
  setupBasicDom(t);
  assert.ok(ALLOWED_SETTINGS_FOCUS.includes("rag"));

  t.mock.method(api, "get", async (url) => {
    if (url === "/settings/rag") {
      return {
        editable: true,
        deployment_mode: "local_self_hosted",
        active_mode: "lexical_only",
        configured: false,
        doc_count: 3,
        stale_doc_count: 0,
        reindex: { running: false, total: 0, done: 0, failed: 0 },
      };
    }
    if (url === "/bank/imports/77") {
      return {
        id: 77,
        short_code: "IMP-77",
        status: "REVIEW",
        meta: { company: "ByteDance", level: "senior" },
        items: [{ id: 501, title: "讲讲你的 Multi-Agent 状态回滚机制", status: "DRAFT" }],
      };
    }
    return { items: [] };
  });

  let scrolled = false;
  let ragView;
  await act(async () => {
    ragView = create(h(RagRetrievalSection, { focused: true }), {
      createNodeMock: () => ({
        scrollIntoView: () => {
          scrolled = true;
        },
        focus: () => {},
      }),
    });
    await flush();
  });
  const ragSec = ragView.root.findByProps({ "data-testid": "rag-settings-section" });
  assert.equal(ragSec.props["data-focused"], "true");
  assert.equal(scrolled, true);
  ragView.unmount();

  // T4-09: InterviewNotes reads ?batch=77
  let notesView;
  await act(async () => {
    notesView = create(
      h(MemoryRouter, { initialEntries: ["/library/notes?batch=77"] }, h(InterviewNotes)),
    );
    await flush();
  });
  const batchPanel = notesView.root.findByProps({ "data-testid": "pending-batch-panel" });
  assert.match(collectText(batchPanel), /IMP-77/);
  assert.match(collectText(batchPanel), /Multi-Agent 状态回滚机制/);
  notesView.unmount();

  // T4-10: Composer.tsx includes .pptx in doc picker & accept attribute
  const composerSrc = readFileSync(path.resolve("src/interview/chat/Composer.tsx"), "utf8");
  assert.match(composerSrc, /triggerFilePicker\("[^"]*\.pptx[^"]*"\)/);
  assert.match(composerSrc, /accept="[^"]*\.pptx[^"]*"/);
});

test("T4-12, T4-13, T4-14, T5-01, T5-02, T4-15: Enum humanization, honest clipboard, a11y, tab label & locale cleanups", async (t) => {
  setupBasicDom(t);

  // T4-12: MemoryWritePill enum humanization
  assert.equal(memoryTypeLabel("KnowledgeGapSignal", false), "能力短板");
  assert.equal(memoryTypeLabel("KnowledgeGapSignal", true), "Knowledge Gap");
  assert.equal(memoryTypeLabel("ProjectUnderstanding", false), "项目理解");

  let pillView;
  await act(async () => {
    pillView = create(
      h(MemoryWritePill, {
        events: [
          {
            memory_id: 11,
            action: "created",
            tier: "long_term",
            mtype: "KnowledgeGapSignal",
            content: "HNSW 迭代扫描参数遗漏",
          },
        ],
      }),
    );
  });
  const toggleBtn = pillView.root.find((n) => n.type === "button" && n.props["aria-expanded"] === false);
  await act(async () => {
    toggleBtn.props.onClick();
  });
  const pillText = collectText(pillView.toJSON());
  assert.match(pillText, /能力短板/);
  assert.doesNotMatch(pillText, /KnowledgeGapSignal/);
  pillView.unmount();

  // T4-12: InChatBankCommitCard humanizes skill key & omits USER_PRIVATE
  let commitView;
  await act(async () => {
    commitView = create(
      h(
        MemoryRouter,
        null,
        h(InChatBankCommitCard, {
          sessionId: 1,
          staging: {
            import_id: 9,
            source_label: "MiniMax 一面",
            items: [
              {
                item_id: 1,
                order_no: 1,
                title: "RAG 召回率低怎么排查",
                suggested_skill_key: "rag",
                selected_to_save: true,
              },
            ],
          },
          onUpdated: () => {},
        }),
      ),
    );
  });
  const commitText = collectText(commitView.toJSON());
  assert.match(commitText, /RAG 与检索/);
  assert.doesNotMatch(commitText, /USER_PRIVATE/);
  commitView.unmount();

  // T4-13: CoachRetakeCard surfaces dismiss error without crashing
  let retakeView;
  await act(async () => {
    retakeView = create(
      h(
        MemoryRouter,
        null,
        h(CoachRetakeCard, {
          sessionId: 1,
          block: {
            id: "b1",
            title: "缓存穿透",
            delivery_issue: {
              habit_id: "hedge_language",
              user_quote: "可能大概吧",
              coach_tip: "去掉模糊词",
              memory_id: 88,
            },
          },
          onDismissHabit: async () => {
            throw new Error("Network timeout");
          },
        }),
      ),
    );
  });
  const dismissBtn = retakeView.root.findByProps({ "data-testid": "coach-retake-dismiss-habit-btn" });
  await act(async () => {
    await dismissBtn.props.onClick();
  });
  const dismissErr = retakeView.root.findByProps({ "data-testid": "coach-retake-dismiss-error" });
  assert.match(collectText(dismissErr), /Network timeout/);
  retakeView.unmount();

  // T4-14: safeCopyText falls back to execCommand on HTTP/non-clipboard origins & returns false when both fail
  delete globalThis.navigator;
  let execCalls = 0;
  globalThis.document.execCommand = (cmd) => {
    execCalls += 1;
    return cmd === "copy";
  };
  assert.equal(await safeCopyText("hello"), true);
  assert.equal(execCalls, 1);

  globalThis.document.execCommand = () => false;
  assert.equal(await safeCopyText("hello"), false);

  // T5-01: PublicChrome OsCommandTerminal copy button has explicit aria-label
  let termView;
  await act(async () => {
    termView = create(
      h(OsCommandTerminal, {
        powershell: "irm {ORIGIN}/install.ps1 | iex",
        posix: "curl -fsSL {ORIGIN}/install.sh | sh",
      }),
    );
  });
  const termCopyBtn = termView.root.findByProps({ "data-testid": "ib-os-cmd-copy" });
  assert.equal(termCopyBtn.props["aria-label"], "复制命令");
  termView.unmount();

  // T5-02: ModelsRegistryPanel first storage tab shows Cloud account & browser when cloudByokEnabled
  t.mock.method(api, "get", async (url) => {
    if (url === "/settings/models") {
      return {
        default_model_id: null,
        fast_model_id: null,
        models: [],
        local_byok_only: false,
        has_cloud_byok: false,
      };
    }
    return {};
  });
  let modelsView;
  await act(async () => {
    modelsView = create(h(MemoryRouter, null, h(LocalModelSetupPanel)));
    await flush();
  });
  const browserTabBtn = modelsView.root.findByProps({ "data-testid": "mode-browser-local" });
  assert.equal(collectText(browserTabBtn), "云端账号与浏览器保存");
  modelsView.unmount();

  // T4-15: AnnotatedCodeBlock has no "Edge WSS" jargon & CurriculumImportModal localizes in EN
  setLocale("en");
  let codeView;
  await act(async () => {
    codeView = create(
      h(AnnotatedCodeBlock, {
        spec: {
          code: "def run(): pass",
          language: "python",
          code_ref: { repo: "demo", path: "app.py", line_start: 1, line_end: 1 },
        },
        english: true,
        repoScanAllowed: true,
        liveDeviceOnline: true,
        cloudSourceAllowed: true,
        onAsk: () => {},
      }),
    );
  });
  const liveBtn = codeView.root.findByProps({ "data-testid": "code-explain-live-btn" });
  assert.doesNotMatch(String(liveBtn.props.title), /Edge WSS/i);
  assert.match(String(liveBtn.props.title), /paired computer/i);
  codeView.unmount();

  let modalView;
  await act(async () => {
    modalView = create(
      h(
        MemoryRouter,
        null,
        h(CurriculumImportModal, { open: true, onClose: () => {}, onImported: () => {} }),
      ),
    );
  });
  const modalText = collectText(modalView.toJSON());
  assert.match(modalText, /Import Curriculum \(JSON \/ Explorable HTML\)/);
  assert.match(modalText, /Choose HTML \/ JSON Files/);
  modalView.unmount();

  // T4-15 & T4-12 static checks for CommuteSourceSynthesizer language & IngestProgressCard Experience Profile
  const commuteSrc = readFileSync(path.resolve("src/interview/library/CommuteSourceSynthesizer.tsx"), "utf8");
  assert.match(commuteSrc, /language:\s*english\s*\?\s*"en"\s*:\s*"zh"/);
  const ingestSrc = readFileSync(path.resolve("src/interview/chat/IngestProgressCard.tsx"), "utf8");
  assert.match(ingestSrc, /Target JD.*Experience Profile/);
});
