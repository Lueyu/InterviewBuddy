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
