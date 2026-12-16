import assert from "node:assert/strict";
import { test } from "node:test";
import { act, create } from "react-test-renderer";
import { createElement as h } from "react";
import { api } from "../src/api/client.ts";
import { PracticeCard } from "../src/interview/chat/PracticeCards.tsx";

test("a lesson's explanation and quiz keep separate drafts, hints and submission targets", async (t) => {
  const items = ["explain", "quiz"].map((kind, i) => ({
    id: 100 + i, kind, question: kind, source: { focus_message_id: 42 }, submissions: [],
  }));
  t.mock.method(api, "get", async () => ({ items }));
  const posts = [];
  let finish;
  t.mock.method(api, "post", (path, payload) => {
    posts.push([path, payload]);
    if (path.endsWith("/assistance")) return { content: "解释专用提示" };
    return new Promise((resolve) => { finish = resolve; });
  });

  const card = (kind) => h(PracticeCard, { sessionId: 2, focus: 42, disabled: false, kind });
  let view;
  const field = () => view.root.findByType("textarea");
  const switchTo = (kind) => act(async () => view.update(card(kind)));
  const fill = (value) => act(async () => field().props.onChange({ target: { value } }));
  try {
    await act(async () => { view = create(card("explain")); });
    await fill("我的解释");
    await act(async () => view.root.findAllByType("button").find((b) => b.children.includes("看提示")).props.onClick());
    assert.match(JSON.stringify(view.toJSON()), /解释专用提示/);
    await switchTo("quiz");
    assert.equal(field().props.value, "");
    assert.doesNotMatch(JSON.stringify(view.toJSON()), /解释专用提示/);
    await fill("独立解答");
    await switchTo("explain");
    assert.equal(field().props.value, "我的解释");
    await switchTo("quiz");
    assert.equal(field().props.value, "独立解答");
    await act(async () => view.root.findByType("form").props.onSubmit({ preventDefault() {} }));
    assert.deepEqual(posts.map(([path]) => path), ["/study/practices/100/assistance", "/study/practices/101/answers"]);
    assert.equal(posts[1][1].text_answer, "独立解答");
    await fill("提交后继续修改的草稿");
    await act(async () => finish(items[1]));
    assert.equal(field().props.value, "提交后继续修改的草稿");
    await switchTo("explain");
    assert.equal(field().props.value, "我的解释");
  } finally {
    await act(async () => view?.unmount());
  }
});

test("an automatic grading retry stays pending until an actual result arrives", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
  const submission = { submission_id: 9, payload: { text_answer: "独立原答" } };
  const card = (state) => ({
    id: 2, kind: "quiz", source: { focus_message_id: 42 }, question: "问答",
    submissions: [{ ...submission, ...state }],
  });
  const issue = { message: "上次评分未成功" };
  let polls = 0, release;
  t.mock.method(api, "get", async (path) => {
    if (path.endsWith("/practices")) {
      return { items: [card({ status: "RETRY_WAIT", error: issue })] };
    }
    if (++polls === 1) return new Promise((resolve) => { release = resolve; });
    return card({ status: "COMPLETED", feedback: { scope_note: "核实过的反馈" } });
  });
  let view;
  const output = () => JSON.stringify(view.toJSON());
  try {
    await act(async () => { view = create(h(PracticeCard, { sessionId: 1, focus: 42, disabled: false })); });
    assert.match(output(), /自动重试/);
    assert.doesNotMatch(output(), /上次评分未成功|重试评分|作答反馈/);
    await act(async () => t.mock.timers.tick(5000));
    assert.equal(polls, 1);
    await act(async () => release(card({ status: "RUNNING", error: issue })));
    assert.match(output(), /正在重新评分/);
    assert.doesNotMatch(output(), /上次评分未成功|重试评分/);
    await act(async () => t.mock.timers.tick(1600));
    assert.match(output(), /核实过的反馈/);
    assert.match(output(), /独立原答/);
    await act(async () => t.mock.timers.tick(5000));
    assert.equal(polls, 2);
  } finally {
    await act(async () => view?.unmount());
  }
});

test("failed practice still reports the reason and offers a manual retry", async (t) => {
  t.mock.method(api, "get", async () => ({ items: [{
    id: 2, kind: "quiz", source: { focus_message_id: 42 }, question: "问答",
    submissions: [{ submission_id: 1, status: "FAILED", payload: { text_answer: "我的回答" },
      error: { message: "本次未取得有效回复" }, can_retry: true }],
  }] }));
  let view;
  try {
    await act(async () => { view = create(h(PracticeCard, { sessionId: 1, focus: 42, disabled: false })); });
    assert.match(JSON.stringify(view.toJSON()), /本次未取得有效回复/);
    assert.match(JSON.stringify(view.toJSON()), /重试评分/);
    assert.doesNotMatch(JSON.stringify(view.toJSON()), /正在评分|自动重试/);
  } finally {
    await act(async () => view?.unmount());
  }
});
