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

test("MessageFeedbackBar anti-misclick draft, switching, explicit confirm, edit and revoke", async () => {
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

      // 1. Clicking 待改进 opens draft WITHOUT sending any HTTP request (anti-misclick!)
      const downBtn = tree.root.findByProps({ "aria-label": "待改进" });
      await act(async () => {
        downBtn.props.onClick();
      });
      assert.equal(calls.length, 0, "clicking 待改进 must NOT immediately POST");

      // Negative UX tag appears in draft
      const contextLostChip = tree.root
        .findAllByType("button")
        .find((b) => String(b.props.children) === "不知道我的上下文");
      assert.ok(contextLostChip, "expected context_lost reason chip");
      await act(async () => {
        contextLostChip.props.onClick();
      });
      assert.equal(calls.length, 0, "selecting a chip must NOT immediately POST");

      // 2. Switching to 有帮助 in draft swaps tags without POST and keeps user note
      const noteBox = tree.root.findByType("textarea");
      await act(async () => {
        noteBox.props.onChange({ target: { value: "点错了，其实复盘很清晰" } });
      });
      const upBtn = tree.root.findByProps({ "aria-label": "有帮助" });
      await act(async () => {
        upBtn.props.onClick();
      });
      assert.equal(calls.length, 0, "switching to 有帮助 in draft must NOT immediately POST");

      const clearChip = tree.root
        .findAllByType("button")
        .find((b) => String(b.props.children) === "讲解清晰");
      assert.ok(clearChip, "expected positive reason chip after switching to 有帮助");
      await act(async () => {
        clearChip.props.onClick();
      });

      // 3. Explicit Confirm submits ONLY the final choice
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
      assert.equal(calls[0].body.rating, "up");
      assert.equal(calls[0].body.reason_tag, "clear_explanation");
      assert.equal(calls[0].body.note, "点错了，其实复盘很清晰");
      assert.equal(calls[0].body.trace_id, undefined, "a reply without a trace cannot borrow another turn's trace");
      setLastActiveTraceId(null);

      // 4. Receipt shows committed feedback with 撤销 (revoke)
      const receipt = tree.root.findByProps({ "data-testid": "msg-feedback-receipt-99" });
      assert.ok(receipt);
      const ratings = tree.root.findByProps({ "aria-label": "回复质量反馈" });
      assert.equal(ratings.findAllByType("button").length, 2, "receipt actions stay outside the binary rating group");
      assert.equal(receipt.findAllByType("button").length, 2);
      const revokeBtn = tree.root
        .findAllByType("button")
        .find((b) => String(b.props.children) === "撤销");
      assert.ok(revokeBtn, "expected 撤销 button");
      await act(async () => {
        await revokeBtn.props.onClick();
      });
      assert.equal(calls.length, 2);
      assert.equal(calls[1].method, "DELETE");
      assert.equal(
        tree.root.findAllByProps({ "data-testid": "msg-feedback-receipt-99" }).length,
        0,
      );
    },
  );
});
