import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { sandboxApi } from "../src/api/sandbox.ts";
import { answerPayload } from "../src/lib/coreLoop.ts";
import { answered, canonicalFormat, parseBlankSegments } from "../src/interview/exam/examState.ts";
import { ExamConfiguration } from "../src/interview/exam/ExamConfiguration.tsx";
import { OnboardingProvider } from "../src/interview/onboarding/OnboardingContext.tsx";
import { TimedExam } from "../src/interview/exam/TimedExam.tsx";

function renderElement(el, options) {
  let view;
  act(() => {
    view = create(el, options);
  });
  return view;
}

test("examState handles all 6 question formats, structured answers, and inline blank parsing", () => {
  assert.equal(canonicalFormat("mcq"), "single_choice");
  assert.equal(canonicalFormat("single_choice"), "single_choice");
  assert.equal(canonicalFormat("multi_choice"), "multi_choice");
  assert.equal(canonicalFormat("fill_blank"), "fill_blank");
  assert.equal(canonicalFormat("spot_bug"), "spot_bug");
  assert.equal(canonicalFormat("code"), "code");
  assert.equal(canonicalFormat("open"), "open");

  assert.equal(answered(0), true);
  assert.equal(answered(-1), false);
  assert.equal(answered({ choice_indices: [] }), false);
  assert.equal(answered({ choice_indices: [0, 2] }), true);
  assert.equal(answered({ blanks: ["", "  "] }), false);
  assert.equal(answered({ blanks: ["UNCERTAIN", ""] }), true);
  assert.equal(answered({ choice_index: null, reason: "" }), false);
  assert.equal(answered({ choice_index: 1, reason: "" }), true);

  const segs = parseBlankSegments("Mark as {{blank_0}} and guard via {{blank_1}}.", 2);
  assert.deepEqual(segs, [
    { kind: "text", text: "Mark as " },
    { kind: "blank", index: 0 },
    { kind: "text", text: " and guard via " },
    { kind: "blank", index: 1 },
    { kind: "text", text: "." },
  ]);

  assert.deepEqual(
    answerPayload(
      {
        order_no: 2,
        short_code: "Q2",
        title: "MC",
        qtype: "multi_choice",
        options: ["A", "B", "C"],
        skill: null,
      },
      { choice_indices: [2, 0, 2] },
    ),
    { order_no: 2, structured_answer: { choice_indices: [0, 2] } },
  );
  assert.deepEqual(
    answerPayload(
      {
        order_no: 3,
        short_code: "Q3",
        title: "FB",
        qtype: "fill_blank",
        options: null,
        skill: null,
      },
      { blanks: ["UNCERTAIN", "CAS"] },
    ),
    { order_no: 3, structured_answer: { blanks: ["UNCERTAIN", "CAS"] } },
  );
  assert.deepEqual(
    answerPayload(
      {
        order_no: 4,
        short_code: "Q4",
        title: "SB",
        qtype: "spot_bug",
        options: ["A", "B"],
        skill: null,
      },
      { choice_index: 1, reason: "race" },
    ),
    {
      order_no: 4,
      choice_index: 1,
      text_answer: "race",
      structured_answer: { choice_index: 1, reason: "race" },
    },
  );
});

test("ExamConfiguration renders all 7 format cards with PrecisionSteppers, AI Live source, and duration radio pills", () => {
  const view = renderElement(h(MemoryRouter, null, h(ExamConfiguration, { topic: "Agent 幂等" })));
  try {
    const cards = view.root.findAll((n) => typeof n.props?.["data-format"] === "string");
    assert.deepEqual(
      cards.map((c) => c.props["data-format"]),
      ["single_choice", "multi_choice", "fill_blank", "spot_bug", "open", "case_proposal", "code"],
    );
    const steppers = view.root.findAllByProps({ role: "spinbutton" });
    assert.equal(steppers.length, 7);
    const durationGroup = view.root.findByProps({ "data-testid": "exam-duration-pills" });
    assert.equal(durationGroup.props.role, "radiogroup");
    const radios = durationGroup.findAllByProps({ role: "radio" });
    assert.deepEqual(
      radios.map((r) => r.children.join("").trim()),
      ["15m", "30m", "45m", "60m"],
    );
    assert.equal(radios.find((r) => r.props["aria-checked"] === true)?.children.join("").trim(), "30m");
    const mixFieldset = view.root.findByProps({ "aria-labelledby": "cp-exam-mix-heading" });
    assert.equal(mixFieldset.type, "fieldset");
    assert.equal(view.root.findAllByType("legend").length, 0);
  } finally {
    act(() => view.unmount());
  }
});

test("the built-in audited bank starts with open questions and source changes preserve manual counts", () => {
  const view = renderElement(h(MemoryRouter, null, h(ExamConfiguration, { topic: "" })));
  try {
    const counts = () => view.root.findAllByProps({ role: "spinbutton" }).map(s => s.props["aria-valuenow"]);
    const select = (index) => act(() => {
      view.root.findByProps({ className: "cp-exam-source-pills" }).findAllByType("button")[index].props.onClick();
    });
    const live = counts();
    select(1);
    assert.deepEqual(counts(), [0, 0, 0, 0, 3, 0, 0]);
    select(0);
    assert.deepEqual(counts(), live);
    select(1);
    const open = view.root.findByProps({ "data-format": "open" });
    act(() => open.findAllByType("button").find(b => b.props["aria-label"]?.endsWith("+")).props.onClick());
    select(0);
    assert.deepEqual(counts(), [0, 0, 0, 0, 4, 0, 0]);
  } finally {
    act(() => view.unmount());
  }
});

for (const edit of ["toggle", "stepper", "untouched"]) {
  test("late industry defaults respect the exam mix · " + edit, async () => {
    const previous = { window: globalThis.window, fetch: globalThis.fetch };
    globalThis.window = new EventTarget();
    let release;
    const ready = new Promise(resolve => { release = resolve; });
    globalThis.fetch = async url => {
      if (!String(url).endsWith("/onboarding/state")) return Response.json({ items: [] });
      await ready;
      return Response.json({ workspace: { default_practical_format: edit === "toggle" ? "code" : "case_proposal" },
        onboarding: { should_show_wizard: false, should_show_tour: false } });
    };
    let view;
    try {
      await act(async () => {
        view = create(h(MemoryRouter, { initialEntries: ["/exam"] },
          h(OnboardingProvider, null, h(ExamConfiguration))));
      });
      const row = format => view.root.findByProps({ "data-format": format });
      const counts = () => ["case_proposal", "code"].map(fmt =>
        row(fmt).findByProps({ role: "spinbutton" }).props["aria-valuenow"]);
      assert.deepEqual(counts(), [0, 1]);
      if (edit === "toggle") {
        for (const fmt of ["case_proposal", "code"]) {
          act(() => row(fmt).findByProps({ className: "ib-v32-swiss-format-label" }).props.onClick());
        }
      } else if (edit === "stepper") {
        act(() => row("code").findAllByType("button").find(b => b.props["aria-label"]?.endsWith("+")).props.onClick());
      }
      const edited = counts();
      await act(async () => { release(); });
      assert.deepEqual(counts(), edit === "untouched" ? [1, 0] : edited);
      if (edit === "stepper") assert.deepEqual(edited, [0, 2]);
      if (edit === "toggle") assert.deepEqual(edited, [1, 0]);
    } finally {
      if (view) await act(async () => view.unmount());
      release();
      Object.assign(globalThis, previous);
    }
  });
}

test("ExamConfiguration duration radio pills switch cleanly across 15m / 30m / 45m / 60m via click and keyboard", () => {
  const view = renderElement(h(MemoryRouter, null, h(ExamConfiguration, { topic: "Agent 幂等" })));
  try {
    const group = () => view.root.findByProps({ "data-testid": "exam-duration-pills" });
    const radioButtons = () => group().findAllByProps({ role: "radio" });
    const radioByLabel = (label) => {
      const btn = radioButtons().find((b) => b.children.join("").trim() === label);
      assert.ok(btn, `Expected radio pill ${label}`);
      return btn;
    };
    const checkedLabels = () =>
      radioButtons()
        .filter((b) => b.props["aria-checked"] === true)
        .map((b) => b.children.join("").trim());

    assert.deepEqual(checkedLabels(), ["30m"]);

    for (const label of ["15m", "30m", "45m", "60m"]) {
      act(() => radioByLabel(label).props.onClick());
      assert.deepEqual(checkedLabels(), [label]);
    }

    act(() => radioByLabel("60m").props.onKeyDown({ key: "Home", preventDefault() {} }));
    assert.deepEqual(checkedLabels(), ["15m"]);
    act(() => radioByLabel("15m").props.onKeyDown({ key: "ArrowRight", preventDefault() {} }));
    assert.deepEqual(checkedLabels(), ["30m"]);
    act(() => radioByLabel("30m").props.onKeyDown({ key: "End", preventDefault() {} }));
    assert.deepEqual(checkedLabels(), ["60m"]);
    act(() => radioByLabel("60m").props.onKeyDown({ key: "ArrowLeft", preventDefault() {} }));
    assert.deepEqual(checkedLabels(), ["45m"]);
  } finally {
    act(() => view.unmount());
  }
});

test("TimedExam renders Smoked Obsidian cockpit with inline fill_blank slots and multi_choice checkboxes", () => {
  const attempt = {
    id: 42,
    kind: "bank_exam",
    status: "ACTIVE",
    source: "ai_live",
    mode: "test",
    duration_minutes: 30,
    started_at: new Date().toISOString(),
    deadline_at: new Date(Date.now() + 25 * 60_000).toISOString(),
    server_now: new Date().toISOString(),
    questions: [
      {
        order_no: 1,
        short_code: "LIVE-1",
        title: "Mark as {{blank_0}} and verify with {{blank_1}}.",
        qtype: "fill_blank",
        answer_format: "fill_blank",
        blanks_count: 2,
        ai_live: true,
        options: null,
        skill: "Agent 状态机",
        difficulty: 3,
      },
      {
        order_no: 2,
        short_code: "LIVE-2",
        title: "Select cache-safe practices",
        qtype: "multi_choice",
        answer_format: "multi_choice",
        ai_live: true,
        options: ["Pin prefix", "Add timestamp", "Mask old tool output"],
        skill: "KV Cache",
        difficulty: 3,
      },
    ],
  };
  const focused = [];
  const view = renderElement(
    h(
      MemoryRouter,
      null,
      h(TimedExam, {
        attempt,
        receivedAt: performance.now(),
        refresh: async () => attempt,
      }),
    ),
    { createNodeMock: ({ type, props }) => type === "input" ? {
      focus: () => focused.push(props["aria-label"]),
    } : null },
  );
  try {
    const blanks = view.root.findAllByProps({ type: "text" });
    assert.equal(blanks.length, 2);
    assert.deepEqual(blanks.map(b => b.props.enterKeyHint), ["next", "done"]);
    const enter = (isComposing) => blanks[0].props.onKeyDown({
      key: "Enter", nativeEvent: { isComposing }, preventDefault() {},
    });
    act(() => enter(true));
    assert.deepEqual(focused, [], "IME confirmation must not change slots");
    act(() => enter(false));
    assert.deepEqual(focused, [blanks[1].props["aria-label"]]);
    const navButtons = view.root.findAll(
      (n) => n.type === "button" && n.props?.className?.includes("cp-matrix-key"),
    );
    assert.equal(navButtons.length, 2);
    act(() => {
      navButtons[1].props.onClick();
    });
    const checkboxes = view.root.findAllByProps({ type: "checkbox" });
    assert.equal(checkboxes.length, 3);
  } finally {
    act(() => view.unmount());
  }
});

test("TimedExam keeps the code prompt heading separate from its full constraints", (t) => {
  const probe = t.mock.method(sandboxApi, "getStatus", async () => ({ devices: [] }));
  const requirements = "1. Use O(1) lookups\n2. Preserve spacing\n    if k < 0: return -1";
  for (const details of [requirements, ""]) {
    const title = "Implement LRUCache" + (details ? "\r\n" + details : "");
    const now = new Date().toISOString();
    const attempt = {
      id: 47, kind: "bank_exam", status: "ACTIVE", source: "ai_live", mode: "test",
      duration_minutes: 30, started_at: now, server_now: now,
      deadline_at: new Date(Date.now() + 30 * 60_000).toISOString(),
      questions: [{ order_no: 1, short_code: "LIVE-1", title, qtype: "code", answer_format: "code" }],
    };
    const view = renderElement(h(MemoryRouter, null,
      h(TimedExam, { attempt, receivedAt: performance.now(), refresh: async () => attempt })));
    try {
      const heading = view.root.findByProps({ id: "ia-exam-question-title" });
      assert.equal(heading.children.join(""), "1. Implement LRUCache");
      const descriptions = view.root.findAllByProps({ id: "ia-code-requirements" });
      assert.equal(descriptions.length, Number(Boolean(details)));
      const field = view.root.findByProps({ "aria-labelledby": "ia-exam-question-title" });
      assert.equal(field.props["aria-describedby"], details ? "ia-code-requirements" : undefined);
      if (details) assert.equal(descriptions[0].children.join(""), requirements);
    } finally {
      act(() => view.unmount());
    }
  }
  assert.equal(probe.mock.callCount(), 2);
  assert.ok(probe.mock.calls.every((call) => call.arguments[0].aborted));
});
