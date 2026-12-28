import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import React from "react";
import { create, act } from "react-test-renderer";
import { MasteryAntiPeekVeil } from "../src/interview/study-pane/MasteryAntiPeekVeil.tsx";
import { StudySrsPanel } from "../src/interview/study-pane/StudySrsPanel.tsx";

const MOCK_NOTE = {
  id: 42,
  version_id: 101,
  note_id: 42,
  title: "第 4 讲 · Hybrid RAG v2 检索架构",
  body: "# Hybrid RAG v2",
  kind: "curriculum",
  mastery_status: "IN_PROGRESS",
  personal_notes_md: "",
  personal_notes_updated_at: null,
  sections: [],
  due_cards_count: 1,
  total_cards_count: 1,
  updated_at: "2026-12-18T12:00:00Z",
};

const MOCK_CARD = {
  id: 701,
  note_id: 42,
  version_id: 101,
  question: "为什么 pgvector HNSW 在租户过滤下需要 iterative_scan？代价是什么？",
  knowledge_point: "HNSW 迭代扫描",
  status: "ACTIVE",
  stage: 1,
  interval_days: 1,
  lapses: 1,
  streak: 1,
  weak_tags: ["缺内存与尾延迟代价"],
  next_review_at: "2026-12-17T12:00:00Z",
  is_due: true,
  is_mastered: false,
  next_intervals: {
    again: { next_stage: 0, interval_days: 0, delay_minutes: 10 },
    hard: { next_stage: 1, interval_days: 1, delay_minutes: 1440 },
    good: { next_stage: 2, interval_days: 3, delay_minutes: 4320 },
  },
};

test("Legacy inline Flashcards widget is retired from PracticeCards and ChatWorkspace", async () => {
  const practiceSrc = await readFile(new URL("../src/interview/chat/PracticeCards.tsx", import.meta.url), "utf8");
  const chatSrc = [
    await readFile(new URL("../src/interview/chat/ChatWorkspace.tsx", import.meta.url), "utf8"),
    await readFile(new URL("../src/interview/chat/ChatPanelRenderer.tsx", import.meta.url), "utf8"),
  ].join("\n");
  const studyCss = await readFile(new URL("../src/interview/study-pane/studyPane.css", import.meta.url), "utf8");

  assert.doesNotMatch(practiceSrc, /export function Flashcards\b/);
  assert.doesNotMatch(chatSrc, /<Flashcards\b/);
  assert.match(chatSrc, /open-srs-from-flashcard-bridge-btn/);
  assert.doesNotMatch(studyCss, /var\(--cp-accent\)/);
});

test("StudySrsPanel renders 5-stage Ebbinghaus cards, active 3-question gate, and capped verdict cleanly", () => {
  let startedArgs = null;
  let aborted = 0;

  // 1) Idle launch state + revealed rating preview
  let tr;
  act(() => {
    tr = create(
      React.createElement(StudySrsPanel, {
        note: MOCK_NOTE,
        lessonCards: [MOCK_CARD],
        allDueCards: [MOCK_CARD],
        progress: {
          summary: {
            total_lessons: 1,
            mastered_lessons: 0,
            in_progress_lessons: 1,
            unstarted_lessons: 0,
            completion_rate: 0,
            total_cards: 1,
            active_cards: 1,
            due_cards: 1,
            mastered_cards: 0,
            weak_cards_count: 1,
          },
          lessons: [],
          weak_tags: [{ tag: "缺内存与尾延迟代价", count: 1, card_ids: [701], note_ids: [42] }],
          weak_cards: [MOCK_CARD],
        },
        cardsLoading: false,
        revealedAnswers: { 701: "防止后过滤召回塌陷，需设 max_scan_tuples 物理护栏。" },
        reviewingCardId: null,
        masteryGate: null,
        gateBusy: false,
        onRevealCard: () => {},
        onReviewCard: () => {},
        onStartMasteryGate: (nid, cid) => {
          startedArgs = { nid, cid };
        },
        onAbortMasteryGate: () => {
          aborted += 1;
        },
        onJumpToLessonRead: () => {},
      }),
    );
  });

  const startBtn = tr.root.findByProps({ "data-testid": "study-start-mastery-gate-btn" });
  act(() => startBtn.props.onClick());
  assert.deepEqual(startedArgs, { nid: 42, cid: null });

  const goodBtn = tr.root.findByProps({ "data-testid": "srs-rate-good-701" });
  assert.match(String(goodBtn.props.children), /升第 2 阶.*3 天后/);
  tr.unmount();

  // 2) Active 3-question gate stepper
  act(() => {
    tr = create(
      React.createElement(StudySrsPanel, {
        note: MOCK_NOTE,
        lessonCards: [MOCK_CARD],
        allDueCards: [MOCK_CARD],
        progress: null,
        cardsLoading: false,
        revealedAnswers: {},
        reviewingCardId: null,
        masteryGate: {
          active: true,
          status: "in_progress",
          run_id: "mg-1",
          revision: 2,
          started_at: "2026-12-18T12:00:00Z",
          note_id: 42,
          note_title: MOCK_NOTE.title,
          card_ids: [701],
          questions_per_gate: 3,
          pass_score: 80,
          missing_dimension_score_cap: 60,
          required_dimensions: [
            { key: "mechanism", label_zh: "核心机制与边界条件", label_en: "Mechanism" },
            { key: "tradeoffs_or_cost", label_zh: "方案权衡与成本代价", label_en: "Tradeoffs" },
            { key: "verified_metrics_or_bounds", label_zh: "量化口径或诚实退路", label_en: "Metrics" },
          ],
          current_round: 2,
          peeked: false,
          turns: [{ round_no: 1, question_text: "q1", user_answer: "a1" }],
        },
        gateBusy: false,
        onRevealCard: () => {},
        onReviewCard: () => {},
        onStartMasteryGate: () => {},
        onAbortMasteryGate: () => {
          aborted += 1;
        },
        onJumpToLessonRead: () => {},
      }),
    );
  });

  const activeCard = tr.root.findByProps({ "data-testid": "study-mastery-active-card" });
  assert.ok(activeCard);
  const abortBtn = tr.root.findByProps({ "data-testid": "study-mastery-abort-btn" });
  act(() => abortBtn.props.onClick());
  assert.equal(aborted, 1);
  tr.unmount();

  // 3) Capped verdict scorecard & honest degraded_no_llm display (zero raw enum leak)
  act(() => {
    tr = create(
      React.createElement(StudySrsPanel, {
        note: MOCK_NOTE,
        lessonCards: [MOCK_CARD],
        allDueCards: [MOCK_CARD],
        progress: null,
        cardsLoading: false,
        revealedAnswers: {},
        reviewingCardId: null,
        masteryGate: {
          active: false,
          status: "completed",
          run_id: "mg-2",
          revision: 3,
          started_at: "2026-12-18T12:00:00Z",
          note_id: 42,
          note_title: MOCK_NOTE.title,
          card_ids: [701],
          questions_per_gate: 3,
          pass_score: 80,
          missing_dimension_score_cap: 60,
          required_dimensions: [],
          current_round: 3,
          peeked: false,
          turns: [],
          last_verdict: {
            run_id: "mg-2",
            generation_mode: "degraded_no_llm",
            llm_calls: 0,
            tokens_used: 0,
            raw_score: null,
            final_score: null,
            capped: false,
            capped_reasons: [],
            missing_dimensions: [],
            peeked: false,
            verdict: "manual_self_check_required",
            passed: false,
            dimensions: [
              { key: "mechanism", label_zh: "核心机制", label_en: "Mechanism", covered: false, gap: "请对照参考答案自评" },
            ],
            weak_tags: [],
            summary: "当前未配置模型密钥，已降级为人工核对参考答案自评。",
            evaluated_at: "2026-12-18T12:05:00Z",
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

  const renderedJson = JSON.stringify(tr.toJSON());
  assert.match(renderedJson, /人工自评/);
  assert.doesNotMatch(renderedJson, /degraded_no_llm/);
  assert.doesNotMatch(renderedJson, /manual_self_check_required/);
  tr.unmount();
});

test("MasteryAntiPeekVeil wires return and confirm-peek callbacks cleanly", () => {
  let returned = 0;
  let peeked = 0;
  let tr;
  act(() => {
    tr = create(
      React.createElement(MasteryAntiPeekVeil, {
        currentRound: 2,
        totalQuestions: 3,
        scoreCap: 60,
        onReturnToSrs: () => {
          returned += 1;
        },
        onConfirmPeek: () => {
          peeked += 1;
        },
      }),
    );
  });

  act(() => tr.root.findByProps({ "data-testid": "study-antipeek-return-btn" }).props.onClick());
  act(() => tr.root.findByProps({ "data-testid": "study-antipeek-confirm-btn" }).props.onClick());
  assert.equal(returned, 1);
  assert.equal(peeked, 1);
  tr.unmount();
});

test("Slice 2 release-audit regressions: sendTo precedes navigate/refresh, ACTIVE cards filter, pack-agnostic copy & EN pips", async () => {
  const chatSrc = await readFile(new URL("../src/interview/chat/useChatStudyActions.ts", import.meta.url), "utf8");
  const startFnIdx = chatSrc.indexOf("const handleStartMasteryGate = async");
  const peekFnIdx = chatSrc.indexOf("const handlePeekMasteryGate = async");
  assert.ok(startFnIdx > 0 && peekFnIdx > startFnIdx);
  const startFnBody = chatSrc.slice(startFnIdx, peekFnIdx);
  const sendIdx = startFnBody.indexOf("await sendTo(");
  const navIdx = startFnBody.indexOf("navigate(");
  const refIdx = startFnBody.indexOf("await refresh(");
  assert.ok(sendIdx > 0 && navIdx > sendIdx && refIdx > sendIdx, "sendTo must execute before navigate/refresh");
  assert.doesNotMatch(startFnBody, /抽查卡/, "opening prompt must avoid flashcard_drill regex trigger");
  assert.match(startFnBody, /gateRes\.state\?\.required_dimensions/, "opening prompt must use Pack dimensions");
  assert.match(startFnBody, /sameLoadedNote \? studySectionParam : null/, "cross-note card must not leak current lesson section");

  const splitSrc = await readFile(new URL("../src/interview/study-pane/StudySplitPane.tsx", import.meta.url), "utf8");
  assert.match(splitSrc, /listStudyCards\("ACTIVE", targetNoteId\)/, "SRS pane must only fetch ACTIVE cards");

  // English mode stage pips must not leak CJK "熟"
  let tr;
  act(() => {
    tr = create(
      React.createElement(StudySrsPanel, {
        note: MOCK_NOTE,
        lessonCards: [MOCK_CARD],
        allDueCards: [MOCK_CARD],
        progress: null,
        loading: false,
        initialFilter: "lesson",
        english: true,
        revealedAnswers: {},
        reviewBusyCardId: null,
        masteryGate: null,
        gateBusy: false,
        onRevealCard: () => {},
        onReviewCard: () => {},
        onStartMasteryGate: () => {},
        onAbortMasteryGate: () => {},
        onJumpToLessonRead: () => {},
      }),
    );
  });
  const enJson = JSON.stringify(tr.toJSON());
  assert.match(enJson, /"Max"/);
  assert.doesNotMatch(enJson, /"熟"/);
  assert.match(enJson, /active career pack/i);
  tr.unmount();
});
