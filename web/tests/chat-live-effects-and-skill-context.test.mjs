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

test("resolveUserMessageMountedSkills reads mounted skills from user message and falls back to paired assistant", async () => {
  const { resolveUserMessageMountedSkills } = await import("../src/interview/chat/ChatMessageThread.tsx");
  const { BUILTIN_SKILLS, mergeCoreAndPackSkills, packSkillToBuiltinSpec } = await import(
    "../src/interview/chat/builtinSkills.ts"
  );
  const catalog = mergeCoreAndPackSkills(BUILTIN_SKILLS, [
    packSkillToBuiltinSpec({
      name: "tech-tutor",
      title: "深度精讲辅导",
      description: "五阶段交互精讲",
      pack_id: "ai-engineering",
    }),
  ]);

  // 1) Direct user message fields (new sends after accept.py persistence fix)
  const userMsg = {
    id: 3001,
    role: "user",
    request_id: "req-new",
    content: "给我生成html教学",
    status: "completed",
    attempt: 1,
    active_skill: "tech-tutor",
    active_skills: ["tech-tutor"],
    skill_params: { stage: "html", depth: "deep" },
  };
  const chipsDirect = resolveUserMessageMountedSkills(userMsg, undefined, catalog, false);
  assert.equal(chipsDirect.length, 1);
  assert.equal(chipsDirect[0].command, "/tech-tutor");
  assert.equal(chipsDirect[0].title, "深度精讲辅导");
  assert.ok(chipsDirect[0].paramLabels.some((lbl) => /HTML/i.test(lbl)));

  // 2) Legacy user message (e.g. chat/477 id=2933) falls back to paired assistant (id=2934)
  const legacyUser = {
    id: 2933,
    role: "user",
    request_id: "req-477-3",
    content: "给我生成html教学吧，现在的看的太累",
    status: "completed",
    attempt: 1,
  };
  const pairedAssistant = {
    id: 2934,
    role: "assistant",
    request_id: "req-477-3",
    content: "生成申请已经提交",
    status: "completed",
    attempt: 1,
    active_skill: "tech-tutor",
    active_skills: ["tech-tutor"],
    skill_params: { stage: "html", depth: "standard" },
  };
  const chipsFallback = resolveUserMessageMountedSkills(legacyUser, pairedAssistant, catalog, false);
  assert.equal(chipsFallback.length, 1);
  assert.equal(chipsFallback[0].id, "tech-tutor");
  assert.equal(chipsFallback[0].command, "/tech-tutor");

  // 3) Plain message with no skill on either user or paired assistant produces empty list
  const plainUser = { id: 1, role: "user", request_id: "req-plain", content: "你好", status: "completed", attempt: 1 };
  assert.deepEqual(resolveUserMessageMountedSkills(plainUser, undefined, catalog, false), []);
});

