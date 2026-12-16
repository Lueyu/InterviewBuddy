import assert from "node:assert/strict";
import { test } from "node:test";
import { api } from "../src/api/client.ts";
import { createElement as h } from "react";
import { MemoryRouter } from "react-router-dom";
import { act, create } from "react-test-renderer";
import { beginLocalSession } from "../src/api/localTransport.ts";
import Composer from "../src/interview/chat/Composer.tsx";
import { InChatBankCommitCard } from "../src/interview/chat/InChatBankCommitCard.tsx";
import { SessionInterviewChecklistBar } from "../src/interview/chat/SessionInterviewChecklistBar.tsx";

function createMemoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    clear: () => map.clear(),
  };
}

function textContent(node) {
  if (node == null) return "";
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textContent).join(" ");
  if (node.children) return node.children.map(textContent).join(" ");
  return "";
}

function makeStaging(overrides = {}) {
  return {
    import_id: 88,
    source_label: "字节 AI Agent 一面面经.png",
    parse_mode: "vision",
    active_index: 0,
    show_commit_card: true,
    items: [
      {
        item_id: 101,
        order_no: 1,
        title: "为什么 ReAct 工具列表与 System Prompt 必须保持稳定前缀？",
        suggested_skill_key: "agent",
        teach_status: "teaching",
        selected_to_save: true,
        is_duplicate_of: null,
        saved_question_id: null,
      },
      {
        item_id: 102,
        order_no: 2,
        title: "RAG 混合检索中 RRF 与 Cross-Encoder 如何协同评估？",
        suggested_skill_key: "rag",
        teach_status: "covered",
        selected_to_save: true,
        is_duplicate_of: null,
        saved_question_id: null,
      },
      {
        item_id: 103,
        order_no: 3,
        title: "SQL 注入与 Prompt 注入的区别是什么？",
        suggested_skill_key: "agent",
        teach_status: "pending",
        selected_to_save: false,
        is_duplicate_of: 55,
        saved_question_id: null,
      },
    ],
    ...overrides,
  };
}

test("SessionInterviewChecklistBar displays Vision mode badge, 1..N pills, jump callback and commit trigger", () => {
  const origLocal = globalThis.localStorage;
  globalThis.localStorage = createMemoryStorage({ "interviewbuddy.locale": "zh-CN" });

  try {
    const picked = [];
    let openedCommit = 0;
    const staging = makeStaging();
    let view;
    act(() => {
      view = create(
        h(SessionInterviewChecklistBar, {
          staging,
          onSelectQuestion: (idx, item) => picked.push({ idx, order_no: item.order_no }),
          onOpenCommitCard: () => {
            openedCommit += 1;
          },
        }),
      );
    });

    const text = textContent(view.toJSON());
    assert.match(text, /面经精讲清单 · 3 题/);
    assert.match(text, /Vision 直读/);
    assert.match(text, /已讲 1 \/ 3 · 待入库 2 题/);

    const q2Pill = view.root.findByProps({ "data-question-order": 2 });
    act(() => {
      q2Pill.props.onClick();
    });
    assert.deepEqual(picked, [{ idx: 1, order_no: 2 }]);

    const openBtn = view.root
      .findAllByType("button")
      .find((b) => /勾选入库/.test(textContent(b)));
    assert.ok(openBtn);
    act(() => {
      openBtn.props.onClick();
    });
    assert.equal(openedCommit, 1);
  } finally {
    globalThis.localStorage = origLocal;
  }
});

test("InChatBankCommitCard supports inline edit, duplicate skip, POST /import-staging/commit and renders receipt", async () => {
  const origFetch = globalThis.fetch;
  const origWindow = globalThis.window;
  const origSession = globalThis.sessionStorage;
  const origLocal = globalThis.localStorage;
  const dispatched = [];
  const commitCalls = [];

  globalThis.sessionStorage = createMemoryStorage();
  globalThis.localStorage = createMemoryStorage({ "interviewbuddy.locale": "zh-CN" });
  globalThis.window = {
    location: { origin: "http://127.0.0.1:5173", pathname: "/chat/13", search: "" },
    dispatchEvent: (ev) => {
      dispatched.push(ev?.type || "event");
      return true;
    },
    addEventListener: () => {},
    removeEventListener: () => {},
  };
  beginLocalSession("personal", "tok-test");

  globalThis.fetch = async (url, init = {}) => {
    const body = init.body ? JSON.parse(String(init.body)) : {};
    commitCalls.push({ url: String(url), method: init.method || "GET", body });
    const committedStaging = makeStaging({
      committed_at: "2026-12-06T16:00:00Z",
      committed_summary: {
        committed_count: 2,
        merged_count: 0,
        skipped_count: 1,
        question_ids: [901, 902],
      },
      items: makeStaging().items.map((it) =>
        body.item_ids.includes(it.item_id)
          ? {
              ...it,
              title: body.edits?.[String(it.item_id)]?.title || it.title,
              saved_question_id: it.item_id === 101 ? 901 : 902,
              saved_short_code: it.item_id === 101 ? "Q-U88-101" : "Q-U88-102",
            }
          : it,
      ),
    });
    return new Response(JSON.stringify({ staging: committedStaging }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  };

  try {
    let latestStaging = makeStaging();
    let examTopicStarted = "";
    let view;
    const renderCard = () =>
      h(
        MemoryRouter,
        null,
        h(InChatBankCommitCard, {
          sessionId: 13,
          staging: latestStaging,
          onUpdated: (next) => {
            latestStaging = next;
          },
          onStartExam: (topic) => {
            examTopicStarted = topic || "";
          },
        }),
      );

    act(() => {
      view = create(renderCard());
    });

    // Click Q1 title to inline-edit it
    const q1Row = view.root.findByProps({ "data-commit-item-id": 101 });
    const titleBtn = q1Row.findByProps({ className: "cp-commit-title-btn" });
    act(() => {
      titleBtn.props.onClick();
    });
    const titleInput = q1Row.findByProps({ className: "cp-commit-title-input" });
    act(() => {
      titleInput.props.onChange({
        target: { value: "为什么 Agent ReAct 必须冻结工具前缀命中 KV-Cache？" },
      });
      titleInput.props.onBlur();
    });

    // Click commit button ("确认入库 2 题")
    const commitBtn = view.root
      .findAllByType("button")
      .find((b) => /确认入库 2 题/.test(textContent(b)));
    assert.ok(commitBtn);
    await act(async () => {
      await commitBtn.props.onClick();
    });

    assert.equal(commitCalls.length, 1);
    assert.ok(commitCalls[0].url.includes("/study/sessions/13/import-staging/commit"));
    assert.deepEqual(commitCalls[0].body.item_ids.sort(), [101, 102]);
    assert.equal(
      commitCalls[0].body.edits["101"].title,
      "为什么 Agent ReAct 必须冻结工具前缀命中 KV-Cache？",
    );
    assert.ok(dispatched.includes("interview-context-changed"));

    // Re-render with updated staging -> receipt visible & "立刻模考" triggers callback
    act(() => {
      view.update(renderCard());
    });
    const receipt = view.root.findByProps({ "data-commit-receipt": "true" });
    assert.match(textContent(receipt), /已入库 2 题至正式私有题库（跳过 1 题）/);
    const practiceBtn = receipt.findAllByType("button").find((b) => /立刻模考/.test(textContent(b)));
    assert.ok(practiceBtn);
    act(() => {
      practiceBtn.props.onClick();
    });
    assert.equal(examTopicStarted, "字节 AI Agent 一面面经.png");
  } finally {
    globalThis.fetch = origFetch;
    globalThis.window = origWindow;
    globalThis.sessionStorage = origSession;
    globalThis.localStorage = origLocal;
  }
});

test("Composer renders attach button, attachment preview chips, and allows sending files even when text is empty", (t) => {
  t.mock.method(api, "get", async (path) => {
    if (path === "/settings/models") return { models: [], default_model_id: null };
    throw new Error("Unexpected composer request");
  });
  const origLocal = globalThis.localStorage;
  globalThis.localStorage = createMemoryStorage({ "interviewbuddy.locale": "zh-CN" });

  try {
    let sent = 0;
    let removedIdx = -1;
    const mockFile = { name: "bytedance-screen.png", size: 48 * 1024, type: "image/png" };
    let view;
    act(() => {
      view = create(
        h(
          MemoryRouter,
          null,
          h(Composer, {
            input: "",
            put: () => {},
            role: null,
            selectRole: () => {},
            palette: false,
            togglePalette: () => {},
            start: () => {},
            open: () => {},
            send: () => {
              sent += 1;
            },
            disabled: false,
            running: false,
            interrupt: () => {},
            attachments: [mockFile],
            onAddFiles: () => {},
            onRemoveFile: (idx) => {
              removedIdx = idx;
            },
          }),
        ),
      );
    });

    assert.ok(view.root.findByProps({ "data-testid": "composer-plus-trigger" }));
    const tray = view.root.findByProps({ "data-testid": "composer-attachment-tray" });
    assert.equal(
      tray.findAllByProps({ "data-testid": "context-pin-file-0" }).length, 0,
      "an unsubmitted binary has no durable reference to pin across turns",
    );
    assert.match(textContent(tray), /bytedance-screen\.png/);
    assert.match(textContent(tray), /48\s*KB/);

    // Submit button must be enabled because attachments.length > 0
    const submitBtn = view.root.findByProps({ type: "submit" });
    assert.equal(submitBtn.props.disabled, false);

    // Submitting form triggers send()
    const form = view.root.findByType("form");
    act(() => {
      form.props.onSubmit({ preventDefault: () => {} });
    });
    assert.equal(sent, 1);

    // Removing attachment calls onRemoveFile(0)
    const rmBtn = tray.findByProps({ className: "cp-composer-attach-rm" });
    act(() => {
      rmBtn.props.onClick();
    });
    assert.equal(removedIdx, 0);
  } finally {
    globalThis.localStorage = origLocal;
  }
});
