import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import {
  applyClientEffects,
  clientEffectDedupKey,
  isInPlaceLiveClientEffect,
} from "../src/interview/chat/clientEffects.ts";
import {
  createStreamAccumulator,
  reduceStreamWireFrame,
} from "../src/interview/chat/streamPartsReducer.ts";

test("isInPlaceLiveClientEffect allows same-session study_note navigation and highlight only", () => {
  assert.equal(
    isInPlaceLiveClientEffect({ type: "navigate", target: "/chat/477?study_note=7&tab=read" }, 477),
    true,
  );
  assert.equal(
    isInPlaceLiveClientEffect({ type: "navigate", target: "/chat?study_note=7&tab=read" }, 477),
    true,
  );
  assert.equal(
    isInPlaceLiveClientEffect({ type: "highlight", target: "act-2" }, 477),
    true,
  );
  assert.equal(
    isInPlaceLiveClientEffect({ type: "navigate", target: "/chat/478?study_note=7&tab=read" }, 477),
    false,
  );
  assert.equal(
    isInPlaceLiveClientEffect({ type: "navigate", target: "/exam?note_id=7&phase=pre" }, 477),
    false,
  );
  assert.equal(
    isInPlaceLiveClientEffect({ type: "navigate", target: "/settings?tab=devices" }, 477),
    false,
  );
});

test("reduceStreamWireFrame delivers live client_effects on meta frame once without leaking to later deltas", () => {
  const init = createStreamAccumulator({ id: 2930, attempt: 1, status: "generating", stage: "generating" });
  const r1 = reduceStreamWireFrame(init, {
    type: "meta",
    id: 2930,
    attempt: 1,
    seq: 12,
    client_effects: [{ type: "navigate", target: "/chat/477?study_note=7&tab=read", highlight: null }],
  });
  assert.equal(r1.event.client_effects?.length, 1);
  assert.equal(r1.event.client_effects?.[0].target, "/chat/477?study_note=7&tab=read");

  const r2 = reduceStreamWireFrame(r1.next, {
    type: "part_delta",
    id: 2930,
    attempt: 1,
    seq: 13,
    part_id: "text:r1",
    delta: "讲义 05 已经在右侧打开了",
  });
  assert.equal(r2.event.client_effects, undefined);
});

test("live + terminal clientEffectDedupKey prevents double navigation across stream and completion", () => {
  const store = new Map();
  globalThis.sessionStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(k, String(v)); },
    removeItem: (k) => { store.delete(k); },
    clear: () => { store.clear(); },
  };
  try {
    const eff = { type: "navigate", target: "/chat/477?study_note=7&tab=read", highlight: null };
    const key = clientEffectDedupKey(2930, 1, eff);
    const navigated = [];
    const handlers = { navigate: (target) => navigated.push(target) };
    assert.equal(applyClientEffects([eff], handlers, key), 1);
    assert.equal(applyClientEffects([eff], handlers, key), 0);
    assert.deepEqual(navigated, ["/chat/477?study_note=7&tab=read"]);

    // Multiple non-live effects of the same type in one terminal batch must not collide
    const nonLiveEffects = [
      { type: "toggle_question_favorite", short_code: "Q-101", favorited: true },
      { type: "toggle_question_favorite", short_code: "Q-102", favorited: true },
    ];
    assert.equal(applyClientEffects(nonLiveEffects, {}, "msg:2930:1"), 2);
    assert.equal(applyClientEffects(nonLiveEffects, {}, "msg:2930:1"), 0);
  } finally {
    delete globalThis.sessionStorage;
  }
});

test("useChatTurnEngine passes outgoingStudyContext even when primarySkill is active", () => {
  const enginePath = path.resolve("src/interview/chat/useChatTurnEngine.ts");
  const src = fs.readFileSync(enginePath, "utf8");
  const studyCtxIdx = src.indexOf("const outgoingStudyContext = buildOutgoingStudyContext(");
  const primarySkillIdx = src.indexOf("if (primarySkill) {");
  assert.ok(studyCtxIdx > 0 && primarySkillIdx > 0, "Expected outgoingStudyContext and primarySkill blocks");
  assert.ok(
    studyCtxIdx < primarySkillIdx,
    "outgoingStudyContext must be computed BEFORE `if (primarySkill)` so /tech-tutor sends study_context",
  );
  const primaryBlock = src.slice(primarySkillIdx, src.indexOf("return;", primarySkillIdx));
  assert.match(primaryBlock, /studyContext:\s*outgoingStudyContext/);
});
