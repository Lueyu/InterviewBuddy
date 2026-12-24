import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { MessageFeedbackBar } from "../src/interview/chat/MessageFeedbackBar.tsx";

function createMemoryStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    clear: () => map.clear(),
  };
}

function withFetchMock(handler, fn) {
  const prev = {
    window: Object.getOwnPropertyDescriptor(globalThis, "window"),
    localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
    sessionStorage: Object.getOwnPropertyDescriptor(globalThis, "sessionStorage"),
    fetch: Object.getOwnPropertyDescriptor(globalThis, "fetch"),
  };
  const ls = createMemoryStorage();
  const ss = createMemoryStorage();
  ss.setItem("cp-login-token", "test-tok");
  Object.defineProperty(globalThis, "localStorage", { value: ls, configurable: true });
  Object.defineProperty(globalThis, "sessionStorage", { value: ss, configurable: true });
  Object.defineProperty(globalThis, "window", {
    value: { localStorage: ls, sessionStorage: ss, location: { origin: "http://127.0.0.1:5173" } },
    configurable: true,
  });
  Object.defineProperty(globalThis, "fetch", { value: handler, configurable: true });
  return Promise.resolve()
    .then(fn)
    .finally(() => {
      for (const [k, d] of Object.entries(prev)) {
        if (d) Object.defineProperty(globalThis, k, d);
        else delete globalThis[k];
      }
    });
}

test("MessageFeedbackBar submits thumbs-up in 1 click and opens draft drawer on thumbs-down", async () => {
  const { setLastActiveTraceId } = await import("../src/api/feedback.ts");
  setLastActiveTraceId("another-turn");
  const calls = [];
  await withFetchMock(
    async (url, init) => {
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : {};
      calls.push({ method, url: String(url), body });
      if (method === "DELETE") {
        return new Response(JSON.stringify({ deleted: true, message_id: 99 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(
        JSON.stringify({
          message_id: 99,
          rating: body.rating,
          reason_tag: body.reason_tag ?? null,
          note: body.note ?? null,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    },
    async () => {
      let tree;
      await act(async () => {
        tree = create(h(MessageFeedbackBar, { sessionId: 7, messageId: 99 }));
      });

      // 1. Clicking 待改进 opens draft WITHOUT sending any HTTP request
      const downBtn = tree.root.findByProps({ "aria-label": "待改进" });
      await act(async () => {
        downBtn.props.onClick();
      });
      assert.equal(calls.length, 0, "clicking 待改进 must NOT immediately POST");

      const contextLostChip = tree.root
        .findAllByType("button")
        .find((b) => String(b.props.children) === "不知道我的上下文");
      assert.ok(contextLostChip, "expected context_lost reason chip");
      await act(async () => {
        contextLostChip.props.onClick();
      });
      assert.equal(calls.length, 0, "selecting a chip must NOT immediately POST");

      const noteBox = tree.root.findByType("textarea");
      await act(async () => {
        noteBox.props.onChange({ target: { value: "回答忽略了我刚才贴的代码" } });
      });

      // 2. Explicit Confirm submits the negative feedback choice
      const confirmBtn = tree.root
        .findAllByType("button")
        .find((b) => String(b.props.children) === "确认提交");
      assert.ok(confirmBtn, "expected 确认提交 button");
      await act(async () => {
        await confirmBtn.props.onClick();
      });
      assert.equal(calls.length, 1);
      assert.equal(calls[0].method, "POST");
      assert.match(calls[0].url, /\/study\/sessions\/7\/messages\/99\/feedback$/);
      assert.equal(calls[0].body.rating, "down");
      assert.equal(calls[0].body.reason_tag, "context_lost");
      assert.equal(calls[0].body.note, "回答忽略了我刚才贴的代码");
      assert.equal(calls[0].body.trace_id, undefined, "a reply without a trace cannot borrow another turn's trace");
      setLastActiveTraceId(null);

      // 3. Receipt shows committed feedback with 撤销 (revoke)
      const receipt = tree.root.findByProps({ "data-testid": "msg-feedback-receipt-99" });
      assert.ok(receipt);
      const revokeBtn = tree.root
        .findAllByType("button")
        .find((b) => String(b.props.children) === "撤销");
      assert.ok(revokeBtn, "expected 撤销 button");
      await act(async () => {
        await revokeBtn.props.onClick();
      });
      assert.equal(calls.length, 2);
      assert.equal(calls[1].method, "DELETE");

      // 4. Clicking 有帮助 submits immediately in 1 click, and clicking again toggles it off
      const upBtn = tree.root.findByProps({ "aria-label": "有帮助" });
      await act(async () => {
        await upBtn.props.onClick();
      });
      assert.equal(calls.length, 3);
      assert.equal(calls[2].method, "POST");
      assert.equal(calls[2].body.rating, "up");

      await act(async () => {
        await upBtn.props.onClick();
      });
      assert.equal(calls.length, 4);
      assert.equal(calls[3].method, "DELETE");

      // 5. Re-hydrating initial prop from null -> tagless thumbs-up updates saved state & hides positive edit link
      await act(async () => {
        tree.update(
          h(MessageFeedbackBar, {
            sessionId: 7,
            messageId: 99,
            initial: { rating: "up", reason_tag: null, note: null },
          }),
        );
      });
      assert.equal(
        tree.root.findByProps({ "aria-label": "有帮助" }).props["aria-pressed"],
        true,
        "re-hydrated tagless thumbs-up must update active state",
      );
      const editBtns = tree.root
        .findAllByType("button")
        .filter((b) => String(b.props.children) === "修改");
      assert.equal(editBtns.length, 0, "saved thumbs-up must not expose a positive edit drawer");
    },
  );
});
