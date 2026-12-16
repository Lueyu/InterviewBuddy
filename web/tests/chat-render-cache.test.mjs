import { test } from "node:test";
import assert from "node:assert/strict";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { useReplyPresentation } from "../src/interview/chat/replyPresentation.ts";

test("typing and stream overlays reuse completed prose, while locale and session invalidate it", async () => {
  const prior = {
    id: 2, role: "assistant", status: "completed", content: "Error: DEVICE_OFFLINE",
    sources: [{ kind: "library_summary" }, { kind: "exam_report", id: 1 }], library_inventory: {},
  };
  const pending = { id: 3, role: "assistant", status: "generating", content: "a" };
  const history = [prior, pending];
  let output;
  function Reader({ english = false, rows = history, chunk = "" }) {
    const render = useReplyPresentation(rows, english);
    output = rows.map((row, index) => render({ ...row, content: row.content + (index ? chunk : "") }, index));
    return null;
  }
  let view;
  try {
    await act(async () => { view = create(h(Reader)); });
    const first = output[0];
    assert.deepEqual(first.citations, [prior.sources[1]]);
    for (const chunk of ["", "b", "bc"]) {
      await act(async () => view.update(h(Reader, { chunk })));
      assert.equal(output[0], first);
      assert.equal(output[1].text, "a" + chunk);
    }
    await act(async () => view.update(h(Reader, { english: true })));
    assert.notEqual(output[0].text, first.text);
    await act(async () => view.update(h(Reader, { rows: [{ ...prior, content: "other" }] })));
    assert.equal(output[0].text, "other");
  } finally {
    if (view) await act(async () => view.unmount());
  }
});
