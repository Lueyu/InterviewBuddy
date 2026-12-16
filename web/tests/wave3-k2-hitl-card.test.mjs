import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement as h } from "react";
import { act, create } from "react-test-renderer";
import { beginLocalSession } from "../src/api/localTransport.ts";
import { PolicyDecisionCard } from "../src/interview/chat/PolicyDecisionCard.tsx";

function createMemoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    clear: () => map.clear(),
  };
}

function renderEl(el) {
  let view;
  act(() => {
    view = create(el);
  });
  return view;
}

const SAMPLE_PENDING_PROPOSAL = {
  type: "tool_proposal",
  invocation_id: 42,
  session_id: 9,
  message_id: 101,
  tool_name: "propose_study_note",
  side_effect_level: "PROPOSAL_WRITE",
  idempotency_key: "8f3c9a12b4d67e8900112233445566778899aabbccddeeff0011223344556677",
  status: "PENDING_APPROVAL",
  title: "保存学习笔记：《Transactional Outbox 幂等投递》",
  summary: "本地事务写业务表与发件箱表，Relay 轮询投递。",
  preview_fields: [
    { label: "标题", value: "Transactional Outbox 幂等投递" },
    { label: "标签", value: "outbox, idempotency" },
  ],
  revision: 1,
};

test("ToolProposalCard renders Pending, Approves idempotently, and Rejects cleanly (Figma 72:134)", async () => {
  const origFetch = globalThis.fetch;
  const origSessionStorage = globalThis.sessionStorage;
  const origLocalStorage = globalThis.localStorage;
  globalThis.sessionStorage = createMemoryStorage();
  globalThis.localStorage = createMemoryStorage();
  beginLocalSession("personal", "test-token");

  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), method: init?.method, body: init?.body });
    if (String(url).endsWith("/tool-invocations/42/approve")) {
      return new Response(
        JSON.stringify({
          ...SAMPLE_PENDING_PROPOSAL,
          status: "EXECUTED",
          revision: 2,
          result: { entity: "study_note", note_id: 77, version_id: 3, title: "Transactional Outbox 幂等投递" },
        }),
        { status: 200, headers: { "content-type": "application/json" } },
      );
    }
    return new Response(
      JSON.stringify({
        ...SAMPLE_PENDING_PROPOSAL,
        status: "REJECTED",
        revision: 2,
      }),
      { status: 200, headers: { "content-type": "application/json" } },
    );
  };

  try {
    let updatedPayload = null;
    const view = renderEl(
      h(PolicyDecisionCard, {
        proposal: SAMPLE_PENDING_PROPOSAL,
        onUpdated: (next) => {
          updatedPayload = next;
        },
      }),
    );

    const initialText = JSON.stringify(view.toJSON());
    assert.match(initialText, /待你确认|Approval required/);
    assert.doesNotMatch(initialText, /IDEM|8f3c9a12b4|TIER-1/);

    const buttons = view.root.findAllByType("button");
    assert.equal(buttons.length, 2);

    await act(async () => {
      buttons[1].props.onClick({ currentTarget: { getBoundingClientRect: () => ({ left: 0, top: 0 }) } });
      await new Promise((r) => setTimeout(r, 30));
    });

    assert.equal(calls.length, 1, JSON.stringify(view.toJSON()));
    assert.match(calls[0].url, /\/tool-invocations\/42\/approve$/);
    assert.equal(updatedPayload?.status, "EXECUTED");
    const afterApproveText = JSON.stringify(view.toJSON());
    assert.equal(calls[0].method, "POST");
    assert.deepEqual(JSON.parse(calls[0].body), { expected_revision: 1 });
    assert.equal(updatedPayload.idempotency_key, SAMPLE_PENDING_PROPOSAL.idempotency_key);
    assert.equal(view.root.findByProps({ "data-result-id": 77 }).type, "span");
    assert.match(afterApproveText, /已批准执行|Approved/);
    assert.doesNotMatch(afterApproveText, /#77|IDEM/);

    const viewReject = renderEl(h(PolicyDecisionCard, { proposal: SAMPLE_PENDING_PROPOSAL }));
    const rejectBtns = viewReject.root.findAllByType("button");
    await act(async () => {
      rejectBtns[0].props.onClick({ currentTarget: { getBoundingClientRect: () => ({ left: 0, top: 0 }) } });
      await new Promise((r) => setTimeout(r, 30));
    });
    const afterRejectText = JSON.stringify(viewReject.toJSON());
    assert.match(afterRejectText, /REJECTED|已驳回/);
  } finally {
    globalThis.fetch = origFetch;
    globalThis.sessionStorage = origSessionStorage;
    globalThis.localStorage = origLocalStorage;
  }
});
